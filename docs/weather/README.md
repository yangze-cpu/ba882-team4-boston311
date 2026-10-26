# Boston 311 Overdue Early Warning: weather feed

BA882 team project, Fall 2026. The project predicts, when a Pothole or Street Light Outage case
opens, whether the city will miss its target close date.

**This is the weather piece.** It pulls daily NOAA weather for Boston Logan, lands it in BigQuery, and
builds the weather dimension and the lagged weather features that `fct_case_features` joins to each
311 case. It uses Tianqi's Astro layout: the DAG in `dags/`, the extract code in `include/weather.py`,
and the models in the shared dbt project at `include/dbt/` (profile `boston311`, dataset `boston311`).

## Why weather

- **Potholes:** freeze-thaw cycles crack pavement, and rain fills and widens the holes.
- **Street lights:** wind, ice and thunderstorms knock lights and poles out.
- **Both:** storms bring bursts of cases at once, which can back crews up.

What the data says so far (details in [data-notes.md](../data-notes.md)):
- **No winter in the model window.** The model trains on cases opened from 5/1/2026 (`model_start_date`). Since then every case's lagged window has zero freeze-thaw, snow and icing, so this semester only rain, wind and thunder can be learned.
- **Weak effects.** Within a month, rain and wind move the overdue rate by about ±2.5 points, and thunder by +4 to +5 points on small samples. Weather goes into Phase 2 as a feature group to test with an ablation, not as an assumed win.

## Architecture

```mermaid
flowchart LR
    NOAA["NOAA NCEI Access Data Service<br/>daily-summaries, USW00014739<br/>(no token, ~3-4 days behind)"]
    subgraph W["Airflow: pipeline_weather (Tue 19:15 UTC)"]
        C[create] --> E[extract<br/>last 14 days<br/>schema + volume checks]
        E --> L[load]
        L --> B[dbt_build_weather]
        L --> F[source_freshness]
    end
    NOAA --> E
    E -- "NDJSON<br/>gs://GCS_BUCKET/raw/weather/dt=RUN_DATE/data.json" --> GCS[(GCS)]
    GCS --> L
    L -- "append, all STRING" --> RAW[(boston311_raw.raw_weather)]
    RAW --> STG[stg_weather__daily<br/>view] --> INT[int_weather__daily<br/>view]
    INT --> DIM[dim_weather_daily<br/>table]
    INT --> ASOF[int_weather__as_of<br/>view]
    ASOF -. "as_of_date = date(open_date, NY)" .-> FCF["fct_case_features<br/>(dbt_build in boston311_pipeline,<br/>Tue 20:00 UTC)"]
    DIM -.-> APP[Streamlit app / analysis]
```

**Pattern A (compute in Airflow).** One HTTP call returns ~10 rows. A Cloud Function (Pattern B)
would add a deploy step and split the logs for nothing.

**Runs before the 311 DAG, inside the Tuesday wake window.** The team deployment is awake Tuesdays
19:00–23:00 UTC. `boston311_pipeline` runs at 20:00 UTC, and its full `dbt build` makes the case
features, so weather runs at 19:15 UTC and is loaded first. Both crons are in UTC (UTC `start_date`s),
like the wake window, so the 11/1 DST change doesn't move either one out of it.

**Weekly, so each run pulls 14 days.** NOAA publishes about 3 days behind and revises recent days.
Runs are a week apart, so the 14-day window reaches back past the newest day the previous run got:
nothing falls between runs, and recent days get a second, revised pull.

## Tables and grain

The raw table sits next to `raw_311` in `boston311_raw`. All models land in the dbt profile's dataset,
`boston311`, with the 311 models (the team profile has a single `prod` target).

| Table | Layer | Grain | Notes |
|---|---|---|---|
| `boston311_raw.raw_weather` | raw | one row per date **per load** | Every NOAA field as STRING, plus `_loaded_at` and `_source`. Each weekly run appends ~10 rows, so dates repeat. |
| `boston311.stg_weather__daily` | staging (view) | one row per date | Latest load of each date wins. Cast to °F / inches / mph, plus trace flags, QC flags, source flag and weather-type booleans. |
| `boston311.int_weather__daily` | intermediate (view) | one row per calendar date, no gaps | A date spine marks any day NOAA skipped (`is_observed = false`). Daily flags (freeze-thaw, wet, heavy rain, snow, icing, wind-advisory gust) and trailing 3/7/14/30-day windows ending that day. |
| `boston311.dim_weather_daily` | mart (table) | one row per calendar date | What the app and analysis read. Joins to cases or `dim_date` on `weather_date = date_day`. |
| `boston311.int_weather__as_of` | intermediate (view) | one row per **as-of date** (the local date a case opened) | `wx_*` features from the windows ending `weather_lag_days` (4) earlier. `wx_is_window_complete` flags windows with a missing day. |

