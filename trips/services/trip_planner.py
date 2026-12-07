"""Plan fuel stops on a base route and verify them using actual driving legs."""

import logging
from dataclasses import dataclass
from decimal import Decimal
from time import monotonic

from django.conf import settings

from trips.services.coordinates import METRES_PER_MILE, Coordinate, distance_metres
from trips.services.directions import DirectionsClient, DrivingRoute
from trips.services.errors import TripError
from trips.services.optimizer import (
    MAX_RANGE_MILES, FuelPlan, NoFeasibleFuelPlan, StationCandidate,
    plan_fuel_purchases, plan_fuel_purchases_on_legs,
)
from trips.services.station_matching import MatchedStation, match_stations


logger = logging.getLogger(__name__)
FULL_TANK_METRES = MAX_RANGE_MILES * METRES_PER_MILE
ENDPOINT_SNAP_METRES = 1000


@dataclass(frozen=True)
class PlannedTrip:
    route: DrivingRoute
    fuel: FuelPlan
    waypoints: tuple[MatchedStation, ...]
    provider_calls: int


class _VerificationFailure(Exception):
    def __init__(self, *, rejected=(), gap=None):
        self.rejected = rejected
        self.gap = gap


def _choose_stops(distance: Decimal, candidates: list[MatchedStation]) -> tuple[MatchedStation, ...]:
    # A station can appear more than once along a route, so identify each visit by position in the list.
    plan = plan_fuel_purchases(distance, (
        StationCandidate(str(index), candidate.mile, candidate.station.price_per_gallon)
        for index, candidate in enumerate(candidates)
    ))
    return tuple(candidates[int(stop.station_id)] for stop in plan.fuel_stops)


def _check_endpoint_snaps(route: DrivingRoute, start: Coordinate, finish: Coordinate) -> None:
    if (distance_metres(route.points[0], start) > ENDPOINT_SNAP_METRES or
            distance_metres(route.points[-1], finish) > ENDPOINT_SNAP_METRES):
        raise TripError("ROUTING_BAD_RESPONSE", "The route endpoints were snapped too far away.", 502)


def _verify_stops(client: DirectionsClient, start: Coordinate, finish: Coordinate,
                  selected: tuple[MatchedStation, ...]) -> PlannedTrip:
    waypoints = (start, *(match.station.coordinates for match in selected), finish)
    try:
        route = client.route(waypoints)
    except TripError as error:
        if error.code == "NO_ROAD_ROUTE":
            raise _VerificationFailure() from error
        raise

    _check_endpoint_snaps(route, start, finish)
    rejected = tuple(match for match, index in zip(selected, route.waypoint_indices[1:-1], strict=True)
                     if distance_metres(match.station.coordinates, route.points[index]) > settings.ORS_STATION_SNAP_METRES)
    if rejected:
        raise _VerificationFailure(rejected=rejected)
    for index, metres in enumerate(route.leg_metres):
        if metres > FULL_TANK_METRES:
            raise _VerificationFailure(gap=(index, metres))

    fuel = plan_fuel_purchases_on_legs(route.leg_metres, (
        (str(index), match.station.price_per_gallon) for index, match in enumerate(selected)
    ))
    return PlannedTrip(route, fuel, selected, client.attempts)


def _repair_stops(distance: Decimal, candidates: list[MatchedStation], selected: tuple[MatchedStation, ...],
                  error: _VerificationFailure) -> tuple[MatchedStation, ...] | None:
    if error.gap is not None:
        index, gap_metres = error.gap
        left = selected[index - 1].mile if index else Decimal(0)
        right = selected[index].mile if index < len(selected) else distance
        # Estimate which unused stop best splits the long leg. The next response supplies real distances.
        options = []
        for candidate in candidates:
            if left < candidate.mile < right and candidate not in selected:
                fraction = (candidate.mile - left) / (right - left)
                longest_half = max(fraction, 1 - fraction) * gap_metres
                if longest_half <= FULL_TANK_METRES:
                    options.append((longest_half, candidate))
        if options:
            _, replacement = min(options, key=lambda item: (item[0], item[1].station.price_per_gallon,
                                                            item[1].station.station_id))
            return (*selected[:index], replacement, *selected[index:])
        return None

    # When the provider does not identify the failed waypoint, try omitting each selected stop locally.
    exclusions = (error.rejected,) if error.rejected else ((match,) for match in selected)
    for excluded in exclusions:
        try:
            repaired = _choose_stops(distance, [candidate for candidate in candidates if candidate not in excluded])
        except NoFeasibleFuelPlan:
            continue
        if repaired and repaired != selected:
            return repaired
    return None


def _no_verified_plan() -> TripError:
    return TripError("NO_VERIFIED_FUEL_PLAN", "No feasible fuel plan could be verified with the available stations.", 422)


def plan_trip(start: Coordinate, finish: Coordinate) -> PlannedTrip:
    started = monotonic()
    client = DirectionsClient()
    candidate_count = 0
    outcome = "error"
    try:
        if start == finish:
            outcome = "same_location"
            return PlannedTrip(DrivingRoute((start,), (), ()), plan_fuel_purchases(0, []), (), 0)

        base = client.route((start, finish))
        _check_endpoint_snaps(base, start, finish)
        if sum(base.leg_metres) <= FULL_TANK_METRES:
            outcome = "starting_tank"
            return PlannedTrip(base, plan_fuel_purchases_on_legs(base.leg_metres, ()), (), client.attempts)

        candidates = match_stations(base)
        candidate_count = len(candidates)
        try:
            selected = _choose_stops(base.distance_miles, candidates)
        except NoFeasibleFuelPlan as error:
            raise _no_verified_plan() from error

        for can_repair in (True, False):
            try:
                result = _verify_stops(client, start, finish, selected)
                break
            except _VerificationFailure as error:
                if not can_repair:
                    raise _no_verified_plan() from error
                repaired = _repair_stops(base.distance_miles, candidates, selected, error)
                if not repaired:
                    raise _no_verified_plan() from error
                selected = repaired
        outcome = "verified"
        return result
    except TripError as error:
        outcome = error.code
        raise
    finally:
        logger.info("trip plan outcome=%s elapsed_ms=%.1f provider_ms=%.1f calls=%d candidates=%d",
                    outcome, (monotonic() - started) * 1000, client.provider_seconds * 1000,
                    client.attempts, candidate_count)
