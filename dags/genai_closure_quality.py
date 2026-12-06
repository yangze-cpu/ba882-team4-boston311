"""
## Boston 311: GenAI closure quality

    ensure_table        : create genai.closure_comment_labels if missing
    label_new_comments  : distinct closure comments (model services, since model_start_date) not yet
                          labeled -> Gemini (google-genai, structured output) -> append to the table
    dbt_build_genai     : fct_closure_quality -> mart_closure_quality_weekly, plus their tests

Data-aware schedule: runs when boston311_pipeline's dbt_build updates the fct_case_features asset, so
weekly on Tuesday, right after the new 311 data lands, alongside ml_boston311_overdue.

Each run sends only wording Gemini hasn't seen (keyed by SHA-256 of the comment): the first run labels
the backlog, later runs a handful. The prompt, categories and model live in include/genai_closure.py.

Needs: the Vertex AI API enabled in the project, and the Deployment's GCP identity with
roles/aiplatform.user (to call Gemini) on top of its BigQuery access. Optional env: GEMINI_MODEL,
GENAI_LOCATION, GENAI_MAX_COMMENTS.
"""

import os
import shlex
import sys
from datetime import timedelta

import pendulum
from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import Asset, dag, task

# Same project-root handling as pipeline_weather: dags/ ships as a separate bundle on Astronomer.
_LOCAL_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJECT_ROOT = next(
    (root for root in (_LOCAL_ROOT, os.environ.get("AIRFLOW_HOME", "/usr/local/airflow"))
     if os.path.isdir(os.path.join(root, "include"))),
    "/usr/local/airflow",
)
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

CASE_FEATURES = Asset("bigquery://ba882-team4-boston311/boston311/fct_case_features")
CLOSURE_QUALITY = Asset("bigquery://ba882-team4-boston311/boston311/mart_closure_quality_weekly")

GCP_PROJECT = os.environ.get("GCP_PROJECT", "")
DBT_DIR = os.environ.get("DBT_DIR", os.path.join(PROJECT_ROOT, "include", "dbt"))
DBT_ARGS = f"--project-dir {shlex.quote(DBT_DIR)} --profiles-dir {shlex.quote(DBT_DIR)}"


@dag(
    schedule=[CASE_FEATURES],   # after boston311_pipeline's dbt_build (weekly, Tuesday)
    start_date=pendulum.datetime(2026, 12, 1, tz="UTC"),
    catchup=False,
    max_active_runs=1,
    default_args={"retries": 2, "retry_delay": timedelta(minutes=2)},
    tags=["boston311", "genai"],
)
def genai_closure_quality():

    @task
    def ensure_table() -> None:
        from google.cloud import bigquery

        from include import genai_closure as g

        g.ensure_labels_table(bigquery.Client(project=GCP_PROJECT))

    @task
    def label_new_comments() -> int:
        """Label wording not seen before; a re-run after a failure picks up where it stopped."""
        from google.cloud import bigquery

        from include import genai_closure as g

        bq = bigquery.Client(project=GCP_PROJECT)
        comments = g.fetch_new_comments(bq)
        print(f"{len(comments)} new distinct comments to label with {g.GEMINI_MODEL}")
        if not comments:
            return 0
        written = 0
        client = g.make_client()
        # Append batch by batch so a mid-run failure keeps the labels already paid for.
        step = g.BATCH_SIZE * 5
        for start in range(0, len(comments), step):
            rows = g.label_comments(comments[start:start + step], client=client)
            written += g.append_labels(bq, rows)
        print(f"appended {written} labels to {g.labels_table_id()}")
        return written

    dbt_build_genai = BashOperator(
        task_id="dbt_build_genai",
        bash_command=f"dbt build --select tag:genai {DBT_ARGS}",
        outlets=[CLOSURE_QUALITY],
    )

    ensure_table() >> label_new_comments() >> dbt_build_genai


genai_closure_quality()