### The lag, and why training and scoring use the same one

NOAA publishes about 3 days behind. If training used the weather on the day a case opened (which we
know *now*), the model would lean on information it doesn't have when it scores new cases. So
`fct_case_features` joins on `as_of_date = date(c.open_date, 'America/New_York')` for every row,
training and scoring alike, and every `wx_*` column describes weather through `as_of_date − 4`. The
Tuesday afternoon run sees NOAA through about Friday, which covers every case opened through Monday
with a day of slack. The lag is the dbt var `weather_lag_days` in `include/dbt/dbt_project.yml`.

## Checks

| Where | Check | On failure |
|---|---|---|
| extract | A required field (DATE, STATION, TMAX, TMIN, PRCP) is missing from the whole pull, or a row comes back for another station | task fails, nothing loaded |
| extract | Fields we don't know about | logged, not loaded |
| extract | Fewer than 70% of the days NOAA should have published (window minus its 3-day lag) | task fails. An empty pull is never normal here; a wrong station ID also returns `[]` |
| extract | NOAA returns 400/403 | run skipped (class convention) |
| load | BigQuery loaded a different row count than the file has | task fails |
| dbt | `unique` / `not_null` on every grain key; station is Logan | build fails |
| dbt | TMAX/TMIN/PRCP missing on a day; implausible values; days NOAA skipped | warning |
| dbt source freshness | newest weather date older than 6 days (warn) / 9 days (error: the next weekly pull would leave a gap) | warn / fail |

## Run it

### Local checks (no GCP needed)

```bash
pip install requests duckdb sqlglot pyyaml pytest
```

```bash
python -m pytest tests/ -q
```

```bash
python -m include.weather --start 2025-06-01 --out sample_data
```

```bash
python tests/run_dbt_locally.py --data sample_data --save sample_data/warehouse.duckdb
```

```bash
python analysis/weather_first_look.py
```

The DuckDB check builds the four weather models (BigQuery SQL translated by sqlglot) on the real pull
and runs every weather dbt test. The 311 models need BigQuery, so it skips them. It also checks that:
- a revised re-pull and a retried load still leave one row per date, with the latest values
- row counts, freeze-thaw days, rain totals and the lagged features match a plain-Python recount of the file
- a deleted day shows up in the spine and flags the 30 windows around it

The last command pulls the Pothole and Street Light Outage cases from CKAN and compares overdue rates by
weather, using the label rule, model window and split in `fct_case_features`.

### Cloud Shell (Astro standalone)

1. `cp .env.example .env` and fill it in (`GCP_PROJECT`, `GCS_BUCKET`, `GOOGLE_APPLICATION_CREDENTIALS` pointing at `sa-key.json`).
2. From `include/dbt/`, run `dbt debug --profiles-dir .` to confirm dbt can reach BigQuery.
3. `astro dev start`.
4. In the Airflow UI, turn on `pipeline_weather` **before** `boston311_pipeline`'s first run, then **Trigger DAG w/ config** with `{"start_date": "2025-06-01"}`. This is the one-time history pull: one API call, ~500 rows. Weekly runs after that pull just the last 14 days. The run ends with `dbt build --select tag:weather --target prod` and a freshness check. `boston311_pipeline`'s full `dbt build` now includes the weather models, so it fails until `raw_weather` exists.
5. To rebuild the weather models by hand: `dbt build --select tag:weather --profiles-dir .` from `include/dbt/`. That writes to `boston311`, the only target.

### Check your numbers

After the backfill run on 10/20/2026, the newest weather date was 10/16/2026. Each later day adds
one date, and each weekly run appends ~10 raw rows.

