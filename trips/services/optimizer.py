"""Plan fuel purchases along a fixed driving route."""

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from itertools import accumulate

from trips.services.coordinates import METRES_PER_MILE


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
    return _plan_purchases(
        distance_miles,
        ((station.station_id, station.distance_from_start_miles, station.price_per_gallon) for station in stations),
        Decimal(1),
    )


def plan_fuel_purchases_on_legs(
    leg_metres: tuple[Decimal, ...], stations: Iterable[tuple[str, Decimal]],
) -> FuelPlan:
    """Recalculate purchases using exact provider distances between routed stops."""
    return _plan_purchases(
        sum(leg_metres, Decimal(0)),
        ((station_id, position, price) for (station_id, price), position in
         zip(stations, accumulate(leg_metres[:-1]), strict=True)),
        METRES_PER_MILE,
    )


def _plan_purchases(distance, stations, units_per_mile: Decimal) -> FuelPlan:
    distance = _nonnegative_decimal(distance, "Trip distance")
    candidates = []
    distance_scale = min(0, distance.as_tuple().exponent)
    price_precision = 0
    for station_id, position, price in stations:
        position = _nonnegative_decimal(position, "Station distance")
        price = _nonnegative_decimal(price, "Fuel price")
        if position > distance:
            raise ValueError("Station distance must be within the trip.")
        if not price:
            raise ValueError("Fuel price must be positive.")
        candidates.append((station_id, position, price))
        distance_scale = min(distance_scale, position.as_tuple().exponent)
        price_precision = max(price_precision, len(price.as_tuple().digits), price.adjusted() + 1)
    candidates.sort(key=lambda station: station[1])

    full_range = MAX_RANGE_MILES * units_per_mile
    distance_scale = min(distance_scale, full_range.as_tuple().exponent)
    distance_precision = max(distance.adjusted(), full_range.adjusted()) + 2 - distance_scale
    with localcontext() as context:
        context.prec = max(context.prec, distance_precision + price_precision + 2)
        return _plan_along_route(distance, candidates, units_per_mile, full_range)


def _plan_along_route(distance, candidates, units_per_mile, full_range) -> FuelPlan:
    units_per_gallon = units_per_mile * MILES_PER_GALLON
    # Track the farthest position the vehicle can reach with its current fuel.
    reachable = full_range
    purchases = []
    for index, (station_id, position, price) in enumerate(candidates):
        if position > reachable:
            raise NoFeasibleFuelPlan("The next station is beyond the vehicle's remaining range.")

        # The finish acts as a zero-price point at the end of the route.
        target = min(position + full_range, distance)
        for next_index in range(index + 1, len(candidates)):
            _, later_position, later_price = candidates[next_index]
            if later_position > target:
                break
            if later_price < price:
                target = later_position
                break

        if target > reachable:
            amount = target - reachable
            gallons = amount / units_per_gallon
            cost = (amount * price / units_per_gallon).quantize(CENT, rounding=ROUND_HALF_UP)
            purchases.append(FuelStop(station_id, position / units_per_mile, price, gallons, cost))
            reachable = target

    if distance > reachable:
        raise NoFeasibleFuelPlan("The finish is beyond the vehicle's remaining range.")

    return FuelPlan(
        fuel_consumed_gallons=distance / units_per_gallon,
        fuel_stops=tuple(purchases),
        total_fuel_cost_usd=sum((stop.cost_usd for stop in purchases), Decimal("0.00")),
        ending_fuel_gallons=(reachable - distance) / units_per_gallon,
    )
