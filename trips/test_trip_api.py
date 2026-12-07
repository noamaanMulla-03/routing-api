import json
from decimal import Decimal
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from zipfile import ZipFile

from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from trips.models import CensusPlace, Station, USStateBoundary
from trips.services.coordinates import METRES_PER_MILE
from trips.services.directions import DrivingRoute, parse_route
from trips.services.errors import TripError
from trips.services.locations import boundary_index
from trips.services.optimizer import plan_fuel_purchases_on_legs
from trips.services.station_matching import match_stations, station_index


START = (-100, 38)
FINISH = (-80, 38)
REFERENCE_PINS = {"A": (-93, 38), "B": (-90.4, 38), "C": (-88, 38), "D": (-84, 38)}


def directions_result(points, miles, *, waypoint_indices=None):
    legs = [{"distance": float(Decimal(str(length)) * METRES_PER_MILE)} for length in miles]
    properties = {
        "summary": {"distance": sum(leg["distance"] for leg in legs)},
        "segments": legs,
        "way_points": list(range(len(points))) if waypoint_indices is None else waypoint_indices,
    }
    return BytesIO(json.dumps({
        "type": "FeatureCollection",
        "features": [{"type": "Feature", "geometry": {"type": "LineString", "coordinates": points},
                      "properties": properties}],
        "metadata": {"attribution": "openrouteservice.org | OpenStreetMap contributors"},
    }).encode())


def point_form(coordinates):
    lon, lat = coordinates
    return {"lat": lat, "lon": lon}


