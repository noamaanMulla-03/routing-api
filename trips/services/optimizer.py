"""Plan fuel purchases along a fixed driving route."""

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext


MILES_PER_GALLON = Decimal("10")
TANK_GALLONS = Decimal("50")
MAX_RANGE_MILES = TANK_GALLONS * MILES_PER_GALLON
CENT = Decimal("0.01")


class NoFeasibleFuelPlan(ValueError):
    """The vehicle cannot complete the route with the supplied stations."""


@dataclass(frozen=True)
class StationCandidate:
    station_id: str
    distance_from_start_miles: Decimal
    price_per_gallon: Decimal


@dataclass(frozen=True)
class FuelStop:
    station_id: str
    distance_from_start_miles: Decimal
    price_per_gallon: Decimal
    gallons_bought: Decimal
    cost_usd: Decimal


@dataclass(frozen=True)
class FuelPlan:
    fuel_consumed_gallons: Decimal
    fuel_stops: tuple[FuelStop, ...]
    total_fuel_cost_usd: Decimal
    ending_fuel_gallons: Decimal


def _nonnegative_decimal(value, label: str) -> Decimal:
    try:
        number = Decimal(str(value))
    except InvalidOperation as error:
        raise ValueError(f"{label} must be a finite nonnegative number.") from error
    if not number.is_finite() or number < 0:
        raise ValueError(f"{label} must be a finite nonnegative number.")
    return number


def plan_fuel_purchases(
    distance_miles: Decimal | int | float | str,
    stations: Iterable[StationCandidate],
) -> FuelPlan:
    """Plan purchases from a full tank along a route with fixed mile markers."""
    distance = _nonnegative_decimal(distance_miles, "Trip distance")
    candidates = []
    distance_scale = min(0, distance.as_tuple().exponent)
    price_precision = 0
    for station in stations:
        mile = _nonnegative_decimal(station.distance_from_start_miles, "Station distance")
        price = _nonnegative_decimal(station.price_per_gallon, "Fuel price")
        if mile > distance:
            raise ValueError("Station distance must be within the trip.")
        if not price:
            raise ValueError("Fuel price must be positive.")
        candidates.append(StationCandidate(station.station_id, mile, price))
        distance_scale = min(distance_scale, mile.as_tuple().exponent)
        price_precision = max(price_precision, len(price.as_tuple().digits), price.adjusted() + 1)
    candidates.sort(key=lambda station: station.distance_from_start_miles)

    # Keep enough digits for the full-tank limit, even just below a mile boundary.
    distance_precision = max(distance.adjusted(), MAX_RANGE_MILES.adjusted()) + 2 - distance_scale
    with localcontext() as context:
        context.prec = max(context.prec, distance_precision + price_precision + 2)
        return _plan_along_route(distance, candidates)


def _plan_along_route(distance: Decimal, candidates: list[StationCandidate]) -> FuelPlan:
    # Track how far the vehicle can get on its current fuel in route miles.
    reachable_mile = MAX_RANGE_MILES
    purchases = []
    for index, station in enumerate(candidates):
        mile = station.distance_from_start_miles
        if mile > reachable_mile:
            raise NoFeasibleFuelPlan("The next station is beyond the vehicle's remaining range.")

        # The finish acts as a zero-price point at the end of the route.
        target_mile = min(mile + MAX_RANGE_MILES, distance)
        for next_index in range(index + 1, len(candidates)):
            later = candidates[next_index]
            if later.distance_from_start_miles > target_mile:
                break
            if later.price_per_gallon < station.price_per_gallon:
                target_mile = later.distance_from_start_miles
                break

        if target_mile > reachable_mile:
            gallons = (target_mile - reachable_mile) / MILES_PER_GALLON
            cost = (gallons * station.price_per_gallon).quantize(CENT, rounding=ROUND_HALF_UP)
            purchases.append(FuelStop(station.station_id, mile, station.price_per_gallon, gallons, cost))
            reachable_mile = target_mile

    if distance > reachable_mile:
        raise NoFeasibleFuelPlan("The finish is beyond the vehicle's remaining range.")

    return FuelPlan(
        fuel_consumed_gallons=distance / MILES_PER_GALLON,
        fuel_stops=tuple(purchases),
        total_fuel_cost_usd=sum((stop.cost_usd for stop in purchases), Decimal("0.00")),
        ending_fuel_gallons=(reachable_mile - distance) / MILES_PER_GALLON,
    )
