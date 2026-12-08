"""The shared data layer: dtypes, labels, and the fallback query files."""

import pandas as pd

import data


def test_tidy_gives_plain_dtypes():
    weekly = data.weekly()
    assert str(weekly["week_start"].dtype).startswith("datetime64")
    assert weekly["on_time_rate"].dtype == "float64"       # missing rates are NaN, not None
    assert weekly["is_model_service"].dtype == bool
    assert str(data.snapshot()["data_as_of"].dt.tz) == "UTC"


def test_as_of_caption_is_boston_time():
    assert data.as_of_caption().startswith("Data as of Nov 3, 2026, 3:00 PM ET")


def test_last_28_days_window_is_dated_in_boston_time():
    # loaded Nov 3, 3:00 PM ET; the snapshot mart counts back exactly 28 days from the load
    assert data.last_days_start(28) == "Oct 6"
    assert data.due_note(290) == "of 290 cases due · opened since Oct 6"
    assert data.due_note(float("nan")) is None


def test_pct_points_turns_rates_into_percentages():
    assert data.pct_points([0.2597, 1, 0]) == [26.0, 100.0, 0.0]


def test_at_risk_drops_scored_cases_that_have_closed(monkeypatch):
    fake = data.load
    closed = data._typed(pd.DataFrame({"case_id": ["SL-102", "not-in-the-queue"]}), "closed_scored_cases")
    monkeypatch.setattr(data, "load", lambda name: closed if name == "closed_scored_cases" else fake(name))
    everything, kept = fake("v_at_risk_cases"), data.at_risk()
    assert len(kept) == len(everything) - 1
    assert "SL-102" not in set(kept["case_id"]) and "SL-101" in set(kept["case_id"])
    assert list(kept.index) == list(range(len(kept)))


def test_closed_scored_cases_query_joins_cases_to_scores():
    sql = data.VIEW_SQL["closed_scored_cases"].format(project="p", dataset="d", mlops="m")
    assert "`p.d.v_dashboard_cases`" in sql and "`p.m.v_at_risk_cases`" in sql
    assert "case_status = 'Closed'" in sql


def test_formatters_handle_missing_values():
    assert data.pct(0.3406) == "34.1%"
    assert data.pct(float("nan")) == "n/a"
    assert data.num(9504.0) == "9,504"
    assert data.num(pd.NA) == "n/a"


def test_model_views_cope_with_bigquery_dtypes():
    """What BigQuery's to_dataframe() sends: dbdate dates, tz-aware timestamps, nullable Int64,
    string dtype, and text codes that look numeric. Each column lands in its declared type."""
    import datetime
    import db_dtypes  # noqa: F401  registers the dbdate dtype

    raw = pd.DataFrame({
        "case_id": pd.array(["BCS-1", "BCS-2"], dtype="string"),
        "service_name": ["Street Light Outage", "Pothole"],
        "neighborhood": ["North End", None],
        "team_at_open": ["PWD Street Lighting", None],
        "public_works_district": ["10", "7"],          # all-digit codes must stay text
        "open_date": pd.to_datetime(["2026-11-12 20:32:50.298210", "2026-11-20 11:52:00.000000"], utc=True),
        "target_window_hours": pd.array([336, pd.NA], dtype="Int64"),
        "overdue_prob": [0.88, 0.13],
        "scored_date": pd.Series([datetime.date(2026, 11, 23), None], dtype="dbdate"),
        "training_run_id": ["run_20261116", "run_20261116"],
        "risk_pct_rank": [0.0, 1.0],
    })
    typed = data._typed(raw, "v_at_risk_cases")
    assert str(typed["open_date"].dtype) == "datetime64[ns, UTC]"
    assert typed["open_date"].iloc[0] == pd.Timestamp("2026-11-12 20:32:50.298210", tz="UTC")
    assert str(typed["scored_date"].dtype) == "datetime64[ns]"
    assert typed["scored_date"].iloc[0] == pd.Timestamp("2026-11-23") and pd.isna(typed["scored_date"].iloc[1])
    assert typed["target_window_hours"].dtype == "float64" and pd.isna(typed["target_window_hours"].iloc[1])
    assert typed["public_works_district"].tolist() == ["10", "7"]
    assert typed["neighborhood"].iloc[1] is None
    assert typed["case_id"].tolist() == ["BCS-1", "BCS-2"]

    live = data._typed(pd.DataFrame({"actual": pd.array([1, 0, pd.NA], dtype="Int64")}), "live_eval_cases")
    assert list(live.columns) == list(data.MODEL_VIEWS["live_eval_cases"])   # missing columns added
    assert live["actual"].dtype == "float64" and live["actual"].sum() == 1


def test_model_views_are_empty_in_local_mode(monkeypatch):
    monkeypatch.setattr(data, "SOURCE", "local")
    for view, columns in data.MODEL_VIEWS.items():
        frame = data._read(view)
        assert frame.empty and list(frame.columns) == list(columns)


def test_every_service_color_is_fixed():
    assert set(data.SERVICE_COLORS) == {"Pothole", "Street Light Outage"}
