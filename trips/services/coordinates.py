from decimal import Decimal
from math import asin, cos, radians, sin, sqrt


Coordinate = tuple[float, float]  # Longitude, latitude.
EARTH_RADIUS_METRES = 6_371_008.8
METRES_PER_MILE = Decimal("1609.344")
US_STATES = frozenset(
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS "
    "MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split()
)


def parse_coordinates(latitude, longitude):
    """Return a finite latitude and longitude in decimal degrees."""
    if isinstance(latitude, bool) or isinstance(longitude, bool):
        raise ValueError("Latitude and longitude must be numbers.")
    try:
        latitude, longitude = float(latitude), float(longitude)
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError("Latitude and longitude must be numbers.") from error

    if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
        raise ValueError("Latitude must be between -90 and 90 and longitude between -180 and 180.")
    return latitude, longitude


def longitude_delta(longitude: float, reference: float) -> float:
    return (longitude - reference + 180) % 360 - 180


def distance_metres(first: Coordinate, second: Coordinate) -> float:
    lon_a, lat_a = first
    lon_b, lat_b = second
    lat_delta = radians(lat_b - lat_a)
    lon_delta = radians(longitude_delta(lon_b, lon_a))
    haversine = sin(lat_delta / 2) ** 2 + cos(radians(lat_a)) * cos(radians(lat_b)) * sin(lon_delta / 2) ** 2
    return 2 * EARTH_RADIUS_METRES * asin(sqrt(min(1, haversine)))
