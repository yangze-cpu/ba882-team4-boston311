#!/usr/bin/env bash
# One-time GCP setup for the Boston 311 pipeline.
# Run step by step (copy blocks into your terminal) the first time, so you can
# see each result. Requires: gcloud CLI, logged in as a project Owner/Editor.
set -euo pipefail

# ---- 0. Settings: edit these -------------------------------------------------
export PROJECT_ID="ba882-fall26-team4"
export REGION="us-east1"                 # Cloud Function region
export BQ_LOCATION="US"                  # BigQuery + bucket location
export BUCKET="${PROJECT_ID}-boston311"  # must be globally unique
export FUNCTION="ingest-311"

gcloud config set project "$PROJECT_ID"
PROJECT_NUMBER=$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')

# ---- 1. Enable APIs ----------------------------------------------------------
gcloud services enable \
  cloudfunctions.googleapis.com run.googleapis.com cloudbuild.googleapis.com \
  artifactregistry.googleapis.com storage.googleapis.com bigquery.googleapis.com \
  logging.googleapis.com iam.googleapis.com

# ---- 2. Storage and datasets -------------------------------------------------
gcloud storage buckets create "gs://${BUCKET}" --location="$BQ_LOCATION" \
  --uniform-bucket-level-access
bq --location="$BQ_LOCATION" mk --dataset "${PROJECT_ID}:boston311_raw"
bq --location="$BQ_LOCATION" mk --dataset "${PROJECT_ID}:boston311"

# ---- 3. Service accounts -----------------------------------------------------
# sa-ingest-311 : identity the Cloud Function runs as (writes GCS, loads BigQuery)
# sa-airflow    : identity Airflow uses (invokes the function; runs dbt later)
gcloud iam service-accounts create sa-ingest-311 --display-name="311 ingest function"
gcloud iam service-accounts create sa-airflow   --display-name="Airflow / Astronomer"
ING_SA="sa-ingest-311@${PROJECT_ID}.iam.gserviceaccount.com"
AF_SA="sa-airflow@${PROJECT_ID}.iam.gserviceaccount.com"

# Function: read/write objects in the bucket (objectAdmin so re-runs can overwrite)
gcloud storage buckets add-iam-policy-binding "gs://${BUCKET}" \
  --member="serviceAccount:${ING_SA}" --role="roles/storage.objectAdmin"
# Function + Airflow: run BigQuery jobs and write tables.
# (Project-level for simplicity; tighten to dataset level later if you like.)
for SA in "$ING_SA" "$AF_SA"; do
  gcloud projects add-iam-policy-binding "$PROJECT_ID" \
    --member="serviceAccount:${SA}" --role="roles/bigquery.jobUser"
  gcloud projects add-iam-policy-binding "$PROJECT_ID" \
    --member="serviceAccount:${SA}" --role="roles/bigquery.dataEditor"
done

# ---- 4. Deploy the Cloud Function (run from the repo root) ------------------
gcloud functions deploy "$FUNCTION" \
  --gen2 --runtime=python312 --region="$REGION" \
  --source=cloud_functions/ingest_311 --entry-point=ingest_311 \
  --trigger-http --no-allow-unauthenticated \
  --service-account="$ING_SA" \
  --memory=1GiB --timeout=540s --max-instances=1 \
  --set-env-vars="BUCKET=${BUCKET},RAW_TABLE=${PROJECT_ID}.boston311_raw.raw_311,FCT_TABLE=${PROJECT_ID}.boston311.fct_cases"

# Allow Airflow's service account (and you, for testing) to call it.
gcloud functions add-invoker-policy-binding "$FUNCTION" --region="$REGION" \
  --member="serviceAccount:${AF_SA}"
gcloud functions add-invoker-policy-binding "$FUNCTION" --region="$REGION" \
  --member="user:$(gcloud config get-value account)"

# The URL Airflow will call:
gcloud functions describe "$FUNCTION" --region="$REGION" --gen2 \
  --format='value(serviceConfig.uri)'

# ---- 5. Key for Airflow --------------------------------------------------------
# Creates a JSON key for sa-airflow. Keep it OUT of git. If your organization
# blocks key creation (iam.disableServiceAccountKeyCreation), ask your
# instructor/admin, or use a personal project.
gcloud iam service-accounts keys create airflow-sa-key.json --iam-account="$AF_SA"
