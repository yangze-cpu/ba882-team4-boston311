"""Data access for the dashboard: every page reads the dbt marts through this module.

DATA_SOURCE=bigquery (default)
    Reads the marts in BigQuery. If a mart isn't built there yet, runs queries/<mart>.sql, which is
    the same dbt model rendered against fct_cases (dev/build_local_data.py writes those files).
DATA_SOURCE=local
    Reads local_data/<mart>.parquet, built by dev/build_local_data.py from the public 311 API, so
    the app runs with no GCP credentials.

The Early Warning page also reads three views the model team owns in BigQuery (MLOPS_DATASET,
default `mlops`): the open cases' latest scores, one row per training run, and scored cases whose
outcome is now known. Each column gets an explicit type (MODEL_VIEWS). Local mode has no model
scores, so these come back empty, with the right columns, and the page says so.

Pages call the functions with `import data` / `data.snapshot()`, not `from data import ...`, so
tests can swap `data.load`.
"""

import json
import os
from pathlib import Path

import pandas as pd
import streamlit as st

HERE = Path(__file__).parent

PROJECT_ID = os.environ.get("GCP_PROJECT", "ba882-team4-boston311")
DATASET = os.environ.get("BQ_DATASET", "boston311")
SOURCE = os.environ.get("DATA_SOURCE", "bigquery").lower()
TZ = "America/New_York"

MARTS = ("mart_service_snapshot", "mart_service_performance_weekly", "mart_benchmark_weekly",
         "mart_neighborhood_performance")

# The model team's views (read-only here). Every column has an explicit type: _tidy's guesswork
# (to_numeric on anything unknown) would be wrong for timestamps, dbdate dates and text codes like
# public_works_district "10A". "int" columns become float64 with NaN, like the marts' counts.
MLOPS_DATASET = os.environ.get("MLOPS_DATASET", "mlops")
MODEL_VIEWS = {
    "v_at_risk_cases": {
        "case_id": "text", "service_name": "text", "neighborhood": "text", "team_at_open": "text",
        "public_works_district": "text", "open_date": "timestamp", "target_window_hours": "int",
        "overdue_prob": "float", "scored_date": "date", "training_run_id": "text",
        "risk_pct_rank": "float",
    },
    "v_model_health": {
        "run_id": "text", "created_at": "timestamp", "status": "text", "auc": "float",
        "baseline_auc": "float", "prec": "float", "rec": "float", "val_rows": "int",
    },
    "live_eval_cases": {
        "case_id": "text", "service_name": "text", "open_date": "timestamp", "scored_date": "date",
        "training_run_id": "text", "overdue_prob": "float", "actual": "int",
    },
}

# The GenAI closure-quality tables (genai_closure_quality DAG -> dbt, in DATASET), typed the same
# explicit way. They exist only in BigQuery: local mode returns them empty and the page says so.
GENAI_VIEWS = {
    "mart_closure_quality_weekly": {
        "service_name": "text", "close_week_start": "date", "closed_cases": "int",
        "closed_on_time": "int", "labeled_cases": "int", "repaired": "int",
        "referred_to_other_party": "int", "no_issue_found": "int", "duplicate": "int",
        "completed_no_detail": "int", "other": "int", "no_comment": "int", "not_labeled_yet": "int",
        "repaired_on_time": "int",
    },
    "fct_closure_quality": {
        "case_id": "text", "service_name": "text", "neighborhood": "text", "close_date": "timestamp",
        "city_closure_reason": "text", "closure_comments": "text", "closure_category": "text",
        "genai_reason": "text", "genai_model": "text", "closed_on_time": "bool",
    },
}
# The census tract (ACS) view behind the Equity page (dbt mart_dashboard_tract_equity, in DATASET):
# one row per tract, service and week, with the tract's ACS estimates. Its geo sources exist only
# in BigQuery: local mode returns it empty and the page says so.
ACS_VIEWS = {
    "mart_dashboard_tract_equity": {
        "tract_geoid": "text", "service_name": "text", "week_start": "date", "cases_opened": "int",
        "eligible_cases": "int", "overdue_cases": "int", "overdue_rate": "float",
        "tract_median_household_income": "float", "tract_income_censored": "bool",
        "tract_poverty_rate": "float", "tract_poverty_rate_moe90_approx": "float",
        "small_sample_flag": "bool",
    },
}
# Scored cases that have already closed. The model team's v_at_risk_cases keeps every case whose
# target date hasn't passed, open or not: a case that closed early has no label yet, so it stays
# in. It can no longer go overdue, so the app leaves it out of the queue (see at_risk). This one
# has its own SQL because it joins the cases (DATASET) to the scores (MLOPS_DATASET).
CASE_VIEWS = {"closed_scored_cases": {"case_id": "text"}}
VIEW_SQL = {
    "closed_scored_cases":
        "select cast(c.case_id as string) as case_id "
        "from `{project}.{dataset}.v_dashboard_cases` c "
        "join `{project}.{mlops}.v_at_risk_cases` a using (case_id) "
        "where c.case_status = 'Closed'",
}
TYPED_VIEWS = {**MODEL_VIEWS, **GENAI_VIEWS, **ACS_VIEWS, **CASE_VIEWS}

