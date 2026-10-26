# Weather issues (paste into GitHub Projects)

The weather share of the Phase 1 board. Each issue has an owner role and a "done when". Work on a
branch per issue (e.g. `weather/backfill`) and merge through a reviewed PR.

1. **[Ingestion] Verify the NOAA source.** Station, lag, units, empty-response behavior, fields present. Done: see `docs/data-notes.md` (10/20).
2. **[Ingestion] Weather DAG: extract → GCS → BigQuery raw with schema and volume checks.** Done when: `pipeline_weather` runs in Cloud Shell standalone and `boston311_raw.raw_weather` has rows.
3. **[Ingestion] One-time history pull.** Trigger with `{"start_date": "2025-06-01"}`. Done when: raw has 503+ distinct dates starting 2025-06-01 (`docs/weather/README.md`, "Check your numbers").
4. **[Analytics eng] Weather dbt models and tests on BigQuery.** `stg_weather__daily`, `int_weather__daily`, `dim_weather_daily`, `int_weather__as_of`, all in `boston311`. Done when: `dbt build --select tag:weather --target prod` passes from `include/dbt/` and the counts match the README.
5. **[Analytics eng] Merge weather into the team pipeline.** Branch `feature/weather-pipeline` puts it on Tianqi's layout and adds the lag var and the `int_weather__as_of` join on `date(c.open_date, 'America/New_York')` to `fct_case_features`. Done when: the PR is reviewed and merged, `fct_case_features` has `wx_*` columns for every eligible case, and a reviewer has checked the lag.
6. **[Ingestion] Deploy to Astronomer.** Env vars, IAM, and the Tuesday 19:00–23:00 UTC wake window for weather (19:15) and `boston311_pipeline` (20:00). Done when: a scheduled run of both succeeds on Astronomer and freshness passes.
7. **[Data science] Weather ablation plan for Phase 2.** Model with vs. without `wx_*`, on the starter's time split, per service with bootstrap CIs. Rain, wind and thunder only until winter cases are labeled. Done when: the plan is in the Phase 1 deck. Context: `docs/data-notes.md`.
