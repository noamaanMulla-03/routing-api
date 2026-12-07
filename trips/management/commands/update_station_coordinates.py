from django.core.management.base import BaseCommand, CommandError

from trips.models import Station
from trips.services.coordinates import parse_coordinates


class Command(BaseCommand):
    help = "Save a verified pin for one station by OPIS ID."

    def add_arguments(self, parser):
        parser.add_argument("opis_id")
        parser.add_argument("latitude")
        parser.add_argument("longitude")
        parser.add_argument(
            "--source", choices=(
                "manual_review", "alltheplaces", "operator_directory",
                "opis_sample", "epa_corroborated", "usda_directory", "overture",
            ),
            default="manual_review",
            help="Record how the pin was verified.",
        )

    def handle(self, *args, **options):
        opis_id = options["opis_id"].strip()
        try:
            latitude, longitude = parse_coordinates(options["latitude"], options["longitude"])
        except ValueError as error:
            raise CommandError(str(error)) from error

        updated = Station.objects.filter(opis_id=opis_id).update(
            latitude=latitude,
            longitude=longitude,
            match_status=Station.MatchStatus.CONFIRMED,
            coordinate_source=options["source"],
        )
        if not updated:
            raise CommandError(f"No station with OPIS ID {opis_id!r}.")
        self.stdout.write(f"Saved coordinates for station {opis_id} ({latitude}, {longitude}).")
