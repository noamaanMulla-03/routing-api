# Fuel route planner

The Django project currently imports the US station price catalog into SQLite.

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
