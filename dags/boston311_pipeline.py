"""
## Boston 311: weekly pipeline

    extract_311   : full pull of ALL NEW SYSTEM cases from the CKAN SQL API -> GCS (NDJSON)
    load_raw_311  : GCS -> BigQuery boston311_raw.raw_311 (overwrite; GCS keeps every day's file)
    dbt_build     : seeds -> stg_311__cases -> fct_cases (merge) -> dim_date / fct_case_features
                    / mart_benchmark_weekly -> tests

Schedule: Tuesdays 20:00 UTC, inside the Deployment's 19:00-23:00 UTC wake window and after
pipeline_weather (19:15). A successful dbt_build updates the asset `boston311.fct_case_features`,
which triggers ml_boston311_overdue (train), which then triggers ml_boston311_score.

No service filter here: every service is ingested and kept. Which services the
model uses is set in dbt (var `model_services` in include/dbt/dbt_project.yml).

Based on Nan's starter DAG, rewritten in the course's Airflow 3 TaskFlow style.
"""

import json
import os
import subprocess
from datetime import datetime, timedelta, timezone

import pendulum
import requests
from airflow.sdk import Asset, dag, task

# Updated when dbt_build succeeds; ml_boston311_overdue is scheduled on it.
CASE_FEATURES = Asset("bigquery://ba882-team4-boston311/boston311/fct_case_features")

GCP_PROJECT = os.environ.get("GCP_PROJECT", "")
GCS_BUCKET = os.environ.get("GCS_BUCKET", "")
DATASET_RAW = "boston311_raw"
DATASET = "boston311"

DBT_DIR = "/usr/local/airflow/include/dbt"

RESOURCE_ID = "254adca6-64ab-4c5c-9fc0-a6da622be185"   # 311 NEW SYSTEM
API_URL = "https://data.boston.gov/api/3/action/datastore_search_sql"
SCHEMA_URL = "https://data.boston.gov/api/3/action/datastore_search"
PAGE_SIZE = 5000

# Explicit column list = stable schema every day (no CKAN internal columns).
COLUMNS = [
    "case_id", "open_date", "case_topic", "service_name", "assigned_department",
    "assigned_team", "case_status", "closure_reason", "closure_comments", "close_date",
    "target_close_date", "on_time", "report_source", "full_address", "street_number",
    "street_name", "zip_code", "neighborhood", "public_works_district",
    "city_council_district", "fire_district", "police_district", "ward", "precinct",
    "submitted_photo", "closed_photo", "longitude", "latitude",
]


def check_schema() -> None:
    """Compare the API's live column list with COLUMNS.

    A missing column fails the run with a clear message (before any data moves).
    A new column is logged so the team can decide whether to add it.
    """
    resp = requests.get(SCHEMA_URL, params={"resource_id": RESOURCE_ID, "limit": 0}, timeout=60)
    resp.raise_for_status()
    payload = resp.json()
    if not payload.get("success"):
        raise RuntimeError(f"CKAN schema lookup failed: {payload}")
    live = {f["id"] for f in payload["result"]["fields"] if not f["id"].startswith("_")}
    missing = sorted(set(COLUMNS) - live)
    added = sorted(live - set(COLUMNS))
    if missing:
        raise ValueError(f"Schema change: columns no longer in the API: {missing}")
    if added:
        print(f"WARNING schema change: new columns in the API (not ingested yet): {added}")


def fetch_all_cases() -> list[dict]:
    """Page through the CKAN SQL API and return every NEW SYSTEM case."""
    cols = ", ".join(f'"{c}"' for c in COLUMNS)
    rows, offset = [], 0
    while True:
        sql = (f'SELECT {cols} FROM "{RESOURCE_ID}" '
               f"ORDER BY _id LIMIT {PAGE_SIZE} OFFSET {offset}")
        resp = requests.get(API_URL, params={"sql": sql}, timeout=120)
        resp.raise_for_status()
        payload = resp.json()
        if not payload.get("success"):
            raise RuntimeError(f"CKAN query failed: {payload}")
        batch = payload["result"]["records"]
        rows.extend(batch)
        print(f"offset {offset}: {len(batch)} rows")
        if len(batch) < PAGE_SIZE:
            return rows
        offset += PAGE_SIZE