@override_settings(ORS_API_KEY="fixture-key", ORS_BASE_URL="https://directions.example.test/openrouteservice")
class TripApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        USStateBoundary.objects.create(state="KS", geometry={"type": "Polygon", "coordinates": [[
            [-105, 36], [-75, 36], [-75, 40], [-105, 40], [-105, 36],
        ]]})
        CensusPlace.objects.create(geoid="1", state="KS", name="Fixture City", name_key="fixture city",
                                   longitude=START[0], latitude=START[1])

    def setUp(self):
        self.url = reverse("trip-plan")
        self.client = Client(enforce_csrf_checks=True)
        for cache in (boundary_index, station_index):
            cache.cache_clear()
            self.addCleanup(cache.cache_clear)
        opener = self.enterContext(patch("trips.services.directions.build_opener")).return_value
        self.provider = opener.open

    def add_station(self, station_id, coordinates, price, *, confirmed=True):
        lon, lat = coordinates
        Station.objects.create(opis_id=station_id, name=f"Fixture {station_id}", address="123 Fixture Road",
                               city="Fixture City", state="KS", longitude=lon, latitude=lat,
                               price_per_gallon=price, match_status=(Station.MatchStatus.CONFIRMED if confirmed
                                                                   else Station.MatchStatus.UNRESOLVED))

    def import_reference_stations(self):
        for station_id, price in zip(REFERENCE_PINS, ("4.75", "4.00", "3.00", "3.75")):
            self.add_station(station_id, REFERENCE_PINS[station_id], price)

    def post(self, *, start=None, finish=None):
        return self.client.post(self.url, {
            "start": point_form(START) if start is None else start,
            "finish": point_form(FINISH) if finish is None else finish,
        }, content_type="application/json")

    def outbound_waypoints(self):
        return [json.loads(call.args[0].data)["coordinates"] for call in self.provider.call_args_list]

    def test_short_trip_uses_one_call_and_returns_the_route(self):
        self.provider.return_value = directions_result([START, FINISH], ["197.9"])
        response = self.post(start={"city": "  FIXTURE  CITY  ", "state": "ks"})

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.headers["X-Directions-Calls"], "1")
        self.assertEqual(self.outbound_waypoints(), [[list(START), list(FINISH)]])
        request = self.provider.call_args.args[0]
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.get_header("Authorization"), "fixture-key")
        self.assertEqual(request.full_url, "https://directions.example.test/openrouteservice/v2/directions/driving-car/geojson")
        result = response.json()
        self.assertEqual(result["distance_miles"], 197.9)
        self.assertEqual(result["fuel_consumed_gallons"], 19.79)
        self.assertEqual(result["fuel_stops"], [])
        self.assertEqual(result["total_fuel_cost_usd"], "0.00")
        self.assertEqual(result["map"]["features"][0]["geometry"]["coordinates"], [list(START), list(FINISH)])

    def test_identical_points_return_a_point_with_zero_calls(self):
        response = self.post(finish=point_form(START))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["X-Directions-Calls"], "0")
        self.assertEqual(response.json()["map"]["features"][0]["geometry"],
                         {"type": "Point", "coordinates": list(START)})
        self.assertEqual(response.json()["distance_miles"], 0)
        self.provider.assert_not_called()

    def test_reference_trip_uses_verified_legs_and_two_calls(self):
        self.import_reference_stations()
        self.add_station("UNRESOLVED", (-90, 38), "1.00", confirmed=False)
        self.add_station("OFF-ROUTE", (-90, 38.04), "1.00")
        verified = [START, REFERENCE_PINS["B"], REFERENCE_PINS["C"], FINISH]
        self.provider.side_effect = [directions_result([START, FINISH], [1000]),
                                     directions_result(verified, [483, 122, 400])]

        response = self.post()

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.headers["X-Directions-Calls"], "2")
        self.assertEqual(self.outbound_waypoints(), [[list(START), list(FINISH)], list(map(list, verified))])
        result = response.json()
        self.assertEqual((result["distance_miles"], result["fuel_consumed_gallons"]), (1005, 100.5))
        self.assertEqual(result["total_fuel_cost_usd"], "162.00")
        self.assertEqual([(s["station_id"], s["gallons_bought"], s["cost_usd"]) for s in result["fuel_stops"]],
                         [("B", 10.5, "42.00"), ("C", 40, "120.00")])
        self.assertEqual([s["distance_from_start_miles"] for s in result["fuel_stops"]], [483, 605])
        features = result["map"]["features"]
        self.assertEqual(features[0]["geometry"]["coordinates"], list(map(list, verified)))
        self.assertEqual([feature["properties"]["station_id"] for feature in features[1:]], ["B", "C"])
        self.assertEqual(features[1]["geometry"]["coordinates"], list(REFERENCE_PINS["B"]))

    def test_long_verified_leg_is_repaired_with_one_additional_call(self):
        self.import_reference_stations()
        a, b, c = (REFERENCE_PINS[name] for name in "ABC")
        self.provider.side_effect = [
            directions_result([START, FINISH], [1000]),
            directions_result([START, b, c, FINISH], [501, 122, 400]),
            directions_result([START, a, b, c, FINISH], [360, 145, 122, 400]),
        ]

        response = self.post()

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.headers["X-Directions-Calls"], "3")
        self.assertEqual(self.outbound_waypoints()[-1], list(map(list, [START, a, b, c, FINISH])))
        self.assertEqual(response.json()["distance_miles"], 1027)

    def test_verified_waypoint_without_a_purchase_stays_in_the_route(self):
        self.import_reference_stations()
        verified = [START, REFERENCE_PINS["B"], REFERENCE_PINS["C"], FINISH]
        self.provider.side_effect = [directions_result([START, FINISH], [1000]),
                                     directions_result(verified, [475, 20, 490])]

        response = self.post()
        self.assertEqual(response.status_code, 200, response.content)
        result = response.json()
        self.assertEqual(result["routing_waypoints"], [
            {"station_id": "B", "purchase_made": False}, {"station_id": "C", "purchase_made": True},
        ])
        self.assertEqual([stop["station_id"] for stop in result["fuel_stops"]], ["C"])
        self.assertEqual(len(result["map"]["features"]), 2)
        self.assertEqual(result["map"]["features"][0]["geometry"]["coordinates"], list(map(list, verified)))

    def test_exhausted_candidate_repair_returns_an_error_after_three_calls(self):
        self.import_reference_stations()
        a, b, c = (REFERENCE_PINS[name] for name in "ABC")
        self.provider.side_effect = [
            directions_result([START, FINISH], [1000]),
            directions_result([START, b, c, FINISH], [501, 122, 400]),
            directions_result([START, a, b, c, FINISH], [501, 145, 122, 400]),
        ]
        response = self.post()
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(response.json()["error"]["code"], "NO_VERIFIED_FUEL_PLAN")
        self.assertEqual(self.provider.call_count, 3)

    def test_rejects_a_station_snapped_away_from_its_pin(self):
        self.add_station("Only stop", (-90, 38), "4.00")
        self.provider.side_effect = [directions_result([START, FINISH], [900]),
                                     directions_result([START, (-90, 38.02), FINISH], [450, 450])]
        response = self.post()
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(response.json()["error"]["code"], "NO_VERIFIED_FUEL_PLAN")
        self.assertEqual(self.provider.call_count, 2)

    def test_rejects_invalid_locations_and_malformed_json_before_using_provider(self):
        CensusPlace.objects.create(geoid="2", state="KS", name="Fixture City", name_key="fixture city",
                                   longitude=-95, latitude=38)
        for value in ({"city": "Fixture City", "state": "KS"}, {"lat": 48, "lon": -126},
                      {"lat": True, "lon": -100}, {"city": "Fixture", "state": "ON"}):
            with self.subTest(value=value):
                response = self.post(start=value)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()["error"]["code"], "INVALID_LOCATION")
        response = self.client.post(self.url, "{", content_type="application/json")
        self.assertEqual(response.json()["error"]["code"], "INVALID_REQUEST")
        self.provider.assert_not_called()

    def test_routes_provider_errors_to_the_documented_api_errors(self):
        for provider_error, status, code in [
            (URLError("timeout"), 503, "ROUTING_UNAVAILABLE"),
            (HTTPError("", 404, "No route", {}, BytesIO(b'{"error":{"code":2009}}')), 422, "NO_ROAD_ROUTE"),
            (HTTPError("", 400, "Limit", {}, BytesIO(b'{"error":{"code":2004}}')), 422, "ROUTE_LIMIT_EXCEEDED"),
            (HTTPError("", 400, "Invalid error", {}, BytesIO(b'{"error":{"code":[]}}')), 502, "ROUTING_BAD_RESPONSE"),
            (HTTPError("", 429, "Rate limit", {}, BytesIO(b"not JSON")), 503, "ROUTING_UNAVAILABLE"),
        ]:
            with self.subTest(code=code):
                self.provider.reset_mock()
                self.provider.side_effect = provider_error
                response = self.post()
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.json()["error"]["code"], code)
                self.provider.assert_called_once()

    def test_invalid_route_leg_count_returns_bad_gateway(self):
        self.provider.return_value = directions_result([START, (-90, 38), FINISH], [100, 100])
        response = self.post()
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()["error"]["code"], "ROUTING_BAD_RESPONSE")

    def test_invalid_route_metadata_returns_bad_gateway(self):
        payload = json.load(directions_result([START, FINISH], [200]))
        payload["metadata"] = None
        self.provider.return_value = BytesIO(json.dumps(payload).encode())
        response = self.post()
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()["error"]["code"], "ROUTING_BAD_RESPONSE")

    def test_stations_are_located_along_the_polyline_and_revisits_are_preserved(self):
        turn, station = (-95, 38), (-97.5, 38)
        self.add_station("S", station, "3.00")
        self.add_station("OFF", (-97.5, 38.03), "1.00")
        route = DrivingRoute((START, turn, (-94.9, 38), turn, START, FINISH), (0, 5),
                             (METRES_PER_MILE * 1000,))
        matches = match_stations(route)
        self.assertEqual([match.station.station_id for match in matches], ["S", "S", "S"])
        self.assertTrue(matches[0].mile < matches[1].mile < matches[2].mile)
        self.assertGreater(matches[2].mile - matches[0].mile, 200)

    def test_provider_metres_preserve_an_exact_500_mile_leg(self):
        plan = plan_fuel_purchases_on_legs((Decimal("1.0"), METRES_PER_MILE * 500, Decimal("800000.1")),
                                          (("A", Decimal("4")), ("B", Decimal("3"))))
        self.assertEqual([stop.station_id for stop in plan.fuel_stops], ["A", "B"])
        self.assertEqual(plan.ending_fuel_gallons, 0)

    def test_rejects_non_monotonic_waypoint_indices(self):
        payload = directions_result([START, (-95, 38), (-90, 38), FINISH], [100, 100, 100],
                                    waypoint_indices=[0, 2, 1, 3]).read()
        with self.assertRaises(TripError) as raised:
            parse_route(payload, 4)
        self.assertEqual(raised.exception.code, "ROUTING_BAD_RESPONSE")

    def test_import_keeps_city_as_part_of_a_places_name(self):
        with TemporaryDirectory() as directory:
            gazetteer = Path(directory) / "places.zip"
            boundaries = Path(directory) / "states.geojson"
            with ZipFile(gazetteer, "w") as archive:
                archive.writestr("places.txt", "USPS|GEOID|NAME|INTPTLAT|INTPTLONG\n"
                                 "KS|1|Fixture City city|38|-100\nPR|2|Example CDP|18|-66\n")
            boundaries.write_text(json.dumps({"features": [{
                "properties": {"STUSPS": "KS"}, "geometry": USStateBoundary.objects.get(state="KS").geometry,
            }]}))
            call_command("import_places", gazetteer, boundaries, stdout=StringIO())
        self.assertEqual(list(CensusPlace.objects.values_list("name_key", flat=True)), ["fixture city"])
        self.provider.return_value = directions_result([START, FINISH], [200])
        self.assertEqual(self.post(start={"city": "Fixture City", "state": "KS"}).status_code, 200)
