#!/usr/bin/env bash
# Service accounts and their permissions, declared in one place.
#
# To add access: add a line to the lists below and re-run.
#   bash infra/iam.sh
# Safe to re-run: existing accounts are skipped, and granting a role that is
# already granted changes nothing. This script only ADDS access; to remove a
# role, see the note at the bottom.
set -euo pipefail
cd "$(dirname "$0")/.."
source infra/env.sh

# ---- Service accounts: "name|display name" -----------------------------------
SERVICE_ACCOUNTS=(
  "sa-ingest-311|311 ingest function"      # Cloud Functions run as this
  "sa-airflow|Airflow / Astronomer"        # Airflow calls functions and runs dbt
)

# ---- Project-level roles: "account|role" -------------------------------------
PROJECT_ROLES=(
  "sa-ingest-311|roles/bigquery.jobUser"      # run load and query jobs
  "sa-ingest-311|roles/bigquery.dataEditor"   # write raw tables
  "sa-airflow|roles/bigquery.jobUser"         # dbt runs queries
  "sa-airflow|roles/bigquery.dataEditor"      # dbt creates and merges tables
)

# ---- Bucket-level roles on gs://$BUCKET: "account|role" -----------------------
BUCKET_ROLES=(
  "sa-ingest-311|roles/storage.objectAdmin"   # write (and overwrite) daily files
)

# ---- Cloud Function invokers: "function|account" ------------------------------
FUNCTION_INVOKERS=(
  "ingest-311|sa-airflow"
)

# -------------------------------------------------------------------------------
sa_email() { echo "$1@${PROJECT_ID}.iam.gserviceaccount.com"; }

echo "== Service accounts"
created=0
for entry in "${SERVICE_ACCOUNTS[@]}"; do
  IFS='|' read -r name display <<< "$entry"
  if gcloud iam service-accounts describe "$(sa_email "$name")" >/dev/null 2>&1; then
    echo "   exists   $name"
  else
    gcloud iam service-accounts create "$name" --display-name="$display" --quiet
    echo "   created  $name"
    created=1
  fi
done
# A brand-new account can take a few seconds before it can receive roles.
[[ $created -eq 1 ]] && sleep 15

echo "== Project roles"
for entry in "${PROJECT_ROLES[@]}"; do
  IFS='|' read -r name role <<< "$entry"
  gcloud projects add-iam-policy-binding "$PROJECT_ID" \
    --member="serviceAccount:$(sa_email "$name")" --role="$role" \
    --condition=None --quiet >/dev/null
  echo "   $name  $role"
done

echo "== Bucket roles (gs://${BUCKET})"
for entry in "${BUCKET_ROLES[@]}"; do
  IFS='|' read -r name role <<< "$entry"
  gcloud storage buckets add-iam-policy-binding "gs://${BUCKET}" \
    --member="serviceAccount:$(sa_email "$name")" --role="$role" --quiet >/dev/null
  echo "   $name  $role"
done

echo "== Function invokers"
for entry in "${FUNCTION_INVOKERS[@]}"; do
  IFS='|' read -r fn name <<< "$entry"
  if gcloud functions describe "$fn" --region="$REGION" --gen2 >/dev/null 2>&1; then
    gcloud functions add-invoker-policy-binding "$fn" --region="$REGION" \
      --member="serviceAccount:$(sa_email "$name")" --quiet >/dev/null
    echo "   $name  may call  $fn"
  else
    echo "   skipped  $fn (not deployed yet)"
  fi
done

echo "== Current project roles for these accounts"
gcloud projects get-iam-policy "$PROJECT_ID" \
  --flatten="bindings[].members" \
  --filter="bindings.members:sa-" \
  --format="table(bindings.members.sub(serviceAccount:,''),bindings.role)"

# To REMOVE a role: delete its line above, then run once, for example:
#   gcloud projects remove-iam-policy-binding "$PROJECT_ID" \
#     --member="serviceAccount:sa-airflow@${PROJECT_ID}.iam.gserviceaccount.com" \
#     --role="roles/bigquery.dataEditor" --condition=None
