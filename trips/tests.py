import json
from decimal import Decimal
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase

from trips.models import Station
from trips.services.optimizer import NoFeasibleFuelPlan, StationCandidate, plan_fuel_purchases


class ImportStationsTests(TestCase):
    def setUp(self):
        self.csv_path = Path(self.enterContext(TemporaryDirectory())) / "prices.csv"

    def write_prices(self, rows):
        self.csv_path.write_text(
            "OPIS Truckstop ID,Truckstop Name,Address,City,State,Rack ID,Retail Price\n"
            + "\n".join(rows) + "\n",
            encoding="utf-8",
        )

    def test_filters_groups_and_reports(self):
        self.write_prices([
            "001,Station A,100 Main St,Dallas,TX,1,3.001",
            "001,Station A,100 Main St,Dallas,TX,2,3.001",
            "001,Station A,100 Main St,Dallas,TX,3,4.000",
            "002,Station B,200 Main St,Denver,CO,4,4.250",
            "002,Station B,210 Main St,Denver,CO,5,4.250",
            "003,Station C,300 Main St,Toronto,ON,6,4.250",
            "004,Station D,400 Main St,Cheyenne,WY,7,NaN",
        ])
        output = StringIO()
        call_command("import_stations", str(self.csv_path), stdout=output)

        self.assertEqual(Station.objects.count(), 2)
        station = Station.objects.get(opis_id="001")
        self.assertEqual(str(station.price_per_gallon), "3.500500000")
        self.assertEqual(station.match_status, Station.MatchStatus.UNRESOLVED)
        self.assertTrue(Station.objects.get(opis_id="002").address_conflict)
        self.assertIn("rows_read: 7\n", output.getvalue())
        self.assertIn("rows_skipped: 2\n", output.getvalue())
        self.assertIn("price_conflicts: 1\n", output.getvalue())

    def test_reimport_keeps_a_match_until_the_address_changes(self):
        self.write_prices(["001,Station A,100 Main St,Dallas,TX,1,3.00"])
        call_command("import_stations", str(self.csv_path), stdout=StringIO())
        Station.objects.filter(opis_id="001").update(
            latitude=32.78, longitude=-96.80, coordinate_source="manual_review",
            match_status=Station.MatchStatus.CONFIRMED,
        )

        output = StringIO()
        call_command("import_stations", str(self.csv_path), stdout=output)
        self.assertEqual(Station.objects.count(), 1)
        self.assertIn("matched_coordinates: 1\n", output.getvalue())
        self.assertEqual(Station.objects.get(opis_id="001").longitude, -96.80)

        self.write_prices(["001,Station A,150 Main St,Dallas,TX,1,3.00"])
        call_command("import_stations", str(self.csv_path), stdout=StringIO())

        station = Station.objects.get(opis_id="001")
        self.assertEqual(station.address, "150 Main St")
        self.assertEqual(station.match_status, Station.MatchStatus.UNRESOLVED)
        self.assertIsNone(station.latitude)
        self.assertIsNone(station.longitude)


