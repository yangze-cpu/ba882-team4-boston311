# Boston 311 Overdue Early Warning

BU BA882 (Fall 2026), Team 4.

Boston's 311 system gives every service request a target close date, and many requests miss it.
In the May–November 2026 window, only about **30% of Pothole** and **45% of Street Light Outage**
cases closed on time (311 target rule, dashboard validation of 2026-11-17).
This project predicts, **when a case opens, whether it will go overdue**, so crews can prioritize
those cases before they slip. It also reports on-time performance by service, neighborhood and census
tract, compared with the city's CityScore goals.

The work follows the course's three themes:

1. **Data pipelines:** daily ingestion of Boston 311 and NOAA weather into BigQuery, modeled with dbt and orchestrated with Airflow on Astronomer.
2. **Machine learning:** a BigQuery ML model retrained weekly that scores every open case daily, with every run logged.
3. **Generative AI:** Gemini reads each crew's closure comment and classifies how the case was really closed (repaired, handed off, no issue found, ...), so "closed on time" can be checked against "actually fixed".

## Architecture

```mermaid
flowchart LR
    API311["Boston 311 API<br/>data.boston.gov (CKAN)"] --> X311
    NOAA["NOAA NCEI<br/>Boston Logan daily weather"] --> XW

    subgraph AF["Airflow on Astronomer"]
        XW["pipeline_weather<br/>daily 19:15 UTC"]
        X311["boston311_pipeline<br/>daily 20:00 UTC<br/>extract → load → dbt build"]
        TR["ml_boston311_overdue<br/>(train, Tuesdays 21:00 UTC)"]
        SC["ml_boston311_score<br/>(score)"]
        GA["genai_closure_quality<br/>(Gemini labels)"]
        X311 -- "asset: fct_case_features" --> SC
        X311 -- "asset: fct_case_features" --> GA
        TR -- "asset: training_run" --> SC
    end

    XW --> GCS[(GCS raw files)]
    X311 --> GCS
    GCS --> RAW[(BigQuery boston311_raw)]
    RAW --> DBT["dbt: staging → intermediate → marts"]
    DBT --> FEAT[(fct_case_features)]
    DBT --> DASH[(dashboard marts)]
    FEAT --> TR
    TR --> ML[(mlops.* tracking tables<br/>+ BQML model)]
    SC --> PRED[(mlops.predictions)]
    DASH --> LS["Looker Studio report"]
    DASH --> ST["Streamlit app<br/>(Cloud Run)"]
    PRED --> ST
    GA --> CQ[(closure quality marts)]
    CQ --> ST
```

## Pipelines

Data lands **daily** (the sources update daily; the course minimum is weekly), the model **retrains
weekly**, and everything downstream of a load is **triggered by data, not by the clock**: when the 311
`dbt_build` succeeds it updates the `fct_case_features` asset, which starts scoring and the GenAI
labeling, so neither ever runs on stale features. Each 311 run is a full pull, so a missed day loses
nothing.

| DAG | Purpose | Schedule | Depends on |
|---|---|---|---|
| `pipeline_weather` | Pull the last 14 days of NOAA weather (with schema and volume checks) → GCS → `boston311_raw.raw_weather` → dbt weather models and source freshness | **Daily 19:15 UTC** (cron) | — |
| `boston311_pipeline` | Full pull of all NEW SYSTEM 311 cases (schema and volume checks) → GCS → `boston311_raw.raw_311` → `dbt build` of the project (all but the GenAI models), including the dashboard marts | **Daily 20:00 UTC** (cron) | Weather loaded at 19:15 |
| `ml_boston311_overdue` | Create the `mlops` tables if missing, train a logistic regression in BigQuery ML on the train split, evaluate on validation, compare with a service-only baseline, log the run | **Tuesdays 21:00 UTC** (cron, weekly) | That day's 20:00 load |
| `ml_boston311_score` | Score every open case not yet labeled with the latest *successful* model → `mlops.predictions` | **Data-triggered**: each `fct_case_features` update (daily) or `training_run` update (weekly) | `boston311_pipeline`, `ml_boston311_overdue` |
| `genai_closure_quality` | Send closure comments not yet labeled to Gemini (structured output) → `genai.closure_comment_labels` → `dbt build --select tag:genai` (`fct_closure_quality`, `mart_closure_quality_weekly`) | **Data-triggered**: each `fct_case_features` update (daily) | `boston311_pipeline` |

Each DAG's docstring has the details; the weather design is in [`docs/weather/README.md`](docs/weather/README.md).

## Data model (dbt, `include/dbt`)

| Layer | Models | Materialization |
|---|---|---|
| **staging** | `stg_311__cases`, `stg_weather__daily` | views |
| **intermediate** | `int_weather__daily`, `int_weather__as_of` (weather lagged 4 days, the same in training and scoring) | views |
| **marts** | `fct_cases` (one current row per case, incremental merge; opening-state columns frozen), `fct_case_features` (label, time-based split, features known at open), `mart_benchmark_weekly` (311 and CityScore-style on-time rates vs goal), `dim_date`, `dim_weather_daily` | tables |
| **marts (dashboard)** | `mart_service_snapshot`, `mart_service_performance_weekly`, `mart_neighborhood_performance` | tables (feed Streamlit and Looker Studio) |
| **marts/dashboard** | `v_dashboard_cases`, `v_dashboard_geo_cases`, `mart_dashboard_neighborhood_map`, `mart_dashboard_tract_equity` | views (feed the Looker map and ACS pages) |
| **seeds** | `holidays`, `city_goals` | tables |

