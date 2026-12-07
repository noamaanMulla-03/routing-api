import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from trips.models import Station
from trips.services.coordinates import parse_coordinates
from trips.services.station_geocoding import name_match_evidence, station_name_key


def _address_key(address):
    if not isinstance(address, str):
        return ""
    return ",".join(" ".join(part.split()).casefold() for part in address.split(","))


def _result_key(result):
    if isinstance(result, dict) and isinstance(result.get("query"), dict):
        return _address_key(result["query"].get("text"))
    return ""


def _precise_match(station, result):
    # The export uses a leading street number for ordinary street addresses.
    number = re.match(r"^([0-9]+[a-zA-Z]?)\s+", station.address)
    rank = result.get("rank")
    return (
        number is not None
        and result.get("country_code") == "us"
        and str(result.get("state_code", "")).upper() == station.state
        and result.get("result_type") in ("building", "amenity")
        and str(result.get("housenumber", "")).casefold() == number[1].casefold()
        and isinstance(rank, dict)
        and rank.get("match_type") == "full_match"
    )


def _read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise CommandError(f"Cannot read {path}: {error}") from error


def _read_manifest_results(directory):
    manifest = _read_json(directory / "manifest.json")
    try:
        batches = [(batch["batch"], batch["stations"]) for batch in manifest["batches"]]
        query_counts = Counter(_address_key(entry["query"]) for _, entries in batches for entry in entries)
        ids = [entry["opis_id"] for _, entries in batches for entry in entries]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate OPIS IDs")

        published = []
        for number, entries in batches:
            path = directory / f"result-{number:02}.json"
            if not path.exists():
                continue
            rows = _read_json(path)
            expected = Counter(_address_key(entry["query"]) for entry in entries)
            if not isinstance(rows, list) or Counter(map(_result_key, rows)) != expected:
                raise CommandError(f"{path} does not contain the queries listed for batch {number}.")
            entries_by_query = {_address_key(entry["query"]): entry for entry in entries}
            published.extend(
                (entries_by_query[key], row, query_counts[key])
                for row in rows if (key := _result_key(row))
            )
    except (KeyError, TypeError, ValueError) as error:
        raise CommandError(f"Invalid batch manifest: {error}") from error
    if not published:
        raise CommandError(f"No completed batch results found in {directory}.")
    return published


def _name_and_city(station):
    return station_name_key(station.name), station_name_key(station.city), station.state


class Command(BaseCommand):
    help = "Import precise station matches from a completed Geoapify batch JSON response."

    def add_arguments(self, parser):
        parser.add_argument("results_path", type=Path, help="One result file or a directory with a batch manifest.")
        parser.add_argument("--dry-run", action="store_true", help="Report matches without saving them.")

    def handle(self, *args, **options):
        path = options["results_path"]
        if path.is_dir():
            self._apply_manifest_results(_read_manifest_results(path), dry_run=options["dry_run"])
            return
        results = _read_json(path)
        if isinstance(results, dict) and results.get("status") == "pending":
            raise CommandError("The batch is still pending. Save the JSON response after the GET returns 200.")
        if not isinstance(results, list):
            raise CommandError("Expected a JSON array from a completed Geoapify batch.")
        self._apply_results(results, dry_run=options["dry_run"])

    @transaction.atomic
    def _apply_manifest_results(self, results, *, dry_run):
        stations = {station.opis_id: station for station in Station.objects.iterator()}
        city_names = Counter(map(_name_and_city, stations.values()))
        existing_pins = {
            (station.latitude, station.longitude) for station in stations.values()
            if station.match_status == Station.MatchStatus.CONFIRMED
        }
        skipped = Counter()
        matches = []
        for entry, result, query_count in results:
            station = stations.get(entry.get("opis_id"))
            if not station or query_count != 1 or station.address_conflict:
                skipped["unknown station or ambiguous query"] += 1
                continue
            if station.match_status == Station.MatchStatus.CONFIRMED:
                skipped["station already confirmed"] += 1
                continue

            strategy = entry.get("strategy")
            if strategy not in {"station_name", "street_address"}:
                skipped["unknown query strategy"] += 1
                continue
            subject = station.address if strategy == "street_address" else station.name or station.address
            current_query = f"{subject}, {station.city}, {station.state}, USA"
            if _address_key(current_query) != _result_key(result):
                skipped["station details changed since submission"] += 1
                continue

            if strategy == "street_address":
                evidence = "street address" if _precise_match(station, result) else None
            else:
                evidence = name_match_evidence(station, result, same_name_in_city=city_names[_name_and_city(station)])
            if evidence is None:
                skipped["no corroborated station-level match"] += 1
                continue
            try:
                point = parse_coordinates(result.get("lat"), result.get("lon"))
            except ValueError:
                skipped["invalid coordinates"] += 1
                continue
            matches.append((station, point, evidence))

        point_counts = Counter(point for _, point, _ in matches)
        evidence_counts = Counter()
        updates = []
        for station, point, evidence in matches:
            if point in existing_pins or point_counts[point] > 1:
                skipped["pin shared by multiple stations"] += 1
                continue
            station.latitude, station.longitude = point
            station.match_status = Station.MatchStatus.CONFIRMED
            station.coordinate_source = "geoapify"
            evidence_counts[evidence] += 1
            updates.append(station)

        self._save_updates(updates, len(results), skipped, dry_run=dry_run)
        for evidence, count in sorted(evidence_counts.items()):
            self.stdout.write(f"Accepted by {evidence}: {count}.")

    @transaction.atomic
    def _apply_results(self, results, *, dry_run):
        stations_by_address = defaultdict(list)
        stations = Station.objects.only(
            "address", "city", "state", "match_status", "address_conflict"
        ).exclude(address="").exclude(city="")
        for station in stations.iterator():
            key = _address_key(f"{station.address}, {station.city}, {station.state}, USA")
            stations_by_address[key].append(station)

        result_keys = [_result_key(result) for result in results]
        key_counts = Counter(result_keys)
        skipped = Counter()
        updates = []
        for result, key in zip(results, result_keys):
            matches = stations_by_address.get(key, ())
            if not key or not matches:
                skipped["query not found in station catalog"] += 1
                continue
            if len(matches) != 1 or key_counts[key] != 1 or matches[0].address_conflict:
                skipped["ambiguous address or result"] += 1
                continue
            station = matches[0]
            if station.match_status == Station.MatchStatus.CONFIRMED:
                skipped["station already confirmed"] += 1
                continue
            if not _precise_match(station, result):
                skipped["no precise street address match"] += 1
                continue
            try:
                station.latitude, station.longitude = parse_coordinates(result.get("lat"), result.get("lon"))
            except ValueError:
                skipped["invalid coordinates"] += 1
                continue
            station.match_status = Station.MatchStatus.CONFIRMED
            station.coordinate_source = "geoapify"
            updates.append(station)

        self._save_updates(updates, len(results), skipped, dry_run=dry_run)

    def _save_updates(self, updates, result_count, skipped, *, dry_run):
        if dry_run:
            self.stdout.write(f"Would update {len(updates)} of {result_count} results.")
        else:
            updated = Station.objects.filter(
                match_status=Station.MatchStatus.UNRESOLVED, address_conflict=False
            ).bulk_update(updates, ["latitude", "longitude", "match_status", "coordinate_source"])
            self.stdout.write(f"Updated {updated} of {result_count} results.")
            if updated < len(updates):
                skipped["station status changed during import"] += len(updates) - updated
        for reason, count in sorted(skipped.items()):
            self.stdout.write(f"Skipped {count}: {reason}.")
