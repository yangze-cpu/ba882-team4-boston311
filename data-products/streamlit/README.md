# Dashboard (Streamlit)

The Boston 311 Overdue Early Warning dashboard. The monitoring pages read only the dbt marts, so every
number on them is version-controlled SQL (see `docs/dashboard/README.md` for the marts and the overdue
rule). The Early Warning page reads the model team's views in the `mlops` dataset.

| Page | File | Marts |
|---|---|---|
| Overview | `views/overview.py` | `mart_service_snapshot`, `mart_benchmark_weekly` |
| Service Performance | `views/service_performance.py` | `mart_service_performance_weekly`, `mart_service_snapshot` |
| Neighborhood Map | `views/neighborhood_map.py` | `mart_neighborhood_performance`, plus `assets/boston_neighborhoods.geojson` |
| Equity | `views/equity.py` (shaping in `acs.py`) | `mart_dashboard_tract_equity` (census tract ACS view; BigQuery only, empty in local mode) |
| Early Warning | `views/early_warning.py` | `mlops.v_at_risk_cases`, `mlops.v_model_health`, `mlops.live_eval_cases` (model team's views) |
| Closure Quality | `views/closure_quality.py` | `mart_closure_quality_weekly`, `fct_closure_quality` (Gemini labels from the `genai_closure_quality` DAG; BigQuery only, empty in local mode) |

## Run it

```bash
cd data-products/streamlit
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
```

**With no GCP login** (real data from the public 311 API, built locally in DuckDB):

```bash
python dev/build_local_data.py          # about a minute; writes local_data/*.parquet
DATA_SOURCE=local streamlit run app.py
```

Local mode has no model scores, so the Early Warning page shows an empty state there.

**Against BigQuery** (what the deployed app does):

```bash
gcloud auth application-default login   # once
streamlit run app.py
```

If a mart isn't in BigQuery (today that is `mart_neighborhood_performance`, until the pipeline
builds it), the app runs the same SQL from `queries/` on `fct_cases` instead, so it works either way.
The two service marts are dbt tables, rebuilt by every scheduled run.

## How it fits together

- **`data.py`** is the only place that talks to a data source. Pages call `data.snapshot()`,
  `data.weekly()`, `data.benchmark()`, `data.neighborhoods()` and, for the model's views,
  `data.at_risk()`, `data.model_health()` and `data.live_eval()` (dataset from `MLOPS_DATASET`,
  default `mlops`; every column typed explicitly in `data.MODEL_VIEWS`); results are cached for an hour. It also holds the chart
  colors (one fixed color per service) and the number formatters.
- **`acs.py`** groups census tracts into poverty and income quartiles (each tract once, like SQL
  `NTILE(4)`) and pools their cases, with 95% intervals, for the Equity page. Pure pandas, so
  `tests/test_equity.py` checks the numbers directly.
- **`queries/*.sql`** are generated from the dbt models by `dev/build_local_data.py`. Don't edit
  them; `tests/test_queries.py` fails if they drift from the models.
- **`local_data/`** is git-ignored. The numbers there come from the same SQL translated to DuckDB
  and a pull at build time, so expect small differences from BigQuery.

## Design

The look lives in two places: `.streamlit/config.toml` (colors, fonts, radius, metric sizes,
sidebar) and `ui.py` (the Altair chart theme, design tokens, the few CSS rules config can't express,
and the building blocks pages share). `views/overview.py` is the reference page.

