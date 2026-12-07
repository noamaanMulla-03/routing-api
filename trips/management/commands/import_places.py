"""Replace the Census reference tables from downloaded files in one transaction."""

import csv
import json
import re
from contextlib import contextmanager
from io import BytesIO, TextIOWrapper
from pathlib import Path
from zipfile import BadZipFile, ZipFile

import shapefile
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from shapely import make_valid
from shapely.geometry import mapping, shape

from trips.models import CensusPlace, USStateBoundary
from trips.services.coordinates import US_STATES, parse_coordinates
from trips.services.locations import boundary_index, city_key


_PLACE_SUFFIX = re.compile(r"\s+(?:city|town|village|borough|municipality|cdp)$", re.IGNORECASE)


@contextmanager
def gazetteer_text(path):
    if path.suffix.lower() != ".zip":
        with path.open(encoding="utf-8-sig", newline="") as stream:
            yield stream
        return

    with ZipFile(path) as archive:
        members = [name for name in archive.namelist() if name.lower().endswith(".txt")]
        if len(members) != 1:
            raise ValueError("Expected a Census Gazetteer ZIP containing one text file.")
        with TextIOWrapper(archive.open(members[0]), encoding="utf-8-sig", newline="") as stream:
            yield stream


def read_places(path):
    with gazetteer_text(path) as stream:
        header = stream.readline()
        delimiter = "|" if "|" in header else "\t"
        reader = csv.DictReader(stream, fieldnames=[name.strip() for name in header.split(delimiter)],
                                delimiter=delimiter)
        required = {"USPS", "GEOID", "NAME", "INTPTLAT", "INTPTLONG"}
        if not required.issubset(reader.fieldnames):
            raise ValueError("Missing columns in the Census places file.")
        for row in reader:
            state = row["USPS"].strip().upper()
            if state in US_STATES:
                name = row["NAME"].strip()
                latitude, longitude = parse_coordinates(row["INTPTLAT"], row["INTPTLONG"])
                yield CensusPlace(geoid=row["GEOID"].strip(), state=state, name=name,
                                  name_key=city_key(_PLACE_SUFFIX.sub("", name)),
                                  latitude=latitude, longitude=longitude)


def boundary_features(path):
    if path.suffix.lower() == ".zip":
        with ZipFile(path) as archive:
            members = {Path(name).suffix.lower(): name for name in archive.namelist()}
            with shapefile.Reader(shp=BytesIO(archive.read(members[".shp"])),
                                  dbf=BytesIO(archive.read(members[".dbf"]))) as reader:
                for record in reader.iterShapeRecords():
                    yield record.record.as_dict(), record.shape.__geo_interface__
    else:
        for feature in json.loads(path.read_text(encoding="utf-8"))["features"]:
            yield feature["properties"], feature["geometry"]


class Command(BaseCommand):
    help = "Import Census place coordinates and US state boundaries for local trip validation."

    def add_arguments(self, parser):
        parser.add_argument("gazetteer", type=Path)
        parser.add_argument("boundaries", type=Path)

    def handle(self, *args, **options):
        try:
            places = list(read_places(options["gazetteer"]))
            boundaries = []
            for properties, geometry in boundary_features(options["boundaries"]):
                state = properties.get("STUSPS") or properties.get("STUSAB")
                if state in US_STATES:
                    polygon = shape(geometry)
                    if polygon.geom_type not in {"Polygon", "MultiPolygon"} or polygon.is_empty:
                        raise ValueError(f"Invalid boundary for {state}.")
                    boundaries.append(USStateBoundary(state=state, geometry=mapping(make_valid(polygon))))
            if not places or not boundaries:
                raise ValueError("The reference files must contain US places and state boundaries.")
        except (BadZipFile, OSError, KeyError, TypeError, ValueError, shapefile.ShapefileException) as error:
            raise CommandError(str(error)) from error

        with transaction.atomic():
            CensusPlace.objects.all().delete()
            USStateBoundary.objects.all().delete()
            CensusPlace.objects.bulk_create(places, batch_size=500)
            USStateBoundary.objects.bulk_create(boundaries)
        boundary_index.cache_clear()
        self.stdout.write(f"Imported {len(places)} Census places and {len(boundaries)} US state boundaries.")
