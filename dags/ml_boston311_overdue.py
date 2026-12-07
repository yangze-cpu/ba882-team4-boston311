"""
## Boston 311: ML pipeline (MLOps)

ml_boston311_overdue: ensure_tables -> register_model -> create_dataset -> train_model -> register_run
ml_boston311_score  : score open, still-unlabeled cases into mlops.predictions

Scheduling:
  ml_boston311_overdue: weekly, Tuesdays 21:00 UTC, an hour after that day's 20:00 UTC data load.
  ml_boston311_score  : data-aware, no clock time. It runs whenever boston311_pipeline's dbt_build
                        updates fct_case_features (daily: fresh scores on fresh features) OR a
                        training run is logged (training_run asset: Tuesdays, so the new model scores
                        right away). A failed load never triggers scoring on stale features.

Reads boston311.fct_case_features (label is_overdue, split train/validation/test).
Logs every run to mlops.model / mlops.dataset / mlops.training_run.
A run counts as "success" only if validation AUC beats the service-only baseline;
the scoring DAG uses the latest successful run. The test split is never touched here.
"""

import json
import os
from datetime import timedelta

import pendulum
from airflow.sdk import Asset, dag, task

# Same URI as in boston311_pipeline.py: updated by its dbt_build.
CASE_FEATURES = Asset("bigquery://ba882-team4-boston311/boston311/fct_case_features")
# Updated by register_run below; ml_boston311_score is scheduled on it.
TRAINING_RUN = Asset("bigquery://ba882-team4-boston311/mlops/training_run")

GCP_PROJECT = os.environ.get("GCP_PROJECT", "")
MODEL_ID = "boston311_overdue"

FEATURE_NAMES = ["service_name", "team_at_open", "neighborhood", "public_works_district",
                 "report_source", "target_window_hours", "open_dow", "open_hour",
                 "team_open_backlog"]
FEATURES_SQL = """service_name, team_at_open, neighborhood, public_works_district,
       report_source, target_window_hours,
       CAST(open_dow AS STRING) AS open_dow, CAST(open_hour AS STRING) AS open_hour,
       team_open_backlog"""


def run_stamp(ds_nodash, dag_run) -> str:
    """YYYYMMDD naming this run's dataset, model and run rows. Asset-triggered runs have no logical
    date (ds_nodash is None in Airflow 3), so they use the day the run was queued (run_after)."""
    if ds_nodash:
        return ds_nodash
    return pendulum.instance(dag_run.run_after).in_timezone("UTC").format("YYYYMMDD")


def tbl(dataset: str, name: str) -> str:
    return f"`{GCP_PROJECT}.{dataset}.{name}`"


def run(sql: str, params: dict | None = None) -> list:
    """Run one BigQuery statement (or script) with named parameters; return the rows."""
    from google.cloud import bigquery

    query_params = []
    for k, v in (params or {}).items():
        kind = "INT64" if isinstance(v, int) else "FLOAT64" if isinstance(v, float) else "STRING"
        query_params.append(bigquery.ScalarQueryParameter(k, kind, v))
    client = bigquery.Client(project=GCP_PROJECT)
    job = client.query(sql, job_config=bigquery.QueryJobConfig(query_parameters=query_params))
    return list(job.result())


def baseline_auc() -> float:
    """AUC of the service-only baseline (train overdue rate per service) on validation."""
    src = tbl("boston311", "fct_case_features")
    sql = f"""
    WITH base AS (
      SELECT service_name, AVG(is_overdue) AS p FROM {src} WHERE split = "train" GROUP BY 1),
    v AS (
      SELECT f.is_overdue AS y, b.p FROM {src} f
      JOIN base b USING (service_name) WHERE f.split = "validation")
    SELECT SUM(CASE WHEN pos.p > neg.p THEN 1 WHEN pos.p = neg.p THEN 0.5 ELSE 0 END)
           / COUNT(*) AS auc
    FROM v pos JOIN v neg ON pos.y = 1 AND neg.y = 0"""
    return float(run(sql)[0]["auc"])


