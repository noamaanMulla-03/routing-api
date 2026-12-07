import json

from django.core.exceptions import RequestDataTooBig
from django.http import JsonResponse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt

from trips.services.errors import TripError
from trips.services.locations import resolve_location
from trips.services.optimizer import MAX_RANGE_MILES, MILES_PER_GALLON, TANK_GALLONS
from trips.services.trip_planner import PlannedTrip, plan_trip


def _reject_json_constant(value):
    raise ValueError(f"Invalid JSON constant {value}.")


def _trip_response(trip: PlannedTrip) -> dict:
    """Round display values and pair purchases with their station pins in GeoJSON."""
    points = trip.route.points
    route_geometry = {"type": "LineString", "coordinates": points} if len(points) > 1 else {
        "type": "Point", "coordinates": points[0],
    }
    features = [{"type": "Feature", "geometry": route_geometry, "properties": {"kind": "route"}}]
    stops = []
    purchasing_waypoints = set()
    for purchase in trip.fuel.fuel_stops:
        index = int(purchase.station_id)
        purchasing_waypoints.add(index)
        station = trip.waypoints[index].station
        stop = {
            "station_id": station.station_id,
            "name": station.name,
            "address": station.address,
            "coordinates": station.coordinates,
            "distance_from_start_miles": float(round(purchase.distance_from_start_miles, 3)),
            "price_usd_per_gallon": format(purchase.price_per_gallon, "f"),
            "gallons_bought": float(round(purchase.gallons_bought, 3)),
            "cost_usd": format(purchase.cost_usd, ".2f"),
        }
        stops.append(stop)
        features.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": station.coordinates},
            "properties": {"kind": "fuel_stop", "station_id": station.station_id, "name": station.name},
        })

    return {
        "map": {"type": "FeatureCollection", "features": features},
        "distance_miles": float(round(trip.route.distance_miles, 3)),
        "fuel_consumed_gallons": float(round(trip.fuel.fuel_consumed_gallons, 3)),
        "fuel_stops": stops,
        "total_fuel_cost_usd": format(trip.fuel.total_fuel_cost_usd, ".2f"),
        "vehicle": {
            "range_miles": int(MAX_RANGE_MILES), "mpg": int(MILES_PER_GALLON),
            "starting_fuel_gallons": int(TANK_GALLONS),
        },
        "routing_waypoints": [
            {"station_id": waypoint.station.station_id, "purchase_made": index in purchasing_waypoints}
            for index, waypoint in enumerate(trip.waypoints)
        ],
        "attribution": trip.route.attribution,
    }


@method_decorator(csrf_exempt, name="dispatch")
class TripPlanView(View):
    """Stateless JSON API for routing and fuel planning."""

    def post(self, request):
        try:
            if request.content_type != "application/json":
                raise TripError("INVALID_REQUEST", "Use Content-Type application/json.", 400)
            try:
                body = json.loads(request.body, parse_constant=_reject_json_constant)
            except (ValueError, RecursionError, RequestDataTooBig) as error:
                raise TripError("INVALID_REQUEST", "Provide a valid JSON request body.", 400) from error
            if not isinstance(body, dict) or body.keys() != {"start", "finish"}:
                raise TripError("INVALID_REQUEST", "Provide start and finish locations.", 400)

            start = resolve_location(body["start"], "start")
            finish = resolve_location(body["finish"], "finish")
            trip = plan_trip(start, finish)
            return JsonResponse(_trip_response(trip), headers={"X-Directions-Calls": str(trip.provider_calls)})
        except TripError as error:
            return JsonResponse({"error": {"code": error.code, "message": str(error)}}, status=error.status)
