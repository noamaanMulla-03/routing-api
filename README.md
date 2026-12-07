# Fuel route planner

Plan a US driving route and estimate where to buy fuel and how much to spend. Django uses the imported station catalog in SQLite and openrouteservice for driving directions.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python manage.py migrate
python manage.py test
```

Put the supplied CSV in the project root alongside `manage.py`. Git ignores this file. Run the import from the project root.

```bash
python manage.py import_stations fuel-prices-for-be-assessment.csv
```

The command upserts by OPIS ID and prints counts for skipped rows, price and address conflicts, and coordinate coverage among the imported IDs. Compare its counts with the [assessment brief](Django-Fuel-Route-Agent-Brief.md). Station prices use the median of distinct prices. Addresses that disagree are flagged for review.

## Station coordinate sources

Each confirmed station stores a `coordinate_source` label in SQLite. The local audit at `data/coordinate-recovery/station-coordinates.csv` records source links and, where available, the matching method and supporting evidence by OPIS ID.

| Source label | How it was used | Source |
| --- | --- | --- |
| `alltheplaces` | Chain and truck-stop location records from archived operator directories. | [All the Places](https://github.com/alltheplaces/alltheplaces) |
| `usda_directory` | Coordinates for matched stores in the SNAP retailer directory. | [USDA SNAP Retailer Locator data](https://www.arcgis.com/home/item.html?id=8b260f9a10b0459aa441ad8588c2251c) |
| `overture` | Place records matched by branch number, corroborated street address, or mapped highway junction. | [Overture Maps Places](https://docs.overturemaps.org/guides/places/) |
| `geoapify` | Batch geocoding results matched to station addresses or identifiable branches. | [Geoapify Batch Geocoding](https://apidocs.geoapify.com/docs/geocoding/batch/) |
| `operator_directory` | Coordinates obtained directly from the Yesway and Quarles directories. | [Yesway](https://yesway.com/professional-drivers/drivers-location/) · [Quarles](https://www.quarlesinc.com/fleet-fueling-products/quarles-fleet-fueling-sites/) |
| `epa_corroborated` | Active underground storage tank records matched to a station using a second source or mapped highway junction. | [EPA UST Finder](https://www.epa.gov/ust/ust-finder) |
| `osm` | Mapped fuel locations checked against interstate exits or road intersections. | [OpenStreetMap US Layercake](https://layercake.openstreetmap.us/layers/pois/) · [OpenInterstate releases](https://openinterstate.org/releases/) |
| `opis_sample` | Coordinates published in the public truck-stop report sample. | [OPIS Truckstop Spread Report sample](https://info.opisnet.com/hubfs/Product%20Campaigns/Truckstop%20Spread%20Report/OPIS%20Truckstop%20Spread%20Report%20Sample.pdf) |
| `afdc` | Alternative-fuel station records matched to a branch or highway junction. | [U.S. Department of Energy Alternative Fuels Data Center](https://afdc.energy.gov/data_download/new) |

For maps and exports, retain the relevant source credits. [© OpenStreetMap contributors](https://www.openstreetmap.org/copyright) · [Geoapify](https://www.geoapify.com/) · [Overture attribution and licensing](https://docs.overturemaps.org/attribution/)

## Save station coordinates

For one pin you checked on a map, pass its OPIS ID, latitude, and longitude in that order. Use the exact ID from the CSV, including any leading zeros.

```bash
python manage.py update_station_coordinates YOUR_OPIS_ID YOUR_LATITUDE YOUR_LONGITUDE
```

Use `--source alltheplaces` for a pin verified against All the Places, or `--source operator_directory` for a pin taken directly from the operator's directory.

For a batch, use `address, city, state, USA` from the station catalog to build each Geoapify query. In Postman, save the body of the completed `200 OK` GET response as JSON in `data/geoapify-results.json`. Preview the matches, then save them.

```bash
python manage.py import_station_coordinates data/geoapify-results.json --dry-run
python manage.py import_station_coordinates data/geoapify-results.json
```

For a directory of saved batches, pass the directory containing `manifest.json` and `result-01.json`, `result-02.json`, and so on.

```bash
python manage.py import_station_coordinates data/geoapify-remaining --dry-run
python manage.py import_station_coordinates data/geoapify-remaining
```

Street queries require a full U.S. building or amenity match with the same state and house number. The manifest links station-name queries to OPIS IDs. Name matches also require the same city and either the store number or a matching road that identifies one station in that city. Ambiguous and previously confirmed stations are skipped. Use the single command for pins that need manual review.

## Run the trip planner

Import the [Census Gazetteer places](https://www.census.gov/geographies/reference-files/time-series/geo/gazetteer-files.html) and [US state boundaries](https://www.census.gov/geographies/mapping-files/time-series/geo/cartographic-boundary.html) once. The endpoint uses these files to look up city names and validate coordinates locally.

```bash
mkdir -p data
curl -fL 'https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2026_Gazetteer/2026_Gaz_place_national.zip' -o data/us-places.zip
curl -fL 'https://www2.census.gov/geo/tiger/GENZ2024/shp/cb_2024_us_state_500k.zip' -o data/us-state-boundaries.zip
python manage.py import_places data/us-places.zip data/us-state-boundaries.zip
```

Copy `.env.example` to `.env` and set `ORS_API_KEY` to the key from your [HeiGIT dashboard](https://account.heigit.org/manage/key). Load the file in the same shell that starts Django.

```bash
source .env
python manage.py runserver
```

In Postman, send `POST http://127.0.0.1:8000/api/v1/trips/plan` with `Content-Type: application/json` and this request body.