@dag(
    schedule="0 21 * * 2",   # weekly, Tuesdays 21:00 UTC, after that day's 20:00 UTC load
    start_date=pendulum.datetime(2026, 11, 1, tz="UTC"),
    catchup=False,
    max_active_runs=1,
    default_args={"retries": 1, "retry_delay": timedelta(minutes=10)},
    tags=["boston311", "mlops"],
)
def ml_boston311_overdue():

    @task
    def ensure_tables() -> None:
        """Create the mlops dataset and tracking tables if they are missing (never alters them)."""
        run(f"""
        CREATE SCHEMA IF NOT EXISTS `{GCP_PROJECT}.mlops` OPTIONS (location = "US");

        CREATE TABLE IF NOT EXISTS {tbl("mlops", "model")} (
          model_id STRING NOT NULL, name STRING, business_problem STRING,
          ticket_number STRING, owner STRING, created_at TIMESTAMP);

        CREATE TABLE IF NOT EXISTS {tbl("mlops", "dataset")} (
          dataset_id STRING NOT NULL, model_id STRING, data_version STRING, gcs_path STRING,
          row_count INT64, feature_count INT64, created_at TIMESTAMP);

        CREATE TABLE IF NOT EXISTS {tbl("mlops", "training_run")} (
          run_id STRING NOT NULL, model_id STRING, dataset_id STRING, airflow_run_id STRING,
          params JSON, metrics JSON, artifact STRING, status STRING, created_at TIMESTAMP);

        CREATE TABLE IF NOT EXISTS {tbl("mlops", "predictions")} (
          case_id STRING NOT NULL, model_id STRING, training_run_id STRING, scored_date DATE,
          open_date TIMESTAMP, service_name STRING, overdue_prob FLOAT64);""")

    @task
    def register_model() -> None:
        """Log the problem definition once (re-runs do not duplicate it)."""
        run(f"""
        INSERT INTO {tbl("mlops", "model")}
          (model_id, name, business_problem, ticket_number, owner, created_at)
        SELECT @model_id, @name, @problem, NULL, @owner, CURRENT_TIMESTAMP()
        FROM (SELECT 1)
        WHERE NOT EXISTS (
          SELECT 1 FROM {tbl("mlops", "model")} WHERE model_id = @model_id)""",
            {"model_id": MODEL_ID,
             "name": "Boston 311 overdue early warning",
             "problem": "Predict at case open whether a Pothole or Street Light Outage "
                        "case misses its target close date",
             "owner": "Brian"})

    @task
    def create_dataset(ds_nodash=None, dag_run=None) -> str:
        """Snapshot metadata of the training data used by this run."""
        ds_nodash = run_stamp(ds_nodash, dag_run)
        dataset_id = f"{MODEL_ID}_{ds_nodash}"
        run(f"DELETE FROM {tbl('mlops', 'dataset')} WHERE dataset_id = @id", {"id": dataset_id})
        run(f"""
        INSERT INTO {tbl("mlops", "dataset")}
          (dataset_id, model_id, data_version, gcs_path, row_count, feature_count, created_at)
        SELECT @id, @model_id, @version, NULL, COUNT(*), @nfeat, CURRENT_TIMESTAMP()
        FROM {tbl("boston311", "fct_case_features")} WHERE split = "train" """,
            {"id": dataset_id, "model_id": MODEL_ID,
             "version": f"fct_case_features, split=train, {ds_nodash}",
             "nfeat": len(FEATURE_NAMES)})
        return dataset_id

    @task
    def train_model(ds_nodash=None, dag_run=None) -> dict:
        """Train on the train split, evaluate on validation, compare with the baseline."""
        model_name = f"overdue_logreg_{run_stamp(ds_nodash, dag_run)}"
        model = tbl("mlops", model_name)
        src = tbl("boston311", "fct_case_features")

        run(f"""
        CREATE OR REPLACE MODEL {model}
        OPTIONS (model_type = "LOGISTIC_REG", input_label_cols = ["is_overdue"],
                 data_split_method = "NO_SPLIT", l2_reg = 1.0, auto_class_weights = TRUE) AS
        SELECT is_overdue, {FEATURES_SQL} FROM {src} WHERE split = "train" """)

        ev = run(f"""
        SELECT * FROM ML.EVALUATE(MODEL {model}, (
          SELECT is_overdue, {FEATURES_SQL} FROM {src} WHERE split = "validation"))""")[0]
        n_val = run(f"""SELECT COUNT(*) AS n FROM {src} WHERE split = "validation" """)[0]["n"]

        metrics = {
            "val_rows": int(n_val),
            "auc": float(ev["roc_auc"]), "precision": float(ev["precision"]),
            "recall": float(ev["recall"]), "accuracy": float(ev["accuracy"]),
            "f1": float(ev["f1_score"]), "log_loss": float(ev["log_loss"]),
            "baseline_auc": baseline_auc(),
        }
        metrics["beats_baseline"] = metrics["auc"] > metrics["baseline_auc"]
        print(metrics)
        return {"model_name": model_name, "metrics": metrics}

    @task(outlets=[TRAINING_RUN])
    def register_run(result: dict, dataset_id: str, ds_nodash=None, run_id=None, dag_run=None) -> None:
        """Log params, metrics, and the model artifact path."""
        rid = f"run_{run_stamp(ds_nodash, dag_run)}"
        status = "success" if result["metrics"]["beats_baseline"] else "no_improvement"
        params = {"model_type": "LOGISTIC_REG", "l2_reg": 1.0, "auto_class_weights": True,
                  "features": FEATURE_NAMES}
        run(f"DELETE FROM {tbl('mlops', 'training_run')} WHERE run_id = @rid", {"rid": rid})
        run(f"""
        INSERT INTO {tbl("mlops", "training_run")}
          (run_id, model_id, dataset_id, airflow_run_id, params, metrics, artifact,
           status, created_at)
        SELECT @rid, @model_id, @dataset_id, @airflow_run_id,
               PARSE_JSON(@params), PARSE_JSON(@metrics), @artifact, @status,
               CURRENT_TIMESTAMP()""",
            {"rid": rid, "model_id": MODEL_ID, "dataset_id": dataset_id,
             "airflow_run_id": str(run_id), "params": json.dumps(params),
             "metrics": json.dumps(result["metrics"]),
             "artifact": f"bq://{GCP_PROJECT}.mlops.{result['model_name']}",
             "status": status})
        print(f"{rid}: {status}")

    registered = register_model()
    dataset_id = create_dataset()
    trained = train_model()
    run_logged = register_run(trained, dataset_id)
    ensure_tables() >> registered >> dataset_id >> trained >> run_logged