class StationCoordinateCommandsTests(TestCase):
    def setUp(self):
        self.station = self.make_station("001", "100 Fixture Road")

    def make_station(self, opis_id, address):
        return Station.objects.create(
            opis_id=opis_id, name=f"Fixture {opis_id}", address=address, city="Dallas",
            state="TX", price_per_gallon="3.50",
        )

    def import_results(self, results, *, dry_run=False):
        output = StringIO()
        with TemporaryDirectory() as directory:
            path = Path(directory) / "results.json"
            path.write_text(json.dumps(results), encoding="utf-8")
            call_command("import_station_coordinates", str(path), dry_run=dry_run, stdout=output)
        return output.getvalue()

    def result_for(self, station, **overrides):
        return {
            "query": {"text": f"{station.address}, {station.city}, {station.state}, USA"},
            "country_code": "us", "state_code": "TX", "result_type": "building",
            "housenumber": station.address.split()[0], "rank": {"match_type": "full_match"},
            "lat": 32.78, "lon": -96.80, **overrides,
        }

    def test_single_command_saves_reviewed_pin_and_rejects_invalid_input(self):
        with self.assertRaisesMessage(CommandError, "No station"):
            call_command("update_station_coordinates", "1", "32.78", "-96.8")
        with self.assertRaisesMessage(CommandError, "Latitude must be between"):
            call_command("update_station_coordinates", "001", "NaN", "-96.8")
        self.station.refresh_from_db()
        self.assertIsNone(self.station.latitude)

        call_command("update_station_coordinates", "001", "32.78", "-96.8", stdout=StringIO())
        self.station.refresh_from_db()
        self.assertEqual((self.station.latitude, self.station.longitude), (32.78, -96.8))
        self.assertEqual(self.station.match_status, Station.MatchStatus.CONFIRMED)
        self.assertEqual(self.station.coordinate_source, "manual_review")

    def test_bulk_import_saves_only_precise_unambiguous_matches(self):
        city_only = self.make_station("002", "200 Fixture Road")
        manual = self.make_station("003", "300 Fixture Road")
        call_command("update_station_coordinates", "003", "32.79", "-96.81", stdout=StringIO())
        ambiguous = self.make_station("004", "400 Fixture Road")
        self.make_station("005", ambiguous.address)
        wrong_state = self.make_station("006", "500 Fixture Road")
        results = [
            self.result_for(self.station), self.result_for(city_only, result_type="city"),
            self.result_for(manual), self.result_for(ambiguous),
            self.result_for(wrong_state, state_code="WA"),
        ]

        self.assertIn("Would update 1 of 5", self.import_results(results, dry_run=True))
        self.station.refresh_from_db()
        self.assertIsNone(self.station.latitude)
        self.assertIn("Updated 1 of 5", self.import_results(results))
        self.assertIn("Updated 0 of 5", self.import_results(results))
        self.station.refresh_from_db()
        self.assertEqual(self.station.coordinate_source, "geoapify")
        self.assertEqual(self.station.match_status, Station.MatchStatus.CONFIRMED)
        self.assertEqual((self.station.latitude, self.station.longitude), (32.78, -96.80))
        manual.refresh_from_db()
        self.assertEqual(manual.longitude, -96.81)
        self.assertEqual(manual.coordinate_source, "manual_review")
        for station in (city_only, ambiguous, wrong_state):
            station.refresh_from_db()
            self.assertIsNone(station.latitude)

    def test_bulk_import_rejects_pending_response(self):
        with self.assertRaisesMessage(CommandError, "still pending"):
            self.import_results({"status": "pending"})

    def test_manifest_import_requires_branch_or_road_evidence(self):
        stations = []
        for station_id, name, address in [
            ("101", "Speedway #123", "I-80, EXIT 3"),
            ("102", "Local Fuel", "US-90 & SR-7"),
            ("103", "Circle K #345", "US-80"),
            ("104", "Truck Stop", "I-45, EXIT 230"),
        ]:
            station = self.make_station(station_id, address)
            station.name = name
            station.save(update_fields=["name"])
            stations.append(station)

        entries = [
            {"opis_id": s.opis_id, "query": f"{s.name}, Dallas, TX, USA", "strategy": "station_name"}
            for s in stations
        ]

        def amenity(index, **overrides):
            return {
                "query": {"text": entries[index]["query"]}, "city": "Dallas", "country_code": "us",
                "state_code": "TX", "result_type": "amenity", "category": "service.vehicle.fuel",
                "rank": {"match_type": "full_match"}, "lat": 32.78 + index * 0.01, "lon": -96.8,
                **overrides,
            }

        results = [
            amenity(0, name="Speedway", ref="0123"),
            amenity(1, name="Local Fuel", street="US Highway 90"),
            amenity(2, name="Circle K", ref="987", street="US 80"),
            amenity(3, name="Truck Stop", result_type="city"),
        ]
        with TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "manifest.json").write_text(json.dumps({"batches": [{"batch": 1, "stations": entries}]}))
            (path / "result-01.json").write_text(json.dumps(list(reversed(results))))
            output = StringIO()
            call_command("import_station_coordinates", directory, dry_run=True, stdout=output)
            self.assertIn("Would update 2 of 4", output.getvalue())
            self.assertFalse(Station.objects.filter(match_status=Station.MatchStatus.CONFIRMED).exists())
            call_command("import_station_coordinates", directory, stdout=StringIO())

        confirmed = Station.objects.filter(match_status=Station.MatchStatus.CONFIRMED)
        self.assertEqual(set(confirmed.values_list("opis_id", flat=True)), {"101", "102"})
        self.assertEqual(set(confirmed.values_list("coordinate_source", flat=True)), {"geoapify"})


