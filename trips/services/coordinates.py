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