@dag(
    schedule=(CASE_FEATURES | TRAINING_RUN),   # each daily load, and each weekly retrain
    start_date=pendulum.datetime(2026, 11, 1, tz="UTC"),
    catchup=False,
    max_active_runs=1,
    default_args={"retries": 1, "retry_delay": timedelta(minutes=10)},
    tags=["boston311", "mlops"],
)
def ml_boston311_score():

    @task
    def score_open_cases() -> None:
        """Score cases with no label yet (split IS NULL) using the latest successful model."""
        runs = run(f"""
        SELECT run_id, artifact FROM {tbl("mlops", "training_run")}
        WHERE model_id = @model_id AND status = "success"
        ORDER BY created_at DESC LIMIT 1""", {"model_id": MODEL_ID})
        if not runs:
            raise ValueError("No successful training run to score with.")
        rid, artifact = runs[0]["run_id"], runs[0]["artifact"]
        model = "`" + artifact.replace("bq://", "") + "`"
        preds = tbl("mlops", "predictions")

        run(f"""
        DELETE FROM {preds} WHERE scored_date = CURRENT_DATE() AND training_run_id = @rid;
        INSERT INTO {preds}
          (case_id, model_id, training_run_id, scored_date, open_date, service_name, overdue_prob)
        SELECT case_id, @model_id, @rid, CURRENT_DATE(), open_date, service_name,
               (SELECT p.prob FROM UNNEST(predicted_is_overdue_probs) p WHERE p.label = 1)
        FROM ML.PREDICT(MODEL {model}, (
          SELECT case_id, open_date, {FEATURES_SQL}
          FROM {tbl("boston311", "fct_case_features")} WHERE split IS NULL))""",
            {"rid": rid, "model_id": MODEL_ID})
        n = run(f"""SELECT COUNT(*) AS n FROM {preds}
                    WHERE scored_date = CURRENT_DATE() AND training_run_id = @rid""",
                {"rid": rid})[0]["n"]
        print(f"scored {n} cases with {rid}")

    score_open_cases()


ml_boston311_overdue()
ml_boston311_score()
