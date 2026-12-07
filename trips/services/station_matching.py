"""Find confirmed fuel stations near a route and measure their progress along it."""

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
from math import cos, degrees, radians

from django.conf import settings
from shapely.geometry import Point, box
from shapely.strtree import STRtree

from trips.models import Station
from trips.services.coordinates import EARTH_RADIUS_METRES, METRES_PER_MILE, Coordinate, distance_metres, longitude_delta
from trips.services.directions import DrivingRoute


@dataclass(frozen=True)
class StationPin:
    station_id: str
    name: str
    address: str
    coordinates: Coordinate
    price_per_gallon: Decimal


@dataclass(frozen=True)
class MatchedStation:
    station: StationPin
    mile: Decimal


@lru_cache(maxsize=1)
def station_index() -> tuple[tuple[StationPin, ...], STRtree]:
    """Load one station snapshot per process and keep its pins aligned with the spatial index."""
    confirmed = Station.objects.filter(
        match_status=Station.MatchStatus.CONFIRMED, latitude__isnull=False, longitude__isnull=False,
        latitude__gte=-90, latitude__lte=90, longitude__gte=-180, longitude__lte=180,
        price_per_gallon__gt=0,
    ).values_list("opis_id", "name", "address", "city", "state", "longitude", "latitude", "price_per_gallon")
    pins = tuple(StationPin(station_id, name, ", ".join(filter(None, (street, city, state))), (lon, lat), price)
                 for station_id, name, street, city, state, lon, lat, price in confirmed)
    return pins, STRtree([Point(pin.coordinates) for pin in pins])


def _nearby_indices(index: STRtree, lon: float, lat_a: float, lat_b: float,
                    lon_change: float, corridor: float) -> set[int]:
    degrees_lat = degrees(corridor / EARTH_RADIUS_METRES)
    south, north = min(lat_a, lat_b) - degrees_lat, max(lat_a, lat_b) + degrees_lat
    high_latitude = min(89.999999, max(abs(south), abs(north)))
    degrees_lon = min(180, degrees_lat / cos(radians(high_latitude)))
    west, east = min(lon, lon + lon_change) - degrees_lon, max(lon, lon + lon_change) + degrees_lon
    matches = set(index.query(box(west, south, east, north)))
    if west < -180:
        matches.update(index.query(box(west + 360, south, 180, north)))
    if east > 180:
        matches.update(index.query(box(-180, south, east - 360, north)))
    return matches


def match_stations(route: DrivingRoute) -> list[MatchedStation]:
    """Project confirmed pins near each route segment onto cumulative route mileage."""
    pins, index = station_index()
    corridor = float(Decimal(str(settings.STATION_CORRIDOR_MILES)) * METRES_PER_MILE)
    hits = defaultdict(list)
    cumulative = 0.0
    for first, second in zip(route.points, route.points[1:]):
        segment_length = distance_metres(first, second)
        if not segment_length:
            continue
        lon, lat = first
        lon_change, lat_change = longitude_delta(second[0], lon), second[1] - lat
        lon_scale = cos(radians((lat + second[1]) / 2))
        dx = lon_change * lon_scale
        squared_length = dx * dx + lat_change * lat_change
        for pin_index in _nearby_indices(index, lon, lat, second[1], lon_change, corridor):
            pin_lon, pin_lat = pins[pin_index].coordinates
            point_x = longitude_delta(pin_lon, lon) * lon_scale
            fraction = (point_x * dx + (pin_lat - lat) * lat_change) / squared_length
            fraction = max(0.0, min(1.0, fraction))
            projected = (lon + lon_change * fraction, lat + lat_change * fraction)
            offset = distance_metres(pins[pin_index].coordinates, projected)
            if offset <= corridor:
                hits[pin_index].append((offset, cumulative + fraction * segment_length))
        cumulative += segment_length

    if not cumulative:
        return []

    total_miles = route.distance_miles
    matches = []
    for pin_index, track in hits.items():
        # Adjacent hits describe one visit. A later pass can be a separate fueling opportunity.
        groups = [[track[0]]]
        for hit in track[1:]:
            previous = groups[-1][-1]
            if hit[1] - previous[1] > 2 * corridor:
                groups.append([])
            groups[-1].append(hit)

        for group in groups:
            _, along_route = min(group)
            fraction = Decimal(str(along_route / cumulative))
            mile = min(total_miles, fraction * total_miles)
            matches.append(MatchedStation(pins[pin_index], mile))
    return sorted(matches, key=lambda match: (match.mile, match.station.station_id))
