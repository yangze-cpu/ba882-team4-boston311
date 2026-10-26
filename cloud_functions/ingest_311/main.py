"""
Cloud Function (2nd gen, HTTP): ingest Boston 311 NEW SYSTEM cases.

One call does the whole ingestion for a run date:
  1. schema check   - API columns vs COLUMNS (fail on removed, log on added)
  2. extract        - page through the CKAN SQL API, all services
  3. volume check   - refuse to load if the pull is < MIN_SHARE of fct_cases
  4. GCS            - write gs://BUCKET/raw/311/dt=<run_date>/cases.json (NDJSON)
  5. BigQuery       - load that file into RAW_TABLE, replacing its contents

Request body (JSON, optional): {"run_date": "YYYY-MM-DD"}  (defaults to today, UTC)
Response: JSON summary. Any failure raises -> HTTP 500 -> Airflow marks the task failed.

Environment variables (set at deploy time):
  BUCKET      GCS bucket name, no gs:// prefix                      (required)
  RAW_TABLE   project.dataset.table for the raw load                (required)
  FCT_TABLE   project.dataset.table used for the volume check       (optional)
  MIN_SHARE   volume-check threshold, default 0.7                   (optional)
"""

import json
import logging
import os
import re
from datetime import datetime, timezone

import functions_framework
import requests
from google.cloud import bigquery, storage
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("ingest_311")

RESOURCE_ID = "254adca6-64ab-4c5c-9fc0-a6da622be185"   # 311 Service Requests - NEW SYSTEM
SQL_URL = "https://data.boston.gov/api/3/action/datastore_search_sql"
SEARCH_URL = "https://data.boston.gov/api/3/action/datastore_search"
PAGE_SIZE = 5000

# Explicit column list = the same schema every day (CKAN internal columns excluded).
COLUMNS = [
    "case_id", "open_date", "case_topic", "service_name", "assigned_department",
    "assigned_team", "case_status", "closure_reason", "closure_comments", "close_date",
    "target_close_date", "on_time", "report_source", "full_address", "street_number",
    "street_name", "zip_code", "neighborhood", "public_works_district",
    "city_council_district", "fire_district", "police_district", "ward", "precinct",
    "submitted_photo", "closed_photo", "longitude", "latitude",
]


def _session() -> requests.Session:
    """HTTP session that retries transient API errors (429/5xx) with backoff."""
    retry = Retry(total=5, backoff_factor=2, status_forcelist=[429, 500, 502, 503, 504],
                  allowed_methods=["GET"])
    s = requests.Session()
    s.mount("https://", HTTPAdapter(max_retries=retry))
    return s


def _ckan_get(session: requests.Session, url: str, params: dict) -> dict:
    resp = session.get(url, params=params, timeout=90)
    resp.raise_for_status()
    payload = resp.json()
    if not payload.get("success"):
        raise RuntimeError(f"CKAN request failed: {payload.get('error')}")
    return payload["result"]


def check_schema(session: requests.Session) -> list[str]:
    result = _ckan_get(session, SEARCH_URL, {"resource_id": RESOURCE_ID, "limit": 0})
    live = {f["id"] for f in result["fields"] if not f["id"].startswith("_")}
    missing = sorted(set(COLUMNS) - live)
    added = sorted(live - set(COLUMNS))
    if missing:
        raise ValueError(f"Schema change: columns no longer in the API: {missing}")
    if added:
        log.warning("Schema change: new columns in the API (not ingested yet): %s", added)
    return added


def fetch_all(session: requests.Session) -> list[dict]:
    cols = ", ".join(f'"{c}"' for c in COLUMNS)
    rows, offset = [], 0
    while True:
        sql = (f'SELECT {cols} FROM "{RESOURCE_ID}" '
               f"ORDER BY _id LIMIT {PAGE_SIZE} OFFSET {offset}")
        batch = _ckan_get(session, SQL_URL, {"sql": sql})["records"]
        rows.extend(batch)
        log.info("Fetched %d rows (total %d)", len(batch), len(rows))
        if len(batch) < PAGE_SIZE:
            return rows
        offset += PAGE_SIZE


def volume_check(bq: bigquery.Client, n_rows: int) -> int:
    fct_table = os.environ.get("FCT_TABLE")
    min_share = float(os.environ.get("MIN_SHARE", "0.7"))
    if n_rows == 0:
        raise ValueError("API returned no rows.")
    if not fct_table:
        return 0
    try:
        existing = list(bq.query(f"select count(*) as n from `{fct_table}`").result())[0].n
    except Exception as exc:   # first runs: fct_cases not built yet
        log.info("Volume check skipped (%s)", exc.__class__.__name__)
        return 0
    if existing and n_rows < min_share * existing:
        raise ValueError(f"Pulled {n_rows} rows but {fct_table} holds {existing}; refusing to load.")
    return existing


def write_gcs(rows: list[dict], run_date: str, loaded_at: str) -> str:
    # Every value as a string (or null); dbt staging does the typing.
    lines = (
        json.dumps({**{c: (None if r.get(c) is None else str(r.get(c))) for c in COLUMNS},
                    "_loaded_at": loaded_at})
        for r in rows
    )
    bucket_name = os.environ["BUCKET"]
    blob_name = f"raw/311/dt={run_date}/cases.json"
    blob = storage.Client().bucket(bucket_name).blob(blob_name)
    blob.upload_from_string("\n".join(lines), content_type="application/x-ndjson")
    return f"gs://{bucket_name}/{blob_name}"


def load_bigquery(bq: bigquery.Client, uri: str) -> int:
    job_config = bigquery.LoadJobConfig(
        source_format=bigquery.SourceFormat.NEWLINE_DELIMITED_JSON,
        write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE,   # raw = today's pull
        schema=[bigquery.SchemaField(c, "STRING") for c in COLUMNS + ["_loaded_at"]],
    )
    job = bq.load_table_from_uri(uri, os.environ["RAW_TABLE"], job_config=job_config)
    job.result()   # raises on load errors
    return job.output_rows


@functions_framework.http
def ingest_311(request):
    body = request.get_json(silent=True) or {}
    run_date = body.get("run_date") or datetime.now(timezone.utc).date().isoformat()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", run_date):
        return (json.dumps({"error": f"bad run_date: {run_date}"}), 400,
                {"Content-Type": "application/json"})

    loaded_at = datetime.now(timezone.utc).isoformat()
    session = _session()
    bq = bigquery.Client()

    new_columns = check_schema(session)
    rows = fetch_all(session)
    existing = volume_check(bq, len(rows))
    uri = write_gcs(rows, run_date, loaded_at)
    loaded = load_bigquery(bq, uri)

    summary = {
        "run_date": run_date,
        "rows_pulled": len(rows),
        "rows_loaded": loaded,
        "rows_in_fct_cases": existing,
        "gcs_uri": uri,
        "raw_table": os.environ["RAW_TABLE"],
        "new_api_columns": new_columns,
        "loaded_at": loaded_at,
    }
    log.info("Ingestion complete: %s", summary)
    return (json.dumps(summary), 200, {"Content-Type": "application/json"})