class FuelOptimizerTests(SimpleTestCase):
    def station(self, station_id, mile, price):
        return StationCandidate(station_id, Decimal(mile), Decimal(price))

    def test_full_starting_tank_covers_short_trip_and_exact_range(self):
        for miles in ("0", "197.9", "500"):
            with self.subTest(miles=miles):
                plan = plan_fuel_purchases(miles, [])
                self.assertEqual(plan.fuel_stops, ())
                self.assertEqual(plan.total_fuel_cost_usd, Decimal("0.00"))
                self.assertEqual(plan.fuel_consumed_gallons, Decimal(miles) / 10)
                self.assertEqual(plan.fuel_consumed_gallons + plan.ending_fuel_gallons, 50)

    def test_reference_trip_buys_only_at_b_and_c(self):
        plan = plan_fuel_purchases(1000, [
            self.station("D", 800, "3.75"),
            self.station("B", 480, "4.00"),
            self.station("A", 350, "4.75"),
            self.station("C", 600, "3.00"),
        ])

        self.assertEqual([stop.station_id for stop in plan.fuel_stops], ["B", "C"])
        self.assertEqual([stop.gallons_bought for stop in plan.fuel_stops], [10, 40])
        self.assertEqual([stop.cost_usd for stop in plan.fuel_stops], [Decimal("40.00"), Decimal("120.00")])
        self.assertEqual(plan.fuel_consumed_gallons, 100)
        self.assertEqual(plan.ending_fuel_gallons, 0)
        self.assertEqual(plan.total_fuel_cost_usd, Decimal("160.00"))

    def test_recalculates_purchases_when_route_mile_markers_change(self):
        plan = plan_fuel_purchases(1005, [
            self.station("B", 483, "4.00"),
            self.station("C", 605, "3.00"),
        ])

        self.assertEqual([stop.gallons_bought for stop in plan.fuel_stops], [Decimal("10.5"), 40])
        self.assertEqual(plan.fuel_consumed_gallons, Decimal("100.5"))
        self.assertEqual(plan.total_fuel_cost_usd, Decimal("162.00"))

    def test_fills_to_capacity_when_no_cheaper_stop_is_reachable(self):
        plan = plan_fuel_purchases(1200, [
            self.station("A", 400, "4.00"),
            self.station("B", 800, "4.00"),
            self.station("C", 1000, "3.00"),
        ])

        self.assertEqual([stop.gallons_bought for stop in plan.fuel_stops], [40, 10, 20])
        self.assertEqual(plan.total_fuel_cost_usd, Decimal("260.00"))

    def test_buys_at_cheaper_station_even_if_finish_is_within_full_range(self):
        plan = plan_fuel_purchases(850, [
            self.station("A", 450, "4.00"),
            self.station("B", 650, "3.00"),
        ])

        self.assertEqual([stop.gallons_bought for stop in plan.fuel_stops], [15, 20])
        self.assertEqual(plan.total_fuel_cost_usd, Decimal("120.00"))

    def test_rejects_unreachable_station_or_finish(self):
        for mile in (199, 501):
            with self.subTest(mile=mile):
                with self.assertRaises(NoFeasibleFuelPlan):
                    plan_fuel_purchases(700, [self.station("A", mile, "3.00")])
        with self.assertRaises(NoFeasibleFuelPlan):
            plan_fuel_purchases("500.000000001", [])

    def test_enforces_full_tank_limit_at_a_station_without_rounding(self):
        next_station = self.station("B", 600, "3.00")
        plan = plan_fuel_purchases(700, [self.station("A", 100, "4.00"), next_station])
        self.assertEqual([stop.gallons_bought for stop in plan.fuel_stops], [10, 10])

        slightly_earlier_station = self.station("A", "99.99999999999999999999999999", "4.00")
        with self.assertRaises(NoFeasibleFuelPlan):
            plan_fuel_purchases(700, [slightly_earlier_station, next_station])

    def test_picks_the_cheaper_station_at_the_same_mile_and_skips_trip_endpoints(self):
        plan = plan_fuel_purchases(800, [
            self.station("Start", 0, "1.00"),
            self.station("A", 450, "4.00"),
            self.station("B", 450, "3.00"),
            self.station("Finish", 800, "1.00"),
        ])

        self.assertEqual([stop.station_id for stop in plan.fuel_stops], ["B"])
        self.assertEqual(plan.fuel_stops[0].gallons_bought, 30)
        self.assertEqual(plan.total_fuel_cost_usd, Decimal("90.00"))

    def test_targets_first_cheaper_stop_and_preserves_fuel_accounting(self):
        plan = plan_fuel_purchases(1000, [
            self.station("A", 400, "4.00"),
            self.station("B", 600, "3.00"),
            self.station("C", 800, "2.00"),
        ])

        self.assertEqual([stop.station_id for stop in plan.fuel_stops], ["A", "B", "C"])
        self.assertEqual([stop.gallons_bought for stop in plan.fuel_stops], [10, 20, 20])
        self.assertEqual(plan.total_fuel_cost_usd, Decimal("140.00"))

        fuel = Decimal(50)
        last_mile = Decimal(0)
        for stop in plan.fuel_stops:
            fuel -= (stop.distance_from_start_miles - last_mile) / 10
            self.assertGreaterEqual(fuel, 0)
            fuel += stop.gallons_bought
            self.assertLessEqual(fuel, 50)
            last_mile = stop.distance_from_start_miles
        fuel -= (1000 - last_mile) / 10
        self.assertGreaterEqual(fuel, 0)
        self.assertEqual(fuel, plan.ending_fuel_gallons)
        self.assertEqual(50 + sum(stop.gallons_bought for stop in plan.fuel_stops) - fuel,
                         plan.fuel_consumed_gallons)

    def test_rounds_each_purchase_before_summing_the_cost(self):
        plan = plan_fuel_purchases("500.07", [
            self.station("A", 500, "2.50"),
            self.station("B", "500.02", "1.00"),
        ])

        self.assertEqual([stop.gallons_bought for stop in plan.fuel_stops], [Decimal("0.002"), Decimal("0.005")])
        self.assertEqual([stop.cost_usd for stop in plan.fuel_stops], [Decimal("0.01"), Decimal("0.01")])
        self.assertEqual(plan.total_fuel_cost_usd, Decimal("0.02"))

    def test_rejects_invalid_distance_and_price(self):
        with self.assertRaisesRegex(ValueError, "Trip distance"):
            plan_fuel_purchases("NaN", [])
        with self.assertRaisesRegex(ValueError, "within the trip"):
            plan_fuel_purchases(500, [self.station("A", 501, "3.00")])
        with self.assertRaisesRegex(ValueError, "Fuel price"):
            plan_fuel_purchases(700, [self.station("A", 400, "0")])
