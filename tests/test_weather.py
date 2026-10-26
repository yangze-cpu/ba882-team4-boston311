"""Unit tests for include/weather.py. No network, no GCP: run with `python -m pytest tests/`."""

from datetime import date, datetime, timedelta, timezone

import pytest

from include.weather import (
    LOOKBACK_DAYS,
    NOAA_LAG_DAYS,
    RAW_COLUMNS,
    check_schema,
    check_volume,
    expected_days,
    pull_window,
    request_params,
    to_raw_rows,
)

# two real days from the API (10/10 and 10/11/2026), trimmed
RECORDS = [
    {"DATE": "2026-10-10", "STATION": "USW00014739", "TMAX": "63", "TMAX_ATTRIBUTES": ",,1", "TMIN": "49",
     "TMIN_ATTRIBUTES": ",,1", "PRCP": "0.00", "PRCP_ATTRIBUTES": ",,1,2400", "SNOW": "0.0", "AWND": "8.05"},
    {"DATE": "2026-10-11", "STATION": "USW00014739", "TMAX": "60", "TMIN": "48", "PRCP": "1.44",
     "PRCP_ATTRIBUTES": ",,1,2400", "WT01": "    1", "WT01_ATTRIBUTES": ",,1"},
]


def test_weekly_window_is_the_last_fourteen_days():
    assert pull_window(date(2026, 10, 19)) == (date(2026, 10, 6), date(2026, 10, 19))
    start, end = pull_window(date(2026, 10, 19))
    assert (end - start).days + 1 == LOOKBACK_DAYS


def test_next_weekly_pull_reaches_back_past_the_last_published_day():
    # Tuesday 10/20 run (run date = Monday 10/19): NOAA has about through 10/16. The next Tuesday's
    # pull has to start by 10/17, or that day would never be loaded.
    run_date = date(2026, 10, 19)
    newest_published = run_date - timedelta(days=NOAA_LAG_DAYS)
    next_start, _ = pull_window(run_date + timedelta(days=7))
    assert next_start <= newest_published + timedelta(days=1)


def test_backfill_window_starts_where_asked():
    assert pull_window(date(2026, 10, 19), date(2025, 6, 1)) == (date(2025, 6, 1), date(2026, 10, 19))
    with pytest.raises(ValueError):
        pull_window(date(2026, 10, 19), date(2026, 10, 20))


def test_request_asks_for_standard_units_and_attributes():
    p = request_params(date(2026, 10, 10), date(2026, 10, 19))
    assert p["stations"] == "USW00014739"
    assert p["units"] == "standard"  # without it NOAA sends tenths of °C and mm
    assert p["includeAttributes"] == "true"
    assert (p["startDate"], p["endDate"]) == ("2026-10-10", "2026-10-19")
    assert "TMAX" in p["dataTypes"].split(",")


def test_schema_check_allows_optional_fields_to_come_and_go():
    # SNOW is missing on 10/11 and WT01 only on 10/11: both normal
    assert check_schema(RECORDS) == []
    assert check_schema([]) == []


def test_schema_check_fails_when_a_required_field_disappears():
    without_tmax = [{k: v for k, v in r.items() if not k.startswith("TMAX")} for r in RECORDS]
    with pytest.raises(ValueError, match="TMAX"):
        check_schema(without_tmax)


def test_schema_check_fails_on_another_station():
    with pytest.raises(ValueError, match="station"):
        check_schema([{**RECORDS[0], "STATION": "USW00094728"}])


def test_schema_check_reports_new_fields():
    assert check_schema([{**RECORDS[0], "TAVG": "56"}]) == ["TAVG"]


def test_volume_expects_the_window_minus_the_publishing_lag():
    # pulled the morning of 10/20 for 10/10..10/19: NOAA has through ~10/16, so 7 days
    assert expected_days(date(2026, 10, 10), date(2026, 10, 19)) == 7
    assert check_volume(7, date(2026, 10, 10), date(2026, 10, 19)) == 7
    assert check_volume(5, date(2026, 10, 10), date(2026, 10, 19)) == 7  # NOAA 2 days late: still fine


def test_volume_fails_on_an_empty_or_short_pull():
    with pytest.raises(ValueError, match="station ID"):
        check_volume(0, date(2026, 10, 10), date(2026, 10, 19))
    with pytest.raises(ValueError):
        check_volume(4, date(2026, 10, 10), date(2026, 10, 19))


def test_volume_passes_when_the_window_is_all_inside_the_lag():
    assert check_volume(0, date(2026, 10, 18), date(2026, 10, 19)) == 0


def test_raw_rows_keep_strings_and_fill_missing_fields_with_null():
    rows = to_raw_rows(RECORDS, datetime(2026, 10, 20, 13, 12, tzinfo=timezone.utc))
    assert list(rows[0]) == RAW_COLUMNS + ["_loaded_at", "_source"]
    assert rows[1]["prcp"] == "1.44" and rows[1]["wt01"] == "    1"  # untouched; staging trims and casts
    assert rows[1]["snow"] is None and rows[0]["wt01"] is None
    assert rows[0]["_loaded_at"] == "2026-10-20 13:12:00.000000+00:00"
    assert rows[0]["_source"] == "noaa_ncei_ads"
