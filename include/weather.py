"""
NOAA daily weather for Boston Logan Airport (GHCN-Daily station USW00014739).

Source: NCEI Access Data Service, dataset `daily-summaries`. No token needed.
What we found when we checked it on 10/20/2026 (details in docs/data-notes.md):
- Data runs about 4 days behind the calendar date (on 10/20 the newest day was 10/16).
- Recent days come from the NWS preliminary CF6 summaries (source flag "1") and can be revised,
  so every run re-pulls the last 14 days and stg_weather__daily keeps the latest load of each date.
- An empty date range and a wrong station ID both come back as HTTP 200 with `[]`, so an empty
  pull doesn't prove the request was right. check_volume catches that.
- A malformed request (e.g. start after end) comes back as 400 with a JSON error message.

Values arrive as strings, some space-padded ("  230"). They stay strings here and in the raw
table; stg_weather__daily casts them.

No Google libraries in this file, so it runs anywhere: the DAG, unit tests, the local DuckDB check.

Pull a sample for the local check (see tests/run_dbt_locally.py):
    python -m include.weather --start 2025-06-01 --out sample_data
"""

import argparse
import json
import os
from datetime import date, datetime, timedelta, timezone

import requests

API_URL = "https://www.ncei.noaa.gov/access/services/data/v1"
STATION = os.environ.get("NOAA_STATION", "USW00014739")  # Boston Logan

# Logan's ASOS measures in °F and inches. GHCN stores tenths of °C / mm, and units=standard
# converts back, so the numbers match the NWS climate reports for Boston.
# Logan doesn't report snow depth (SNWD) or average temperature (TAVG) in this dataset.
DATA_TYPES = [
    "TMAX", "TMIN",        # daily max / min temperature (°F)
    "PRCP", "SNOW",        # precipitation and snowfall (inches)
    "AWND",                # average wind speed (mph)
    "WSF2", "WSF5",        # fastest 2-minute wind, fastest 5-second gust (mph)
    "WT01", "WT02",        # fog, heavy fog
    "WT03",                # thunder
    "WT04", "WT05",        # ice pellets / sleet, hail
    "WT06",                # glaze or rime (freezing rain)
    "WT08",                # smoke or haze
    "WT09",                # blowing or drifting snow
    "WT11",                # high or damaging winds
]
# Present on every one of the 473 days pulled on 10/20. If one disappears from a whole pull, the
# source has changed shape and the load should stop. SNOW and the WT flags can be absent on a
# given day (WT flags only appear on days the event happened), so they aren't required.
REQUIRED_FIELDS = ["DATE", "STATION", "TMAX", "TMIN", "PRCP"]
KNOWN_FIELDS = ["DATE", "STATION"] + [f for t in DATA_TYPES for f in (t, f"{t}_ATTRIBUTES")]

# Raw table columns, all STRING: NOAA's field names, lower-cased. Metadata columns are added after.
RAW_COLUMNS = [f.lower() for f in KNOWN_FIELDS]
SOURCE_NAME = "noaa_ncei_ads"

# Re-pull window. The DAG runs weekly, so 14 days reaches a week past the previous run's window:
# nothing falls between runs, and the days NOAA was still revising get pulled a second time.
LOOKBACK_DAYS = 14
NOAA_LAG_DAYS = 3       # newest published day is about run_date - 3 (run_date = yesterday)
MIN_VOLUME_RATIO = 0.7  # fail if a pull returns fewer than 70% of the days that should exist
BACKFILL_START = date(2025, 6, 1)  # 311 NEW SYSTEM starts 8/1/2025; 30-day windows need June


def pull_window(run_date: date, start: date | None = None) -> tuple[date, date]:
    """Dates to request: the LOOKBACK_DAYS ending on run_date, or start..run_date for a backfill."""
    if start is None:
        start = run_date - timedelta(days=LOOKBACK_DAYS - 1)
    if start > run_date:
        raise ValueError(f"start {start} is after run date {run_date}")
    return start, run_date


def request_params(start: date, end: date, station: str = STATION) -> dict:
    return {
        "dataset": "daily-summaries",
        "stations": station,
        "startDate": start.isoformat(),
        "endDate": end.isoformat(),
        "dataTypes": ",".join(DATA_TYPES),
        "units": "standard",
        "includeAttributes": "true",
        "format": "json",
    }


def fetch(start: date, end: date, station: str = STATION) -> requests.Response:
    """One call covers any date range (15 months is ~200 KB and under a second).
    Status handling is left to the caller, which knows whether to skip or fail."""
    return requests.get(API_URL, params=request_params(start, end, station), timeout=60)


def check_schema(records: list[dict], station: str = STATION) -> list[str]:
    """Fail if a required field is missing from the whole pull, or a row is for another station.
    Returns any fields we don't know (logged by the caller, not loaded)."""
    if not records:
        return []
    seen = {k for r in records for k in r}
    missing = [f for f in REQUIRED_FIELDS if f not in seen]
    if missing:
        raise ValueError(f"NOAA response is missing {missing}; fields seen: {sorted(seen)}")
    stations = {r.get("STATION") for r in records}
    if stations != {station}:
        raise ValueError(f"expected only station {station}, got {sorted(map(str, stations))}")
    return sorted(seen - set(KNOWN_FIELDS))


def expected_days(start: date, end: date, lag: int = NOAA_LAG_DAYS) -> int:
    """Days in the window NOAA should have published already."""
    return max(0, ((end - timedelta(days=lag)) - start).days + 1)


def check_volume(n_rows: int, start: date, end: date, lag: int = NOAA_LAG_DAYS) -> int:
    """Fail if the pull returned fewer than MIN_VOLUME_RATIO of the days that should exist.
    Returns the expected count. A window that is all inside NOAA's lag expects 0 and always passes."""
    expected = expected_days(start, end, lag)
    if n_rows < MIN_VOLUME_RATIO * expected:
        raise ValueError(
            f"NOAA returned {n_rows} days for {start}..{end}; expected about {expected} "
            f"(window minus the {lag}-day publishing lag). Is NOAA behind, or is the station ID wrong?"
        )
    return expected


def to_raw_rows(records: list[dict], loaded_at: datetime) -> list[dict]:
    """One raw row per record: known fields only, values untouched (still strings), plus metadata."""
    stamp = loaded_at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f+00:00")
    return [
        {**{f.lower(): r.get(f) for f in KNOWN_FIELDS}, "_loaded_at": stamp, "_source": SOURCE_NAME}
        for r in records
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description="Pull Logan weather to an NDJSON file (for the local DuckDB check).")
    parser.add_argument("--start", type=date.fromisoformat, default=BACKFILL_START)
    parser.add_argument("--end", type=date.fromisoformat, default=date.today() - timedelta(days=1))
    parser.add_argument("--out", default="sample_data")
    args = parser.parse_args()

    resp = fetch(args.start, args.end)
    resp.raise_for_status()
    records = resp.json()
    new_fields = check_schema(records)
    expected = check_volume(len(records), args.start, args.end)
    rows = to_raw_rows(records, datetime.now(timezone.utc))

    os.makedirs(args.out, exist_ok=True)
    path = os.path.join(args.out, "weather_daily.json")
    with open(path, "w") as f:
        f.write("\n".join(json.dumps(r) for r in rows))
    dates = [r["date"] for r in rows]
    print(f"{len(rows)} days ({min(dates)} to {max(dates)}; ~{expected} expected) -> {path}")
    if new_fields:
        print(f"fields not in the raw schema (not saved): {new_fields}")


if __name__ == "__main__":
    main()