```json
{
  "start": {"city": "Dallas", "state": "TX"},
  "finish": {"city": "Austin", "state": "TX"}
}
```

Either endpoint can also be supplied as `{"lat": 32.7767, "lon": -96.7970}`. The response `map` is a GeoJSON FeatureCollection containing the route and the fuel purchase pins. Save that object as a `.geojson` file to open it in a map viewer such as QGIS. The JSON also reports driving distance, gallons consumed, fuel purchases, and total cost in USD. Retain the response attribution when displaying the map.

The `X-Directions-Calls` response header shows how many provider requests were used. Identical locations use zero calls. Trips within the starting tank’s range use one call. Trips with fuel stops use a second call to verify the driving legs, with one additional call available for a repair.

The planner uses confirmed station pins within one mile of the base route and recalculates purchases from the verified driving legs. The local assessment snapshot has confirmed pins for 4,215 of 6,626 US stations (63.6%). Gaps in coverage and different base routes can change which stops are available. A trip with no feasible verified plan returns `NO_VERIFIED_FUEL_PLAN`. Restart Django after updating station coordinates or Census boundaries to refresh its spatial indexes.

`python manage.py test` runs without a routing key. The integration fixtures cover zero through three provider calls, the 1,005-mile reference trip, failed verification, and provider errors.

## Code walkthrough

| Where | Responsibility |
| --- | --- |
| [`trips/views.py`](trips/views.py) | `TripPlanView` validates the JSON request and formats the response, including GeoJSON and errors. |
| [`locations.py`](trips/services/locations.py) | Resolves city and state from SQLite or checks a coordinate against the Census state boundaries. |
| [`directions.py`](trips/services/directions.py) | Sends requests to openrouteservice and checks the geometry, distances, and waypoint order in the response. |
| [`trip_planner.py`](trips/services/trip_planner.py) | Manages the directions call budget, selects stops, verifies station access, and tries one repair if verification fails. |
| [`station_matching.py`](trips/services/station_matching.py) | Uses a spatial index of confirmed stations to find nearby pins. It projects each pin onto the route and measures mileage from the start along the route. |
| [`optimizer.py`](trips/services/optimizer.py) | Calculates purchases for a fixed route using Decimal arithmetic. It runs on provisional mile markers and again on verified driving legs. |
| [`station_geocoding.py`](trips/services/station_geocoding.py) | Checks street-address and branch matches during the Geoapify import. The command handles reading the files, reporting, and saving the matches. |

The optimizer tracks the farthest point the vehicle can reach with its fuel on board. It buys enough to reach the first cheaper stop within range, or enough to reach the finish or fill the tank if there is no reachable cheaper stop. Verification uses the provider’s distances in metres for range checks. Each purchase is rounded to cents before the displayed costs are summed.

Station and Census imports run separately from trip requests. A fresh fuel-price import provides prices and addresses. Confirmed coordinates come from the separate coordinate import or reviewed overrides. Longer trips depend on that coverage, so the local SQLite catalog can produce results that a fresh price-only import cannot.

Request errors use an `error` object with a `code` and `message`.

| HTTP status | When it occurs |
| --- | --- |
| `400` | The JSON or either location is invalid. |
| `422` | There is no road route, no verified fuel plan, or the request exceeds a provider limit. |
| `502` | The provider returns inconsistent distances, geometry, or waypoints. |
| `503` | The routing service or the local location reference data is unavailable. |
