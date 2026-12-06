"""
## NOAA weather: Boston Logan daily summaries

Daily weather for Logan Airport (GHCN station USW00014739) from NOAA's NCEI Access Data Service.
It feeds the weather features on each 311 case: rain, snow, freeze-thaw cycles, wind and thunder.

Pattern: API -> GCS (raw artifact) -> BigQuery (append) -> dbt (weather models only)

**Pattern A (compute in Airflow), on purpose.** One HTTP call returns ~10 rows (a few KB), which fits
easily on the 1 vCPU / 2 GB dev worker. A Cloud Function would add a deploy step and split the logs
for no gain. The 311 pull is the one big enough to weigh Pattern B.

**Every run re-pulls the 14 days ending yesterday.** NOAA publishes about 3 days behind and revises
recent days. Runs are a week apart, so the window reaches back past the previous run's newest day:
nothing falls between runs, recent dates arrive in two loads, and stg_weather__daily keeps the latest.

**catchup=False.** Each run already covers 14 days, so an Airflow backfill (one run per Tuesday) would
pull every date twice and burn deployment hours. For history, trigger the DAG once with
`{"start_date": "2025-06-01"}`. That's one API call, about 500 rows.

**Checks before anything is loaded:**
- A required field (DATE, STATION, TMAX, TMIN, PRCP) missing from the whole pull fails the task.
- Unknown fields are logged.
- A pull with fewer than 70% of the days NOAA should have published fails. An empty pull is never
  normal here: the window always includes days NOAA has published, and a wrong station ID also comes
  back empty.
- A 400/403 response skips the run, like the class DAGs.

**Runs Tuesdays at 19:15 UTC, before boston311_pipeline.** The team Deployment is awake Tuesdays
19:00-23:00 UTC, and boston311_pipeline's full `dbt build` at 20:00 UTC makes the case features, so
weather loads first. The features need weather through open date - 4; on Tuesday afternoon NOAA has
about through Friday, which covers every case opened through Monday with a day to spare.

Environment: GCP_PROJECT, GCS_BUCKET (same as boston311_pipeline); optional BQ_RAW_DATASET (default
boston311_raw), DBT_DIR, DBT_BIN, DBT_TARGET (see docs/weather/README.md).
"""

import json
import os
import shlex
import sys
from datetime import date, datetime, timedelta, timezone

import pendulum
from airflow.exceptions import AirflowSkipException
from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import Param, dag, task

# The project root (with include/) next to this file locally; on Astronomer, where DAG deploys ship
# dags/ as a separate bundle, the image's /usr/local/airflow. Put the one that exists on the path so
# `include.weather` imports either way.
_LOCAL_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJECT_ROOT = next(
    (root for root in (_LOCAL_ROOT, os.environ.get("AIRFLOW_HOME", "/usr/local/airflow"))
     if os.path.isdir(os.path.join(root, "include"))),
    "/usr/local/airflow",
)
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from include.weather import RAW_COLUMNS, check_schema, check_volume, fetch, pull_window, to_raw_rows  # noqa: E402

GCP_PROJECT = os.environ.get("GCP_PROJECT", "")
GCS_BUCKET = os.environ.get("GCS_BUCKET", "")
RAW_DATASET = os.environ.get("BQ_RAW_DATASET", "boston311_raw")
TABLE = "raw_weather"
TABLE_ID = f"{GCP_PROJECT}.{RAW_DATASET}.{TABLE}"
TZ = "America/New_York"

# dbt-bigquery comes from requirements.txt, so `dbt` is on PATH, the same binary boston311_pipeline calls.
DBT_BIN = os.environ.get("DBT_BIN", "dbt")
DBT_TARGET = os.environ.get("DBT_TARGET", "prod")  # the team profile's only target
# The shared dbt project in include/dbt: /usr/local/airflow/include/dbt on Astronomer.
DBT_DIR = os.environ.get("DBT_DIR", os.path.join(PROJECT_ROOT, "include", "dbt"))
DBT_ARGS = f"--project-dir {shlex.quote(DBT_DIR)} --profiles-dir {shlex.quote(DBT_DIR)} --target {DBT_TARGET}"


def raw_schema():
    """Every NOAA field as STRING (staging casts), plus load metadata."""
    from google.cloud import bigquery

    return [bigquery.SchemaField(c, "STRING") for c in RAW_COLUMNS] + [
        bigquery.SchemaField("_loaded_at", "TIMESTAMP"),
        bigquery.SchemaField("_source", "STRING"),
    ]