Key settings live in `dbt_project.yml` `vars`: the model services (`Pothole`, `Street Light Outage`),
the model start date (2026-05-01), the validation/test split dates and the weather lag.
Tests cover keys, accepted values, weather completeness and plausibility, and dashboard consistency.

The geo/ACS inputs the map and equity pages join to (`boston311_geo.v_cases_geo_acs`,
`boston311_geo.v_neighborhood`) are declared as dbt sources.

## Machine learning

- **Target:** `is_overdue`, defined from dates: a case closed after its target, or still open past it. Cases whose target has not passed yet have no label; those are the ones scored.
- **Split:** by open date: train before 2026-09-01, validation to 2026-09-21, test after. The test split is never used in training or model selection.
- **Features:** service, team at open, neighborhood, public works district, report source, target window, day of week, hour, and the team's open backlog at the moment the case opened.
- **Model:** BigQuery ML logistic regression, class-weighted.
- **Promotion rule:** a run is `success` only if validation AUC beats a service-only baseline; scoring always uses the latest successful run.
- **Tracking:** `mlops.model`, `mlops.dataset`, `mlops.training_run` (params, metrics, artifact), `mlops.predictions`.

Latest metrics:
```sql
SELECT run_id, status, JSON_VALUE(metrics, '$.auc') AS auc,
       JSON_VALUE(metrics, '$.baseline_auc') AS baseline_auc, created_at
FROM `ba882-team4-boston311.mlops.training_run`
ORDER BY created_at DESC LIMIT 5;
```

## GenAI: closure quality

`genai_closure_quality` sends each distinct closure comment to Gemini on Vertex AI
([`include/genai_closure.py`](include/genai_closure.py)): a system instruction, temperature 0 and a
Pydantic schema, so every answer is one of six categories (repaired, handed off to another party, no
issue found, duplicate, completed with no detail, other) plus a one-sentence reason. Labels are keyed by
a SHA-256 of the comment, so each wording is labeled once and a daily run sends only new text.
`fct_closure_quality` joins them back to every closed case; `mart_closure_quality_weekly` sets the
reported on-time rate next to the documented repair rate. Try it on 20 comments with your own login:
`python -m include.genai_closure --sample 20`.

One-time setup (a project Owner): enable the Vertex AI API and grant the Deployment's identity
`roles/aiplatform.user` and `roles/serviceusage.serviceUsageConsumer`.

## Dashboard

- **Streamlit app** ([`data-products/streamlit`](data-products/streamlit/README.md)), deployed on
  Cloud Run at https://boston311-dashboard-7yaj6c3qlq-uc.a.run.app: Overview, Service Performance,
  Neighborhood Map, Early Warning (the model's scores for open cases) and Closure Quality (Gemini's reading of how closed cases were closed).
- **[Looker Studio report](https://lookerstudio.google.com/reporting/8325f1aa-9555-4958-ba66-23081add30c7):**
  Neighborhood Map and ACS Demographic Analysis, plus the service marts.

Every dashboard model judges "overdue" as of the last load, so all pages agree. Metric definitions
are in [`docs/dashboard/README.md`](docs/dashboard/README.md) and
[`docs/dashboard/INTEGRATION.md`](docs/dashboard/INTEGRATION.md).

## Repository layout

```
dags/                  Airflow DAGs (the four pipelines above)
include/weather.py     NOAA extract and checks, used by pipeline_weather
include/dbt/           dbt project: models, seeds, tests, profiles.yml
tests/                 Offline checks for the weather logic (DuckDB, no GCP needed)
data-products/streamlit/   Streamlit dashboard app (Cloud Run)
analysis/              Exploratory analysis scripts
docs/                  Data notes, weather design, dashboard integration
Dockerfile, requirements.txt, packages.txt, .astro/   Astronomer runtime image
```

## Running it

**On Astronomer:** deploy the project (`astro deploy`). The Deployment needs these environment
variables: `GCP_PROJECT=ba882-team4-boston311`, `GCS_BUCKET=ba882-team4-boston311-raw`, and GCP credentials
with BigQuery and GCS access. The schedules then run on their own.

**Locally:** copy `.env.example` to `.env`, point `GOOGLE_APPLICATION_CREDENTIALS` at a service account
key kept outside the repo, then run `astro dev start` and open the Airflow UI at http://localhost:8080.

**dbt only (e.g. in Cloud Shell):**
```bash
cd include/dbt
export GCP_PROJECT=ba882-team4-boston311
dbt build --project-dir . --profiles-dir .
```

**Weather logic without GCP:** see [`docs/weather/README.md`](docs/weather/README.md#local-checks-no-gcp-needed).

## Team

| Member | Main areas |
|---|---|
| Adam | Streamlit dashboard app and service marts |
| Brian | ML model and MLOps tracking |
| Nan | 311 ingestion starter DAG; GenAI enrichment |
| Tianqi | Astro project layout and team pipeline |
| Yangze | Geo/ACS data, Neighborhood Map and ACS pages, dashboard integration |