```sql
-- raw: 503 rows, 503 dates, 2025-06-01 .. 2026-10-16 (more rows than dates once weekly runs append)
select count(*), count(distinct date), min(date), max(date)
from `PROJECT.boston311_raw.raw_weather`;

-- dim: one row per date; through 10/16: 75 freeze-thaw days, 42.34 in of precipitation, max 102°F on 2025-06-24
select count(*), countif(is_freeze_thaw), round(sum(prcp_in), 2), max(tmax_f)
from `PROJECT.boston311.dim_weather_daily`
where weather_date <= '2026-10-16';

-- features: as_of_date runs from 2025-06-05 to (newest weather date + 4); first 29 rows incomplete
select min(as_of_date), max(as_of_date), countif(not wx_is_window_complete)
from `PROJECT.boston311.int_weather__as_of`;

-- after boston311_pipeline runs: every eligible case since 5/1 has a complete weather window
select split, count(*), countif(wx_is_window_complete), countif(wx_freeze_thaw_days_14d > 0)
from `PROJECT.boston311.fct_case_features`
where split is not null
group by split;   -- expect complete = count, and 0 freeze-thaw until winter cases are labeled
```

Small differences later are expected: NOAA swaps preliminary values for final ones about a year on.

### Astronomer

The same steps as the class lab, plus these for weather:

1. **Deployment environment variables:** `GCP_PROJECT` and `GCS_BUCKET`, the same ones `boston311_pipeline` uses. `BQ_RAW_DATASET` is optional (default `boston311_raw`). `DBT_BIN`, `DBT_DIR` and `DBT_TARGET` default to the Dockerfile's dbt venv, `include/dbt` and `prod`, so they don't need setting.
2. **IAM** for the deployment's Workload Identity service account: `roles/storage.objectAdmin` on the bucket, plus `roles/bigquery.dataEditor` and `roles/bigquery.jobUser` on the project. The `create` task makes the raw dataset if it's missing, which `dataEditor` allows.
3. **Hibernation schedule:** the deployment is awake Tuesdays 19:00–23:00 UTC. Weather at 19:15 and `boston311_pipeline` at 20:00 both fit. If the team moves the window, move both crons with it and keep weather first.
4. **Worker queue:** both weather dbt tasks run on the default queue, like `boston311_pipeline`'s `dbt_build`, and call the `dbt` that `requirements.txt` installs.
5. Wake the deployment, then deploy: get a token at cloud.astronomer.io/token, run `astro login -t <token>`, then `astro deploy`.
6. Turn DAGs on one at a time (1 vCPU / 2 GB), weather first. Trigger its backfill once with config `{"start_date": "2025-06-01"}`.

`catchup=False` is deliberate. Every run already covers 14 days, so an Airflow catchup would make one
run per missed Tuesday and pull each date twice. The `start_date` param does the history in one call.

## What changed from the standalone weather folder

The weather piece was first built on its own (10/20) against Nan's starter layout. On this branch:
- The dbt files live under `include/dbt/`, and Tianqi's `profiles.yml` (one `prod` target) and Dockerfile (runtime 3.3-9, dbt-core 1.12.6, dbt-bigquery 1.12.1) replace the standalone ones.
- The DAG runs Tuesdays at 19:15 UTC instead of daily at 4:20 ET. To match, the re-pull window grew from 10 to 14 days and the freshness error dropped from 10 to 9 days.
- `fct_case_features` has the `wx_*` columns (the `int_weather__as_of` join), and `dbt_project.yml` has `weather_lag_days: 4` and an `intermediate` folder config.
- GCS files moved to `raw/weather/dt=RUN_DATE/`, next to the 311 pull's `raw/311/dt=RUN_DATE/`.
- The DuckDB check builds only the weather models.
- `.dockerignore` keeps `sample_data/` and any `*-key.json` (for example `infra/setup_gcp.sh`'s `airflow-sa-key.json`) out of the deployed image.

## For the Phase 1 deck (weather slide)

- **Source:** NOAA daily summaries for Logan; free, no key, ~3–4 days behind. Each weekly run re-pulls 14 days because NOAA revises recent days.
- **Honest lag:** features use weather through open date − 4, the same in training and scoring.
- **Rigor:** schema and volume checks before load; dedupe on reload; a gap-aware date spine; freshness on the weather date itself; a DuckDB check that recomputes the numbers from the raw file.
- **Finding 1:** the model window (from 5/1/2026) has no winter: zero freeze-thaw, snow or icing. Potholes only start in NEW SYSTEM on 6/23/2026.
- **Finding 2:** over all of NEW SYSTEM, winter weather looked like a strong predictor of street-light overdue cases. That was the target-rule change, not weather: within a month the gap vanishes. Inside the model window, rain and wind move overdue rates ±2.5 points and thunder +4–5 points. Phase 2 tests weather by ablation.

## Docs

- [../data-notes.md](../data-notes.md): what we verified about NOAA, the numbers to check against, and the first look
- [github-issues.md](github-issues.md): weather issues for the Projects board