@dag(
    # Inside the Deployment's Tuesday 19:00-23:00 UTC wake window, 15 minutes after it wakes and ahead of
    # boston311_pipeline at 20:00. A UTC start_date keeps the cron in UTC, like the wake window, so the
    # 11/1 DST change moves neither.
    schedule="15 19 * * 2",   # Tuesdays 19:15 UTC
    start_date=pendulum.datetime(2026, 10, 20, tz="UTC"),
    catchup=False,
    max_active_runs=1,
    default_args={
        "retries": 3,
        "retry_delay": timedelta(seconds=30),
    },
    params={
        "start_date": Param(
            None,
            type=["null", "string"],
            description="Backfill only: pull from this date (YYYY-MM-DD) to yesterday. Leave empty for the weekly 14-day pull.",
        ),
    },
    tags=["boston311", "raw", "weather"],
)
def pipeline_weather():

    @task
    def create() -> None:
        from google.cloud import bigquery

        bq = bigquery.Client(project=GCP_PROJECT)
        dataset = bigquery.Dataset(f"{GCP_PROJECT}.{RAW_DATASET}")
        dataset.location = "US"
        bq.create_dataset(dataset, exists_ok=True)
        bq.create_table(bigquery.Table(TABLE_ID, schema=raw_schema()), exists_ok=True)

    @task
    def extract(params=None, data_interval_end=None) -> dict:
        """Pull the window from NOAA, check it, write NDJSON to GCS. Returns metadata, not data."""
        from google.cloud import storage

        ran_at = pendulum.instance(data_interval_end) if data_interval_end else pendulum.now(TZ)
        run_date = ran_at.in_timezone(TZ).date() - timedelta(days=1)
        start_param = (params or {}).get("start_date")
        start, end = pull_window(run_date, date.fromisoformat(start_param) if start_param else None)

        resp = fetch(start, end)
        if resp.status_code in (400, 403):
            raise AirflowSkipException(f"NOAA returned {resp.status_code} for {start}..{end}: {resp.text[:500]}")
        resp.raise_for_status()
        records = resp.json()

        new_fields = check_schema(records)
        if new_fields:
            print(f"NOAA sent fields the raw table doesn't have (not loaded): {new_fields}")
        expected = check_volume(len(records), start, end)
        if not records:
            raise AirflowSkipException(f"{start}..{end} is all inside NOAA's publishing lag; nothing to load yet")

        rows = to_raw_rows(records, datetime.now(timezone.utc))
        dates = sorted(r["date"] for r in rows)
        print(f"weather | {start}..{end} | {len(rows)} days ({dates[0]} to {dates[-1]}), ~{expected} expected")

        name = f"backfill_from_{start}.json" if start_param else "data.json"
        blob_path = f"raw/weather/dt={run_date}/{name}"  # next to the 311 pull's raw/311/dt=.../
        storage.Client(project=GCP_PROJECT).bucket(GCS_BUCKET).blob(blob_path).upload_from_string(
            "\n".join(json.dumps(r) for r in rows), content_type="application/json"
        )
        print(f"gs://{GCS_BUCKET}/{blob_path}")
        return {
            "blob_path": blob_path,
            "row_count": len(rows),
            "first_date": dates[0],
            "last_date": dates[-1],
            "status": "ok",
        }

    @task
    def load(meta: dict) -> None:
        """Append the GCS file to the raw table. BigQuery reads the file; Python doesn't."""
        from google.cloud import bigquery

        job = bigquery.Client(project=GCP_PROJECT).load_table_from_uri(
            f"gs://{GCS_BUCKET}/{meta['blob_path']}",
            TABLE_ID,
            job_config=bigquery.LoadJobConfig(
                source_format=bigquery.SourceFormat.NEWLINE_DELIMITED_JSON,
                schema=raw_schema(),
                autodetect=False,
                write_disposition=bigquery.WriteDisposition.WRITE_APPEND,
            ),
        )
        job.result()
        if job.output_rows != meta["row_count"]:
            raise ValueError(f"loaded {job.output_rows} rows but the file has {meta['row_count']}")
        print(f"loaded {job.output_rows} rows -> {TABLE_ID}")

    # Only the weather models (tag:weather) and their tests, so this DAG doesn't depend on the 311 load.
    # boston311_pipeline's full `dbt build` rebuilds them too, which is harmless.
    # Both dbt tasks run on the default queue, like boston311_pipeline's dbt_build.
    dbt_build = BashOperator(
        task_id="dbt_build_weather",
        bash_command=f"{DBT_BIN} build --select tag:weather {DBT_ARGS}",
    )
    # Fails if the newest weather date is 9+ days old (warns at 6), whether NOAA or this DAG stalled.
    freshness = BashOperator(
        task_id="source_freshness",
        bash_command=f"{DBT_BIN} source freshness --select source:weather {DBT_ARGS}",
    )

    meta = extract()
    create() >> meta
    load(meta) >> [dbt_build, freshness]


pipeline_weather()