def warehouse_row_count() -> int:
    """Rows already in fct_cases (0 on the first run, when the table does not exist)."""
    from google.api_core.exceptions import NotFound
    from google.cloud import bigquery

    try:
        result = bigquery.Client(project=GCP_PROJECT).query(
            f"select count(*) as n from `{GCP_PROJECT}.{DATASET}.fct_cases`").result()
        return next(iter(result)).n
    except NotFound:
        return 0


@dag(
    # The team Deployment hibernates except Tuesdays 19:00-23:00 UTC (the instructor's
    # wake schedule), so the weekly run sits inside that window. Course minimum = weekly.
    schedule="0 20 * * 2",   # Tuesdays 20:00 UTC
    start_date=pendulum.datetime(2026, 10, 1, tz="UTC"),
    catchup=False,           # each run is a full pull, so past dates add nothing
    max_active_runs=1,
    default_args={"retries": 2, "retry_delay": timedelta(minutes=10)},
    tags=["boston311"],
)
def boston311_pipeline():

    @task
    def extract_311(ds=None) -> str:
        """Check the schema, pull everything, sanity-check the volume, write NDJSON to GCS."""
        from google.cloud import storage

        check_schema()
        loaded_at = datetime.now(timezone.utc).isoformat()
        rows = fetch_all_cases()

        # Volume check: a full pull should never be far smaller than what we already hold.
        existing = warehouse_row_count()
        print(f"pulled {len(rows)} rows; warehouse holds {existing}")
        if not rows:
            raise ValueError("API returned no rows.")
        if existing and len(rows) < 0.7 * existing:
            raise ValueError(f"Pulled {len(rows)} rows but warehouse holds {existing}; refusing to load.")

        # Store every value as a string; dbt staging does the typing.
        ndjson = "\n".join(
            json.dumps({**{c: (None if r.get(c) is None else str(r.get(c))) for c in COLUMNS},
                        "_loaded_at": loaded_at})
            for r in rows
        )
        blob_path = f"raw/311/dt={ds}/cases.json"
        storage.Client(project=GCP_PROJECT).bucket(GCS_BUCKET).blob(blob_path).upload_from_string(
            ndjson, content_type="application/json"
        )
        print(f"gs://{GCS_BUCKET}/{blob_path}")
        return blob_path

    @task
    def load_raw_311(blob_path: str) -> None:
        """Load the GCS file into BigQuery. BigQuery reads the file, Python doesn't."""
        from google.cloud import bigquery

        bq = bigquery.Client(project=GCP_PROJECT)
        job = bq.load_table_from_uri(
            f"gs://{GCS_BUCKET}/{blob_path}",
            f"{GCP_PROJECT}.{DATASET_RAW}.raw_311",
            job_config=bigquery.LoadJobConfig(
                source_format=bigquery.SourceFormat.NEWLINE_DELIMITED_JSON,
                write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE,   # raw = today's pull only
                autodetect=False,
                schema=[bigquery.SchemaField(c, "STRING") for c in COLUMNS + ["_loaded_at"]],
            ),
        )
        job.result()
        print(f"loaded {job.output_rows} rows -> {GCP_PROJECT}.{DATASET_RAW}.raw_311")

    @task(outlets=[CASE_FEATURES])
    def dbt_build() -> None:
        """Seeds, models and tests in dependency order; a failed test fails the task.

        The GenAI models (tag:genai) are left to genai_closure_quality, which first fills the Gemini
        labels they read.
        """
        subprocess.run(
            ["dbt", "build", "--exclude", "tag:genai",
             "--project-dir", DBT_DIR, "--profiles-dir", DBT_DIR],
            check=True,
        )

    load_raw_311(extract_311()) >> dbt_build()


boston311_pipeline()
