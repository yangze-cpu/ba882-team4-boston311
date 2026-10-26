"""
Daily Boston 311 pipeline (Astronomer; works on Airflow 2.x and 3.x).

  ingest_311 : calls the `ingest-311` Cloud Function, which pulls every NEW SYSTEM
               case from the CKAN API, writes NDJSON to GCS, and loads BigQuery raw
  dbt_build  : (turn on with RUN_DBT = True once the dbt project is set up)

Airflow only schedules and authenticates; the Cloud Function does the work.

Setup (see README):
  - Airflow Variable  INGEST_311_URL  = the function URL from `gcloud functions describe`
  - Airflow Connection google_cloud_default, with the sa-airflow key JSON
"""

import json
import logging
from datetime import datetime, timedelta, timezone

import requests

try:                                    # Airflow 3
    from airflow.sdk import BaseHook, Variable, dag, task
except ImportError:                     # Airflow 2
    from airflow.decorators import dag, task
    from airflow.hooks.base import BaseHook
    from airflow.models import Variable

log = logging.getLogger(__name__)

GCP_CONN = "google_cloud_default"
RUN_DBT = False                          # set True once dbt is configured
DBT_DIR = "/usr/local/airflow/dbt"       # where the dbt project lives in the Astro image


def _id_token(audience: str) -> str:
    """Google-signed ID token for calling a private Cloud Function.

    Uses the service-account key stored in the Airflow GCP connection; falls back
    to Application Default Credentials (GOOGLE_APPLICATION_CREDENTIALS).
    """
    import google.auth.transport.requests
    from google.oauth2 import id_token, service_account

    extra = BaseHook.get_connection(GCP_CONN).extra_dejson
    key = extra.get("keyfile_dict") or extra.get("extra__google_cloud_platform__keyfile_dict")
    request = google.auth.transport.requests.Request()
    if key:
        info = json.loads(key) if isinstance(key, str) else key
        creds = service_account.IDTokenCredentials.from_service_account_info(
            info, target_audience=audience)
        creds.refresh(request)
        return creds.token
    return id_token.fetch_id_token(request, audience)


@dag(
    dag_id="boston311_daily",
    start_date=datetime(2026, 10, 1),
    schedule="50 9 * * *",               # 09:50 UTC, about 5:50 am in Boston
    catchup=False,
    max_active_runs=1,
    default_args={"retries": 2, "retry_delay": timedelta(minutes=10)},
    tags=["boston311"],
)
def boston311_daily():

    @task(execution_timeout=timedelta(minutes=12))
    def ingest_311(data_interval_end=None) -> dict:
        url = Variable.get("INGEST_311_URL")
        run_date = (data_interval_end or datetime.now(timezone.utc)).date().isoformat()
        resp = requests.post(
            url,
            headers={"Authorization": f"Bearer {_id_token(url)}"},
            json={"run_date": run_date},
            timeout=600,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"ingest-311 failed ({resp.status_code}): {resp.text[:500]}")
        summary = resp.json()
        log.info("Ingestion summary: %s", summary)
        if summary.get("new_api_columns"):
            log.warning("New API columns to review: %s", summary["new_api_columns"])
        return summary                    # visible in the task's XCom

    ingested = ingest_311()

    if RUN_DBT:
        try:
            from airflow.providers.standard.operators.bash import BashOperator
        except ImportError:
            from airflow.operators.bash import BashOperator
        dbt_build = BashOperator(
            task_id="dbt_build",
            bash_command=f"cd {DBT_DIR} && dbt build --profiles-dir .",
        )
        ingested >> dbt_build


boston311_daily()
