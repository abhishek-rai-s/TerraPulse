
import time
import math
import requests
import pandas as pd


import geopandas as gpd  # type: ignore[import-not-found]


from pathlib import Path
from shapely.geometry import Point, box
from shapely.ops import transform
from shapely.prepared import prep
from pyproj import Transformer


# ============================================================
# 1. CONFIGURATION
# ============================================================

API_URL = "https://indiawris.gov.in/Dataset/Ground Water Level"

# Observation period
START_DATE = "2023-11-01"
END_DATE = "2026-10-28"

# API pagination
PAGE_SIZE = 1000
MAX_PAGES = 10000
REQUEST_DELAY = 0.2

# District boundary GeoJSON, located next to this script
BOUNDARY_FILE = Path(__file__).parent / "data" / "Shapefiles" / "INDIA_DISTRICTS.gpkg"

# Bounding box: (min_lon, min_lat, max_lon, max_lat)
# Example coordinates around Bhopal; replace with your AOI.
BBOX = (77.20, 23.10, 77.60, 23.40)

# "bbox" = only stations inside the rectangle
# "buffer" = rectangle plus surrounding buffer
MODE = "buffer"
BUFFER_KM = 10

# None means try all agencies available to this endpoint.
AGENCY_NAME = "CGWB"

OUTPUT_CSV = Path(__file__).with_name(
    "groundwater_spatial_results.csv"
)

# Optional: print progress for every API page
VERBOSE = True


# ============================================================
# 2. HELPERS
# ============================================================

def normalize_name(value):
    """Normalize a field name for case-insensitive matching."""
    return "".join(
        ch.lower() for ch in str(value)
        if ch.isalnum()
    )


def find_field(columns, candidates):
    """Find a matching field in a GeoDataFrame."""
    lookup = {
        normalize_name(column): column
        for column in columns
    }

    for candidate in candidates:
        key = normalize_name(candidate)
        if key in lookup:
            return lookup[key]

    return None


def find_records(obj):
    """Extract a list of observation dictionaries from JSON."""

    if isinstance(obj, list):
        if not obj:
            return []

        if all(isinstance(item, dict) for item in obj):
            return obj

        candidates = [
            find_records(item)
            for item in obj
            if isinstance(item, (dict, list))
        ]

        candidates = [x for x in candidates if x]
        return max(candidates, key=len) if candidates else []

    if isinstance(obj, dict):
        preferred_keys = [
            "content",
            "records",
            "results",
            "data",
            "items",
            "groundWaterLevel",
            "groundwaterLevel",
            "result",
        ]

        for key in preferred_keys:
            if key in obj:
                result = find_records(obj[key])
                if result:
                    return result

        candidates = [
            find_records(value)
            for value in obj.values()
            if isinstance(value, (dict, list))
        ]

        candidates = [x for x in candidates if x]
        return max(candidates, key=len) if candidates else []

    return []


# ============================================================
# 3. LOAD DISTRICT BOUNDARIES
# ============================================================


def load_district_boundaries():

    if not BOUNDARY_FILE.exists():
        raise FileNotFoundError(
            f"District boundary file not found: {BOUNDARY_FILE}"
        )

    print("Loading district boundaries from GeoPackage...")

    # Read the default layer.
    # If the file contains multiple layers, inspect them with:
    # print(gpd.list_layers(BOUNDARY_FILE))
    districts = gpd.read_file(BOUNDARY_FILE)

    print("Available columns:", districts.columns.tolist())
    print("CRS:", districts.crs)

    if districts.empty:
        raise ValueError("The GeoPackage contains no features.")

    if districts.crs is None:
        raise ValueError(
            "The GeoPackage has no CRS. "
            "Its correct CRS must be assigned before reprojection."
        )

    districts = districts.to_crs("EPSG:4326")

    state_col = find_field(
        districts.columns,
        [
            "stateName",
            "state_name",
            "state",
            "st_nm",
            "statename",
            "state_ut",
            "STATE",
            "STATE_NAME",
            "pc11_state_id"
        ],
    )

    district_col = find_field(
        districts.columns,
        [
            "districtName",
            "district_name",
            "district",
            "dist_name",
            "dtname",
            "districtname",
            "DISTRICT",
            "DISTRICT_NAME",
            "pc11_district_id"
        ],
    )

    if state_col is None or district_col is None:
        raise ValueError(
            "Could not identify state and district fields. "
            "Check the column names printed above and add "
            "the appropriate names to the candidate lists."
        )

    districts = districts[
        [state_col, district_col, "geometry"]
    ].copy()

    districts = districts.rename(
        columns={
            state_col: "stateName",
            district_col: "districtName",
        }
    )

    districts = districts.dropna(
        subset=["stateName", "districtName", "geometry"]
    )

    districts = districts[
        ~districts.geometry.is_empty
    ].copy()

    invalid = ~districts.geometry.is_valid

    if invalid.any():
        districts.loc[invalid, "geometry"] = (
            districts.loc[invalid, "geometry"].make_valid()
        )

    print("State field:", state_col)
    print("District field:", district_col)
    print("District features:", len(districts))
    print("Unique states:", districts["stateName"].nunique())
    print("Unique districts:", districts["districtName"].nunique())

    return districts


