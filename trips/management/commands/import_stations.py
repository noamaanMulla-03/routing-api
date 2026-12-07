import csv
from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from statistics import median

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from trips.models import Station


US_STATES = frozenset(
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS "
    "MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split()
)
REQUIRED_HEADERS = {
    "OPIS Truckstop ID", "Truckstop Name", "Address", "City", "State", "Rack ID", "Retail Price"
}


def _normalized(*parts):
    return tuple(" ".join(part.split()).casefold() for part in parts)


@dataclass(frozen=True)
class SourceRow:
    name: str
    address: str
    city: str
    state: str
    price: Decimal

    @property
    def location(self):
        return _normalized(self.address, self.city, self.state)

    def display_order(self):
        # Prefer a complete address, then break ties without relying on CSV order.
        return (not self.address, not self.city, self.location, not self.name,
                self.name.casefold(), self.name, self.address, self.city)


def _read_stations(path):
    rows_by_id = defaultdict(list)
    counts = Counter()
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source, strict=True)
        missing = REQUIRED_HEADERS.difference(reader.fieldnames or ())
        if missing:
            raise CommandError(f"Missing CSV columns: {', '.join(sorted(missing))}")

        for row in reader:
            counts["rows_read"] += 1
            if None in row or any(row[column] is None for column in REQUIRED_HEADERS):
                counts["invalid_rows"] += 1
                continue
            state = row["State"].strip().upper()
            if state not in US_STATES:
                counts["non_us_rows"] += 1
                continue
            counts["us_rows"] += 1
            opis_id = row["OPIS Truckstop ID"].strip()
            try:
                price = Decimal(row["Retail Price"].strip())
            except InvalidOperation:
                price = Decimal("NaN")
            # Leave one decimal place available for the midpoint of two prices.
            if not (
                0 < len(opis_id) <= 64
                and price.is_finite()
                and 0 < price < 10000
                and price == price.quantize(Decimal("0.00000001"))
            ):
                counts["invalid_rows"] += 1
                continue
            rows_by_id[opis_id].append(SourceRow(
                name=row["Truckstop Name"].strip(),
                address=row["Address"].strip(),
                city=row["City"].strip(),
                state=state,
                price=price,
            ))
    return rows_by_id, counts


class Command(BaseCommand):
    help = "Import US station prices from the assessment CSV, grouped by OPIS ID."

    def add_arguments(self, parser):
        parser.add_argument("csv_path", type=Path)

    def handle(self, *args, **options):
        try:
            rows_by_id, counts = _read_stations(options["csv_path"])
        except (OSError, UnicodeError, csv.Error) as error:
            raise CommandError(f"Cannot read station CSV: {error}") from error

        # Aggregate before opening the write transaction.
        stations = []
        for opis_id, rows in rows_by_id.items():
            display = min(rows, key=SourceRow.display_order)
            prices = {row.price for row in rows}
            address_conflict = len({row.location for row in rows}) > 1
            counts["price_conflicts"] += len(prices) > 1
            counts["address_conflicts"] += address_conflict
            stations.append(Station(
                opis_id=opis_id, name=display.name, address=display.address, city=display.city,
                state=display.state, price_per_gallon=median(prices), address_conflict=address_conflict,
            ))

        with transaction.atomic():
            previous = Station.objects.in_bulk(rows_by_id, field_name="opis_id")
            for station in stations:
                existing = previous.get(station.opis_id)
                if (
                    existing is not None
                    and existing.match_status == Station.MatchStatus.CONFIRMED
                    and not station.address_conflict
                    and _normalized(existing.name, existing.address, existing.city, existing.state)
                    == _normalized(station.name, station.address, station.city, station.state)
                ):
                    station.latitude = existing.latitude
                    station.longitude = existing.longitude
                    station.coordinate_source = existing.coordinate_source
                    station.match_status = existing.match_status
                    counts["matched_coordinates"] += 1
            Station.objects.bulk_create(
                stations, update_conflicts=True, unique_fields=["opis_id"],
                update_fields=[
                    "name", "address", "city", "state", "price_per_gallon", "address_conflict",
                    "latitude", "longitude", "coordinate_source", "match_status",
                ],
            )

        counts["rows_skipped"] = counts["non_us_rows"] + counts["invalid_rows"]
        counts["distinct_stations"] = len(stations)
        counts["unresolved_stations"] = len(stations) - counts["matched_coordinates"]
        for key in (
            "rows_read", "rows_skipped", "us_rows", "non_us_rows", "invalid_rows",
            "distinct_stations", "price_conflicts", "address_conflicts", "matched_coordinates",
            "unresolved_stations",
        ):
            self.stdout.write(f"{key}: {counts[key]}")