# One fixed color per service, so a service keeps its color on every page and under every filter.
# Validated light-mode pair (colorblind-safe); charts with a single series use PRIMARY.
SERVICE_COLORS = {"Pothole": "#2a78d6", "Street Light Outage": "#eb6834"}
PRIMARY = "#2a78d6"
GOAL_COLOR = "#52514e"   # the 80% goal line: neutral ink, dashed, labeled
CITY_GOAL = 0.80         # fallback when a chart has no city_goal column to read

# Presentation constants shared by every page (ui.py builds on them).
MODEL_SERVICES = ("Pothole", "Street Light Outage")   # the two services the model scores; the subject
OTHER_COLOR = "#b3b1ab"  # every other service: neutral grey context, never a headline color
MODEL_START = "May 1, 2026"   # dbt var model_start_date: the weekly marts count cases opened since then


@st.cache_resource
def _client():
    from google.cloud import bigquery

    return bigquery.Client(project=PROJECT_ID)


def _from_bigquery(mart: str) -> pd.DataFrame:
    from google.api_core.exceptions import NotFound

    client = _client()
    try:
        return client.query(f"select * from `{PROJECT_ID}.{DATASET}.{mart}`").to_dataframe()
    except NotFound:
        fallback = HERE / "queries" / f"{mart}.sql"
        if not fallback.exists():
            raise
        sql = fallback.read_text().replace("__DATASET__", f"{PROJECT_ID}.{DATASET}")
        return client.query(sql).to_dataframe()


def _from_local(mart: str) -> pd.DataFrame:
    path = HERE / "local_data" / f"{mart}.parquet"
    if not path.exists():
        raise FileNotFoundError(
            f"{path.name} not found. Build the local data first: python dev/build_local_data.py"
        )
    return pd.read_parquet(path)


def _tidy(df: pd.DataFrame) -> pd.DataFrame:
    """Plain pandas dtypes, whatever the source: BigQuery's nullable types trip up the charts."""
    df = df.copy()
    for col in df.columns:
        if col == "week_start":
            df[col] = pd.to_datetime(df[col])
        elif col == "data_as_of":
            df[col] = pd.to_datetime(df[col], utc=True)
        elif pd.api.types.is_bool_dtype(df[col]):
            df[col] = df[col].fillna(False).astype(bool)
        else:
            try:    # counts and rates become float64 with NaN; Decimal (NUMERIC) columns too
                df[col] = pd.to_numeric(df[col]).astype("float64")
            except (ValueError, TypeError):
                pass   # text columns (service_name, a future neighborhood, ...) stay as they are
    return df


def _typed(df: pd.DataFrame, view: str) -> pd.DataFrame:
    """A model view in its declared types, whatever the source sent: BigQuery's dbdate and
    nullable Int64, tz-aware timestamps, or plain Python objects. Missing columns are added empty,
    extra ones dropped, so the page always sees the same frame."""
    out = pd.DataFrame(index=df.index)
    for col, kind in TYPED_VIEWS[view].items():
        values = df[col] if col in df.columns else pd.Series([None] * len(df), index=df.index,
                                                             dtype="object")
        if kind == "timestamp":
            out[col] = pd.to_datetime(values.astype("object"), utc=True).astype("datetime64[ns, UTC]")
        elif kind == "date":   # dbdate -> datetime64 at midnight (no time zone: a calendar date)
            out[col] = pd.to_datetime(values.astype("object")).astype("datetime64[ns]")
        elif kind in ("int", "float"):
            out[col] = pd.to_numeric(values.astype("object")).astype("float64")
        elif kind == "bool":   # nullable BOOL -> plain bool, missing as False
            out[col] = values.astype("object").where(values.notna(), False).astype(bool)
        else:
            out[col] = values.astype("object").where(values.notna(), None)
    return out.reset_index(drop=True)


def empty_view(view: str) -> pd.DataFrame:
    """A model or GenAI view with no rows and the right columns and types."""
    return _typed(pd.DataFrame(columns=list(TYPED_VIEWS[view])), view)


def _read(name: str) -> pd.DataFrame:
    """One mart or model view from the configured source, in plain types (uncached)."""
    if name in TYPED_VIEWS:
        if SOURCE == "local":   # model scores, Gemini labels and tract data live only in BigQuery
            return empty_view(name)
        if name in VIEW_SQL:
            sql = VIEW_SQL[name].format(project=PROJECT_ID, dataset=DATASET, mlops=MLOPS_DATASET)
        else:
            dataset = MLOPS_DATASET if name in MODEL_VIEWS else DATASET
            cols = ", ".join(TYPED_VIEWS[name])
            sql = f"select {cols} from `{PROJECT_ID}.{dataset}.{name}`"
        return _typed(_client().query(sql).to_dataframe(), name)
    if name not in MARTS:
        raise ValueError(f"unknown mart: {name}")
    return _tidy(_from_local(name) if SOURCE == "local" else _from_bigquery(name))


