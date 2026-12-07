"""Check whether Geoapify results identify individual stations during import."""

import re


FUEL_CATEGORIES = {"service.vehicle.fuel", "commercial.convenience", "commercial.gas"}
STORE_NUMBER = re.compile(r"\s*#\s*([0-9]+)\s*$")
HOUSE_NUMBER = re.compile(r"^([0-9]+[a-zA-Z]?)\s+")


def _name_key(value):
    if not isinstance(value, str):
        return ""
    return "".join(char for char in value.casefold() if char.isalnum())


def station_name_key(value):
    return _name_key(STORE_NUMBER.sub("", value))


def _full_match_in_state(station, result):
    rank = result.get("rank")
    return (
        isinstance(rank, dict) and rank.get("match_type") == "full_match"
        and result.get("country_code") == "us"
        and str(result.get("state_code", "")).upper() == station.state
    )


def matches_street_address(station, result):
    """Check the house number and precision of a result already matched to its query."""
    number = HOUSE_NUMBER.match(station.address)
    return (
        number is not None
        and _full_match_in_state(station, result)
        and result.get("result_type") in ("building", "amenity")
        and str(result.get("housenumber", "")).casefold() == number[1].casefold()
    )


def _road_numbers(value, state):
    if not isinstance(value, str):
        return set()
    pattern = (
        rf"\b(?:(?P<interstate>I(?:NTERSTATE)?)|(?P<us>U\.?S\.?(?:\s+(?:ROUTE|HWY|HIGHWAY))?)|"
        rf"(?P<state>SR|STATE\s+(?:ROUTE|HWY|HIGHWAY)|{re.escape(state)}))"
        r"[\s.-]*(?P<number>[0-9]+[A-Z]?)\b"
    )
    return {
        (kind, match["number"])
        for match in re.finditer(pattern, value.upper())
        for kind in ("interstate", "us", "state")
        if match[kind]
    }


def name_match_evidence(station, result, *, same_name_in_city):
    """Return identifying evidence for a station-name query, if any."""
    name = result.get("name")
    category = result.get("category")
    if not (
        result.get("result_type") == "amenity"
        and (category is None or (isinstance(category, str) and category in FUEL_CATEGORIES))
        and _full_match_in_state(station, result)
        and _name_key(result.get("city")) == _name_key(station.city)
        and isinstance(name, str) and station_name_key(name)
        and station_name_key(name) == station_name_key(station.name)
    ):
        return None

    wanted = STORE_NUMBER.search(station.name)
    returned = STORE_NUMBER.search(name)
    ref = str(result.get("ref", "")).strip()
    refs = {int(ref)} if re.fullmatch(r"[0-9]+", ref) else set()
    if returned:
        refs.add(int(returned[1]))
    if wanted and refs:
        # An explicit but different branch number overrides a road match.
        return "store number" if refs == {int(wanted[1])} else None

    street = result.get("street")
    if same_name_in_city == 1 and category in FUEL_CATEGORIES and (
        (_name_key(street) and _name_key(street) == _name_key(station.address))
        or _road_numbers(station.address, station.state) & _road_numbers(street, station.state)
    ):
        return "road"
    return None
