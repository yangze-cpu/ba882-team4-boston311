FROM astrocrpublic.azurecr.io/runtime:3.3-9

# dbt gets its own virtualenv so its dependencies don't clash with Airflow's.
# The DAG calls it as /usr/local/airflow/dbt_venv/bin/dbt.
RUN python -m venv /usr/local/airflow/dbt_venv && \
    /usr/local/airflow/dbt_venv/bin/pip install --no-cache-dir "dbt-core==1.12.6" "dbt-bigquery==1.12.1"
