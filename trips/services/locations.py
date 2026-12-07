"""Resolve trip endpoints locally from the Census places and boundary tables."""

from functools import lru_cache

from shapely.geometry import Point, shape
from shapely.strtree import STRtree

from trips.models import CensusPlace, USStateBoundary
from trips.services.coordinates import US_STATES, Coordinate, parse_coordinates
from trips.services.errors import TripError


def city_key(value: str) -> str:
    return " ".join(value.split()).casefold()


@lru_cache(maxsize=1)
def boundary_index() -> STRtree:
    return STRtree([shape(geometry) for geometry in USStateBoundary.objects.values_list("geometry", flat=True)])


def resolve_location(value, field: str) -> Coordinate:
    """Resolve a single request location to a longitude-first coordinate pair."""
    if isinstance(value, dict) and value.keys() == {"city", "state"}:
        city, state = value["city"], value["state"]
        if isinstance(city, str) and isinstance(state, str):
            key, state = city_key(city), state.strip().upper()
            if key and len(key) <= 160 and state in US_STATES:
                matches = list(CensusPlace.objects.filter(state=state, name_key=key)
                               .values_list("longitude", "latitude")[:2])
                if len(matches) == 1:
                    return matches[0]
                if len(matches) > 1:
                    raise TripError("INVALID_LOCATION", f"The {field} city is ambiguous. Supply coordinates.", 400)
                if not CensusPlace.objects.exists():
                    raise TripError("LOCATION_DATA_UNAVAILABLE", "Import the Census place data first.", 503)
                raise TripError("INVALID_LOCATION", f"The {field} city and state were not found.", 400)

    if isinstance(value, dict) and value.keys() == {"lat", "lon"}:
        lat, lon = value["lat"], value["lon"]
        if type(lat) in (int, float) and type(lon) in (int, float):
            try:
                latitude, longitude = parse_coordinates(lat, lon)
            except ValueError as error:
                raise TripError("INVALID_LOCATION", f"The {field} coordinates are invalid.", 400) from error
            index = boundary_index()
            if not len(index):
                raise TripError("LOCATION_DATA_UNAVAILABLE", "Import the US state boundaries first.", 503)
            if index.query(Point(longitude, latitude), predicate="covered_by").size:
                return longitude, latitude
            raise TripError("INVALID_LOCATION", f"The {field} coordinates must be in a US state or DC.", 400)

    raise TripError("INVALID_LOCATION", f"Supply {field} as a US city and state or as numeric lat and lon.", 400)