- **Fonts**: Space Grotesk for headings and metric values, IBM Plex Sans for body and charts (the
  team deck's pair), loaded from Google Fonts with system fallbacks.
- **Surface**: soft neutral page, white cards (`ui.card`), one accent (`#2a78d6`). Red and green
  are for status only.
- **Every page** starts with `ui.page_header(title, question, scope=...)`: the title, the question
  the page answers, and chips for data as of, source (the local-sample note in local mode) and scope.
- **Every chart** sits in a `ui.card` whose title states the takeaway, computed from the data
  ("Neither service reached the 80% goal in any week shown"), and whose subtitle gives the rule and
  period. Render it with `ui.chart(chart, id=...)`; the id is what tests look up.
- **Services**: Pothole `#2a78d6` and Street Light Outage `#eb6834` keep those colors on every page.
  Any other service is grey context (`ui.OTHER`), never the headline.
- **Two on-time rules, never mixed**: the 311 target-date rule (the model's label) is never drawn
  against the 80% goal and never gets a "pts vs goal" delta. The goal (`ui.goal_rule`,
  `ui.goal_delta`) belongs only to the CityScore-rule series.
- **Model output** appears only on the Early Warning page, read from the model team's views, never
  invented. That page states how far to trust the model (AUC next to the baseline, precision,
  recall, and the live check) beside the queue, not in a footnote.
- **Words**: "on time" and "overdue", never "late". Rates come from summed counts. Snapshot backlog
  numbers (all history) are labeled apart from the weekly marts (cases opened since May 1, 2026).
- **Charts**: one y-axis, 2px lines, bars with 4px rounded ends, recessive gridlines, labels in
  neutral ink, a tooltip on every mark, a legend only with two or more series, a "Show data"
  expander (`ui.show_data`) with the numbers behind each card, and definitions in a
  "How to read this" card (`ui.definitions`).
- **Layout**: rows of cards use `ui.flow(key)`, which wraps to one card per line on a narrow window.
- **CSS** is all in `ui.CSS`, injected once by `app.py`, and targets `data-testid` attributes and
  the `st-key-<key>` class of keyed containers only, never Streamlit's generated class names.

## Add a page

1. Create `views/<name>.py`. (The folder is not called `pages/` on purpose: Streamlit auto-discovers a
   folder with that name, and a direct link to a page on a freshly started server would then run
   the page file on its own, without the shell, the theme CSS or the navigation.) Don't call `st.set_page_config` (app.py does); read data with
   `import data`.
2. Add one `st.Page(...)` line to the list in `app.py`.
3. If the page needs a new mart, add a loader to `data.py` and the mart to `MARTS`, and list the
   mart under `depends_on` in `include/dbt/models/exposures.yml`.

## Tests

```bash
python -m pytest -q tests
```

Page tests run each page headless (Streamlit's `AppTest`) on small hand-made marts in
`tests/conftest.py`: no BigQuery, no network.

## Deploy (Cloud Run)

**Status, 12/6:** deployed at https://boston311-dashboard-7yaj6c3qlq-uc.a.run.app, running as
`sa-dashboard`. The image was checked on Cloud Run with all four pages loading live data. The
service is still private and `sa-dashboard` has no BigQuery access yet: both wait on the project
Owner running the two role grants and the public-access command below.

Same pattern as the class repo. The app runs as its own service account, `sa-dashboard`, which can
only read BigQuery.

One-time setup. Creating the account needs Editor on the project; the two role grants need the
project **Owner**:

```bash
gcloud iam service-accounts create sa-dashboard --display-name="Dashboard (read-only)" \
  --project ba882-team4-boston311
gcloud projects add-iam-policy-binding ba882-team4-boston311 \
  --member="serviceAccount:sa-dashboard@ba882-team4-boston311.iam.gserviceaccount.com" \
  --role="roles/bigquery.jobUser"
gcloud projects add-iam-policy-binding ba882-team4-boston311 \
  --member="serviceAccount:sa-dashboard@ba882-team4-boston311.iam.gserviceaccount.com" \
  --role="roles/bigquery.dataViewer"
```

Then, from this folder:

```bash
bash deploy.sh
```

The script builds the image in Cloud Build and deploys it to Cloud Run with no key file. Its
`--allow-unauthenticated` flag makes the service public, like the class example (the data is public
311 data). Only an Owner or a Cloud Run Admin can set that. For anyone else the service is deployed
but stays private, and an Owner opens it with:

```bash
gcloud run services add-iam-policy-binding boston311-dashboard --region us-central1 \
  --project ba882-team4-boston311 --member="allUsers" --role="roles/run.invoker"
```
