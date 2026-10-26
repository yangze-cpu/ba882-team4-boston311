# Boston 311 pipeline: starter files

Airflow (Astronomer) schedules a Cloud Function that ingests 311 data into GCS and
BigQuery; dbt (on BigQuery) transforms it.

```
cloud_functions/ingest_311/main.py      Cloud Function: schema check -> API pull -> volume check
                                        -> GCS NDJSON -> BigQuery raw load
cloud_functions/ingest_311/requirements.txt
infra/setup_gcp.sh                      one-time GCP setup + function deploy commands
dags/boston311_daily.py                 Airflow DAG: calls the function daily (dbt task optional)
dbt/dbt_project.yml                     project config + model scope variables
dbt/models/staging/_sources.yml         raw_311 source + freshness check
dbt/models/staging/stg_311__cases.sql   typed, one row per case
dbt/models/marts/fct_cases.sql          upsert (merge on case_id), frozen *_at_open columns
dbt/models/marts/fct_case_features.sql  label, split, features known at open
dbt/models/marts/dim_date.sql           calendar with business-day flags
dbt/models/marts/mart_benchmark_weekly.sql  weekly on-time rates vs the CityScore goal
dbt/models/marts/_marts.yml             tests
dbt/seeds/holidays.csv                  City holidays (check against the city calendar)
dbt/seeds/city_goals.csv                CityScore goals (static; city stopped reporting in Oct 2025)
```

## Scope

- **Ingestion:** every NEW SYSTEM service, every day, in the Cloud Function. A schema
  check runs first (fails on removed columns, logs new ones), and a volume check refuses
  to load a pull smaller than 70% of `fct_cases`.
- **Storage:** GCS keeps every day's file (`raw/311/dt=YYYY-MM-DD/cases.json`);
  `boston311_raw.raw_311` holds only the latest pull.
- **Model:** only the services in `vars.model_services` (dbt_project.yml).

## Build order

1. **GCP:** run `infra/setup_gcp.sh` block by block (APIs, bucket, datasets, service
   accounts, deploy, invoker rights, key).
2. **Test the function:** `gcloud functions call ingest-311 --region=us-east1 --gen2 --data='{}'`,
   then check the GCS file and `select count(*) from boston311_raw.raw_311`.
3. **Airflow (local):** `astro dev init`, copy `dags/` in, add the Variable
   `INGEST_311_URL` and the `google_cloud_default` connection (paste the sa-airflow key
   JSON as the Keyfile JSON), `astro dev start`, trigger `boston311_daily`.
4. **Airflow (Astronomer):** `astro deploy`; add the same Variable and Connection in the
   Astro deployment.
5. **dbt:** set up `profiles.yml` (profile `boston311`), run `dbt build` by hand, then
   set `RUN_DBT = True` in the DAG.

Never commit `airflow-sa-key.json` (it is in `.gitignore`).
