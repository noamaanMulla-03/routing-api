"""Send bounded requests to openrouteservice and validate its GeoJSON responses."""

import json
from dataclasses import dataclass
from decimal import Decimal
from http.client import HTTPException
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from django.conf import settings

from trips.services.coordinates import METRES_PER_MILE, Coordinate, parse_coordinates
from trips.services.errors import TripError


DEFAULT_ATTRIBUTION = "openrouteservice.org | OpenStreetMap contributors"
MAX_DIRECTIONS_CALLS = 3
MAX_RESPONSE_BYTES = 8 * 1024 * 1024


@dataclass(frozen=True)
class DrivingRoute:
    """Provider geometry, snapped waypoint indices, and road distances in metres."""

    points: tuple[Coordinate, ...]
    waypoint_indices: tuple[int, ...]
    leg_metres: tuple[Decimal, ...]
    attribution: str = DEFAULT_ATTRIBUTION

    @property
    def distance_miles(self) -> Decimal:
        return sum(self.leg_metres, Decimal(0)) / METRES_PER_MILE


class _NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _bad_response() -> TripError:
    return TripError("ROUTING_BAD_RESPONSE", "The directions service returned an invalid route.", 502)


def _metres(value) -> Decimal:
    if not isinstance(value, (int, Decimal)) or isinstance(value, bool):
        raise ValueError("Expected a numeric distance.")
    metres = Decimal(value)
    if not metres.is_finite() or metres < 0:
        raise ValueError("Expected a nonnegative distance.")
    return metres


def parse_route(payload: bytes, waypoint_count: int) -> DrivingRoute:
    """Validate the geometry, waypoint order, and agreement between leg and total distances."""
    try:
        body = json.loads(payload, parse_float=Decimal)
        if body["type"] != "FeatureCollection" or len(body["features"]) != 1:
            raise ValueError("Expected a single route feature.")
        feature = body["features"][0]
        geometry, properties = feature["geometry"], feature["properties"]
        if geometry["type"] != "LineString":
            raise ValueError("Expected a LineString.")
        points = []
        for pair in geometry["coordinates"]:
            if not isinstance(pair, list) or len(pair) != 2 or any(
                type(number) not in (int, Decimal) for number in pair
            ):
                raise ValueError("Expected two numeric coordinates in longitude-first order.")
            latitude, longitude = parse_coordinates(pair[1], pair[0])
            points.append((longitude, latitude))
        legs = tuple(_metres(leg["distance"]) for leg in properties["segments"])
        summary = _metres(properties["summary"]["distance"])
        indices = tuple(properties["way_points"])
        if (
            len(points) < 2 or (summary and all(point == points[0] for point in points))
            or len(legs) != waypoint_count - 1 or len(indices) != waypoint_count
            or any(type(index) is not int for index in indices)
            or indices[0] != 0 or indices[-1] != len(points) - 1
            or list(indices) != sorted(indices)
            or abs(summary - sum(legs)) > Decimal("0.1") * len(legs)
        ):
            raise ValueError("Route distance, legs or waypoint indices are inconsistent.")
        metadata = body.get("metadata", {})
        if not isinstance(metadata, dict):
            raise ValueError("Expected route metadata to be an object.")
        attribution = metadata.get("attribution") or DEFAULT_ATTRIBUTION
        if not isinstance(attribution, str):
            raise ValueError("Expected an attribution string.")
    except (KeyError, TypeError, IndexError, ValueError, ArithmeticError) as error:
        raise _bad_response() from error
    return DrivingRoute(tuple(points), indices, legs, attribution)


def _http_error(response: HTTPError) -> TripError:
    with response:
        if response.code in (401, 403, 429) or response.code >= 500:
            return TripError("ROUTING_UNAVAILABLE", "The directions service is temporarily unavailable.", 503)
        if response.code == 413:
            return TripError("ROUTE_LIMIT_EXCEEDED", "The trip exceeds a directions service limit.", 422)
        try:
            error = json.loads(response.read(65536)).get("error", {})
            code = error.get("code")
        except (AttributeError, OSError, ValueError, HTTPException):
            return _bad_response()
    if code == 2004:
        return TripError("ROUTE_LIMIT_EXCEEDED", "The trip exceeds a directions service limit.", 422)
    if code in (2009, 2010):
        return TripError("NO_ROAD_ROUTE", "The directions service could not connect the waypoints by road.", 422)
    return _bad_response()


class DirectionsClient:
    """A request-scoped client with a shared deadline and no automatic retries."""

    def __init__(self):
        self.attempts = 0
        self.provider_seconds = 0.0
        self.deadline = monotonic() + settings.ORS_REQUEST_TIMEOUT_SECONDS
        self.opener = build_opener(_NoRedirects())

    def _time_remaining(self) -> float:
        remaining = self.deadline - monotonic()
        if remaining <= 0:
            raise TripError("ROUTING_UNAVAILABLE", "The trip planning deadline expired.", 503)
        return remaining

    def route(self, waypoints: tuple[Coordinate, ...]) -> DrivingRoute:
        if len(waypoints) > settings.ORS_MAX_WAYPOINTS:
            raise TripError("ROUTE_LIMIT_EXCEEDED", "The trip needs too many routing waypoints.", 422)
        if self.attempts >= MAX_DIRECTIONS_CALLS:
            raise TripError("NO_VERIFIED_FUEL_PLAN", "The available routing attempts have been used.", 422)
        if not settings.ORS_API_KEY:
            raise TripError("ROUTING_UNAVAILABLE", "The directions service API key is missing.", 503)

        request = Request(
            f"{settings.ORS_BASE_URL.rstrip('/')}/v2/directions/driving-car/geojson",
            data=json.dumps({"coordinates": waypoints}).encode("utf-8"),
            headers={"Authorization": settings.ORS_API_KEY, "Content-Type": "application/json"},
            method="POST",
        )
        timeout = min(self._time_remaining(), settings.ORS_CALL_TIMEOUT_SECONDS)
        start = monotonic()
        self.attempts += 1
        try:
            with self.opener.open(request, timeout=timeout) as response:
                data = bytearray()
                while True:
                    self._time_remaining()
                    chunk = response.read1(65536)
                    if not chunk:
                        break
                    data.extend(chunk)
                    if len(data) > MAX_RESPONSE_BYTES:
                        raise _bad_response()
                self._time_remaining()
        except HTTPError as error:
            raise _http_error(error) from error
        except (URLError, OSError, HTTPException) as error:
            raise TripError("ROUTING_UNAVAILABLE", "The directions service did not respond in time or is unavailable.", 503) from error
        finally:
            self.provider_seconds += monotonic() - start

        route = parse_route(data, len(waypoints))
        if sum(route.leg_metres) > settings.ORS_MAX_DISTANCE_METRES:
            raise TripError("ROUTE_LIMIT_EXCEEDED", "The route exceeds the configured distance limit.", 422)
        return route
