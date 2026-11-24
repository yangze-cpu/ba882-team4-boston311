# Build the dashboard in Cloud Build and run it on Cloud Run (same pattern as the class repo's
# data-products/streamlit/deploy.sh). Run from this folder: bash deploy.sh
#
# The service account needs to read the marts: BigQuery Data Viewer on the boston311 dataset and
# BigQuery Job User on the project. README.md has the one-time commands to create it.

PROJECT_ID=ba882-team4-boston311
SERVICE_NAME=boston311-dashboard
REGION=us-central1
REPO=cloud-run-source-deploy
IMAGE=${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO}/${SERVICE_NAME}
SA=sa-dashboard@${PROJECT_ID}.iam.gserviceaccount.com

gcloud config set project ${PROJECT_ID}

echo "======================================================"
echo "ensure Artifact Registry repo exists"
echo "======================================================"

gcloud artifacts repositories create ${REPO} \
    --repository-format=docker \
    --location=${REGION} \
    --project=${PROJECT_ID} 2>/dev/null || true

echo "======================================================"
echo "build in cloud (Cloud Build)"
echo "======================================================"

gcloud builds submit --tag ${IMAGE} .

echo "======================================================"
echo "deploy to Cloud Run"
echo "======================================================"

gcloud run deploy ${SERVICE_NAME} \
    --image ${IMAGE} \
    --platform managed \
    --region ${REGION} \
    --allow-unauthenticated \
    --service-account ${SA} \
    --set-env-vars GCP_PROJECT=${PROJECT_ID},BQ_DATASET=boston311 \
    --memory 1Gi