@st.cache_data(ttl=3600, show_spinner="Loading 311 data…")
def load(mart: str) -> pd.DataFrame:
    return _read(mart)


def snapshot() -> pd.DataFrame:
    """One row per service as of the last load: backlog, last 7/28 days, 28-day on-time rate."""
    return load("mart_service_snapshot")


def weekly() -> pd.DataFrame:
    """One row per service per week opened (every service, since 5/1/2026)."""
    return load("mart_service_performance_weekly")


def benchmark() -> pd.DataFrame:
    """Weekly on-time rates vs the CityScore goal, Pothole and Street Light Outage only."""
    return load("mart_benchmark_weekly")


def neighborhoods() -> pd.DataFrame:
    """One row per service per neighborhood: cases opened since 5/1/2026 and how many ran late."""
    return load("mart_neighborhood_performance")


def at_risk() -> pd.DataFrame:
    """One row per open case whose outcome isn't known yet, with its latest model score. Scored
    cases that have since closed are dropped: they closed before their target date, so they can
    no longer go overdue. (risk_pct_rank is the view's own, ranked before that drop; no page
    uses it.)"""
    scores = load("v_at_risk_cases")
    closed = set(load("closed_scored_cases")["case_id"].astype(str))
    return scores[~scores["case_id"].astype(str).isin(closed)].reset_index(drop=True)


def model_health() -> pd.DataFrame:
    """One row per training run: validation AUC vs the baseline's, precision, recall."""
    return load("v_model_health")


def live_eval() -> pd.DataFrame:
    """Scored cases whose outcome is now known (actual 1 = went overdue)."""
    return load("live_eval_cases")


def closure_weekly() -> pd.DataFrame:
    """Per service and close week: how closed cases were closed, by Gemini's reading of the comment."""
    return load("mart_closure_quality_weekly")


def closure_cases() -> pd.DataFrame:
    """One row per closed model-service case with its comment, Gemini's category and reason."""
    return load("fct_closure_quality")


def tract_equity() -> pd.DataFrame:
    """One row per census tract, service and week opened: counts plus the tract's ACS estimates."""
    return load("mart_dashboard_tract_equity")


def now() -> pd.Timestamp:
    """The current time (UTC). One function so tests can fix the clock."""
    return pd.Timestamp.now(tz="UTC")


@st.cache_data
def boundaries() -> list[dict]:
    """Boston's neighborhood outlines as GeoJSON features (assets/, from dev/build_boundaries.py).
    Their `name` matches the 311 data's neighborhood field."""
    return json.loads((HERE / "assets" / "boston_neighborhoods.geojson").read_text())["features"]


def as_of_label() -> str | None:
    """'Nov 3, 2026, 3:00 PM ET', from the snapshot's last load time; None when unknown."""
    as_of = snapshot()["data_as_of"].max()
    if pd.isna(as_of):
        return None
    local = as_of.tz_convert(TZ)
    return f"{local:%b} {local.day}, {local:%Y}, {local:%I:%M %p} ET".replace(", 0", ", ")


def last_days_start(days: int = 28) -> str | None:
    """'Nov 9': the first day of the snapshot's "last N days" window, which the mart counts back
    from the load time; None when the load time is unknown."""
    as_of = snapshot()["data_as_of"].max()
    if pd.isna(as_of):
        return None
    start = (as_of - pd.Timedelta(days=days)).tz_convert(TZ)
    return f"{start:%b} {start.day}"


def due_note(due) -> str | None:
    """'of 290 cases due · opened since Nov 9', the note under an "On time, last 28 days" tile.
    The dates are there because the weekly charts next to it cover a different window."""
    if pd.isna(due):
        return None
    start = last_days_start(28)
    return f"of {num(due)} cases due" + (f" · opened since {start}" if start else "")


def pct_points(rates) -> list[float]:
    """0-1 rates as percentages (0.2597 -> 26.0), for sparklines: their hover shows the raw
    number, and '26' reads as a percent where '0.2597' does not."""
    return [round(float(r) * 100, 1) for r in rates]


def source_label() -> str:
    """Where the numbers come from, for the page header chips."""
    return "Local sample from the public 311 API" if SOURCE == "local" else "BigQuery dbt marts"


def as_of_caption() -> str:
    """'Data as of Nov 3, 2026, 3:00 PM ET', from the snapshot's last load time."""
    label = as_of_label()
    if label is None:
        return "Data as of: unknown"
    return f"Data as of {label}" + (" · local sample from the public 311 API" if SOURCE == "local" else "")


def pct(value, digits: int = 1) -> str:
    """0.3406 -> '34.1%'; missing -> 'n/a'."""
    return "n/a" if pd.isna(value) else f"{value:.{digits}%}"


def num(value) -> str:
    """9504.0 -> '9,504'; missing -> 'n/a'."""
    return "n/a" if pd.isna(value) else f"{int(round(value)):,}"