# ============================================================
# 4. CREATE SPATIAL SEARCH GEOMETRY
# ============================================================

def make_search_geometry():

    min_lon, min_lat, max_lon, max_lat = BBOX

    if not (
        -180 <= min_lon < max_lon <= 180
        and -90 <= min_lat < max_lat <= 90
    ):
        raise ValueError(
            "Invalid BBOX. Expected "
            "(min_lon, min_lat, max_lon, max_lat)."
        )

    if MODE not in ("bbox", "buffer"):
        raise ValueError("MODE must be 'bbox' or 'buffer'.")

    if BUFFER_KM < 0:
        raise ValueError("BUFFER_KM cannot be negative.")

    bbox_geometry = box(
        min_lon, min_lat, max_lon, max_lat
    )

    if MODE == "bbox" or BUFFER_KM == 0:
        return bbox_geometry

    center_lon = (min_lon + max_lon) / 2
    center_lat = (min_lat + max_lat) / 2

    # Local UTM projection for distances in metres.
    zone = max(
        1, min(60, int((center_lon + 180) // 6) + 1)
    )

    epsg = (
        (32600 if center_lat >= 0 else 32700) + zone
    )

    transformer = Transformer.from_crs(
        "EPSG:4326",
        f"EPSG:{epsg}",
        always_xy=True,
    )

    projected_bbox = transform(
        transformer.transform,
        bbox_geometry,
    )

    buffered = projected_bbox.buffer(BUFFER_KM * 1000)

    inverse_transformer = Transformer.from_crs(
        f"EPSG:{epsg}",
        "EPSG:4326",
        always_xy=True,
    )

    return transform(
        inverse_transformer.transform,
        buffered,
    )


# ============================================================
# 5. FIND DISTRICTS INTERSECTING THE SEARCH AREA
# ============================================================

def find_intersecting_districts(districts, search_geometry):

    print("\nFinding districts intersecting the AOI...")

    mask = districts.geometry.intersects(search_geometry)

    matches = districts.loc[
        mask, ["stateName", "districtName"]
    ].drop_duplicates()

    matches = matches.sort_values(
        ["stateName", "districtName"]
    ).reset_index(drop=True)

    if matches.empty:
        raise RuntimeError(
            "No districts intersect the bounding box. "
            "Check the coordinates and boundary file."
        )

    print(f"Districts to query: {len(matches)}")

    print(
        matches.to_string(index=False)
    )

    return matches


# ============================================================
# 6. QUERY INDIA-WRIS FOR EACH DISTRICT
# ============================================================

def fetch_district_records(session, state_name, district_name):

    records_for_district = []

    headers = {
        "accept": "application/json",
        "User-Agent": "TerraPulse-Groundwater/1.0",
    }

    for page in range(MAX_PAGES):

        params = {
            "stateName": state_name,
            "districtName": district_name,
            "startdate": START_DATE,
            "enddate": END_DATE,
            "download": "true",
            "page": page,
            "size": PAGE_SIZE,
        }

        if AGENCY_NAME:
            params["agencyName"] = AGENCY_NAME

        try:
            response = session.post(
                API_URL,
                params=params,
                headers=headers,
                data="",
                timeout=120,
            )
        except requests.RequestException as exc:
            print(
                f"  Network error for {state_name}/"
                f"{district_name}, page {page}: {exc}"
            )
            break

        if response.status_code != 200:
            print(
                f"  API error for {state_name}/"
                f"{district_name}, page {page}: "
                f"HTTP {response.status_code}"
            )
            print(" ", response.text[:1000])
            break

        try:
            payload = response.json()
        except ValueError:
            print("  API response was not valid JSON.")
            break

        records = find_records(payload)

        if not records:
            if VERBOSE:
                print(f"  No records on page {page}.")
            break

        records_for_district.extend(records)

        if VERBOSE:
            print(
                f"  Page {page}: {len(records)} records"
            )

        # Standard pagination stop condition.
        if len(records) < PAGE_SIZE:
            break

        time.sleep(REQUEST_DELAY)

    return records_for_district


def fetch_all_districts(districts_to_query):

    all_records = []
    session = requests.Session()

    try:
        total = len(districts_to_query)

        for index, row in districts_to_query.iterrows():

            state_name = row["stateName"]
            district_name = row["districtName"]

            print(
                f"\n[{index + 1}/{total}] "
                f"{state_name} / {district_name}"
            )

            records = fetch_district_records(
                session,
                state_name,
                district_name,
            )

            all_records.extend(records)

            print(
                f"  District records retrieved: {len(records)}"
            )

    finally:
        session.close()

    if not all_records:
        raise RuntimeError(
            "No records retrieved from any district. "
            "Check API errors, filters, dates and agency."
        )

    df = pd.json_normalize(all_records)

    # Avoid duplicate observations if districts overlap
    # or the API returns repeated pages.
    df = df.drop_duplicates().reset_index(drop=True)

    print(
        f"\nTotal unique records retrieved: {len(df)}"
    )

    return df


# ============================================================
# 7. BUILD DATETIME COLUMN
# ============================================================

def add_datetime(df):

    df = df.copy()

    required = [
        "dataTime.year",
        "dataTime.monthValue",
        "dataTime.dayOfMonth",
    ]

    missing = [
        column for column in required
        if column not in df.columns
    ]

    if missing:
        raise ValueError(
            f"Missing API date fields: {missing}"
        )

    date_parts = {
        "year": pd.to_numeric(
            df["dataTime.year"], errors="coerce"
        ),
        "month": pd.to_numeric(
            df["dataTime.monthValue"], errors="coerce"
        ),
        "day": pd.to_numeric(
            df["dataTime.dayOfMonth"], errors="coerce"
        ),
    }

    for field in ["hour", "minute", "second"]:

        column = f"dataTime.{field}"

        if column in df.columns:
            date_parts[field] = pd.to_numeric(
                df[column], errors="coerce"
            ).fillna(0)
        else:
            date_parts[field] = 0

    df["datetime"] = pd.to_datetime(
        date_parts,
        errors="coerce",
    )

    # Include fractional seconds if present.
    if "dataTime.nano" in df.columns:

        nanos = pd.to_numeric(
            df["dataTime.nano"], errors="coerce"
        ).fillna(0)

        df["datetime"] += pd.to_timedelta(
            nanos, unit="ns"
        )

    return df


# ============================================================
# 8. FILTER OBSERVATIONS BY STATION COORDINATES
# ============================================================

def filter_observations(df, search_geometry):

    required = ["latitude", "longitude"]

    missing = [
        column for column in required
        if column not in df.columns
    ]

    if missing:
        raise ValueError(
            f"Missing station coordinate fields: {missing}"
        )

    df = df.copy()

    df["latitude"] = pd.to_numeric(
        df["latitude"], errors="coerce"
    )

    df["longitude"] = pd.to_numeric(
        df["longitude"], errors="coerce"
    )

    valid = (
        df["latitude"].between(-90, 90)
        & df["longitude"].between(-180, 180)
    )

    df = df.loc[valid].copy()

    # Prepare geometry for repeated point-in-polygon tests.
    search_area = prep(search_geometry)

    def is_inside(row):

        point = Point(
            row["longitude"],
            row["latitude"],
        )

        return search_area.covers(point)

    mask = df.apply(is_inside, axis=1)

    return df.loc[mask].copy()


# ============================================================
# 9. PRINT SUMMARY AND SAVE OUTPUT
# ============================================================

def print_summary(df, title):

    print("\n" + "=" * 65)
    print(title)
    print("=" * 65)

    print("Total observations:", len(df))

    if "stationCode" in df.columns:
        print(
            "Unique stations:",
            df["stationCode"].nunique(),
        )

    if "datetime" in df.columns:

        dates = df["datetime"].dropna()

        if not dates.empty:
            print("First observation:", dates.min())
            print("Latest observation:", dates.max())
        else:
            print("No valid observation dates.")

    if "state" in df.columns:
        print("States represented:", df["state"].nunique())

    if "district" in df.columns:
        print(
            "Districts represented:",
            df["district"].nunique(),
        )


def main():

    # A. Build AOI and load boundaries.
    search_geometry = make_search_geometry()

    districts = load_district_boundaries()

    # B. Identify the districts needed for this AOI.
    districts_to_query = find_intersecting_districts(
        districts,
        search_geometry,
    )

    # C. Query India-WRIS with mandatory administrative filters.
    all_df = fetch_all_districts(districts_to_query)

    # D. Construct observation datetime.
    all_df = add_datetime(all_df)

    print_summary(
        all_df,
        "ALL RETRIEVED DISTRICT RECORDS",
    )

    # E. Filter the actual station points against the AOI.
    filtered_df = filter_observations(
        all_df,
        search_geometry,
    )

    print_summary(
        filtered_df,
        "OBSERVATIONS INSIDE SELECTED AOI",
    )

    # F. Display useful fields first.
    preferred_columns = [
        "stationCode",
        "stationName",
        "latitude",
        "longitude",
        "agencyName",
        "state",
        "district",
        "dataValue",
        "unit",
        "datetime",
        "datatypeCode",
        "description",
        "stationType",
        "stationStatus",
        "wellType",
        "wellDepth",
        "wellAquiferType",
    ]

    display_columns = [
        column for column in preferred_columns
        if column in filtered_df.columns
    ]

    if filtered_df.empty:
        print("\nNo groundwater observations matched the AOI.")
    else:
        print("\nSample observations:")

        print(
            filtered_df[display_columns]
            .sort_values("datetime")
            .head(100)
            .to_string(index=False)
        )

    # G. Export filtered data.
    filtered_df.to_csv(
        OUTPUT_CSV,
        index=False,
    )

    print(f"\nFiltered CSV saved to:\n{OUTPUT_CSV}")

    # Save all retrieved records for troubleshooting.
    raw_output = Path(__file__).with_name(
        "groundwater_all_retrieved.csv"
    )

    all_df.to_csv(
        raw_output,
        index=False,
    )

    print(f"All retrieved records saved to:\n{raw_output}")


if __name__ == "__main__":
    main()
