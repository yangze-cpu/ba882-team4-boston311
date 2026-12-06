# Dashboard: Overview and Service Performance pages

**A Streamlit app in `data-products/streamlit/` builds these pages from the same marts** (run,
test and deploy steps are in its README). It sits alongside the team's Looker Studio report and does
not replace it. The notes below were written for the Looker version of these two pages and are kept
for the chart definitions.

The dashboard reads only dbt marts in BigQuery, so every number on these two pages is
version-controlled SQL. Neighborhood Map and Demographic Analysis are Yangze's pages; they go in
the same report and get added to the `boston311_dashboard` exposure in
`include/dbt/models/exposures.yml`.

| Page | Audience | Question it answers | Marts |
|---|---|---|---|
| Overview | 311 leadership | Are we meeting the 80% goal, and how big is the late backlog right now? | `mart_service_snapshot`, `mart_benchmark_weekly` |
| Service Performance | Department heads | For one service: volume, on-time rate and time to close, week by week, and how it compares with every other service | `mart_service_performance_weekly`, `mart_service_snapshot` |

## The marts

All three are tables in the `boston311` dataset, rebuilt by `dbt_build` on every scheduled run.
The two service marts replace the views first deployed by hand for the Looker report
(`INTEGRATION.md`, `integrate_dashboard_20261117.sql`), with the same names and columns. The team
chose one clock for "overdue": every dashboard model judges it as of the last load (`data_as_of`),
including the map and ACS models in `include/dbt/models/marts/dashboard/`.

- **`mart_benchmark_weekly`** (already there): Pothole and Street Light Outage only. Weekly on-time
  rate under the 311 rule and the CityScore business-day rule, with the 80% goal.
- **`mart_service_performance_weekly`**: one row per service per week opened, for every service,
  since `model_start_date` (5/1/2026). `cases_opened`, `cases_closed`, `eligible_cases` (target date
  passed), `overdue_cases`, `overdue_rate`, `on_time_rate`, `median_days_to_close` (closed cases
  only), `open_now`, `open_past_target_now`, `is_model_service`.
- **`mart_service_snapshot`**: one row per service as of the last load. Backlog over all open
  cases (`open_now`, `open_past_target_now`, `share_of_open_past_target`); `opened_last_7d`,
  `closed_last_7d`, `opened_last_28d`; `on_time_rate_last_28d` with its `eligible_last_28d`;
  `city_goal` for the two services that have one; `data_as_of`.

The overdue rule is the same everywhere, and the same as the model label in `fct_case_features`:
no label until the target date has passed; a closed case is overdue if it closed after its target;
a case still open past its target is overdue.

`tests/assert_dashboard_marts_consistent.sql` fails the build if a service-week repeats, a rate falls
outside 0–1, or the counts can't add up.

## Connecting Looker Studio

1. lookerstudio.google.com → Blank report → Add data → **BigQuery** → project
   `ba882-team4-boston311` → dataset `boston311` → `mart_service_snapshot`. Add
   `mart_service_performance_weekly` and `mart_benchmark_weekly` the same way.
2. Data credentials: **Owner's credentials**, so viewers without BigQuery access can see it.
3. Theme: Simple. One accent color for "on time"; the 80% goal is always a dashed reference line.

**Never average a rate column across rows.** A week with 3 eligible cases would count as much as a
week with 300. Add these calculated fields to `mart_service_performance_weekly` instead:

| Field | Formula |
|---|---|
| On-time rate | `1 - SUM(overdue_cases) / SUM(eligible_cases)` |
| Median days to close (weekly) | `AVG(median_days_to_close)` (only on charts with one row per week) |

And this one to `mart_service_snapshot`:

| Field | Formula |
|---|---|
| Share of open cases past target | `SUM(open_past_target_now) / SUM(open_now)` |

## Page 1: Overview

| Element | Data source | Setup |
|---|---|---|
| Title + "Data as of" | `mart_service_snapshot` | Scorecard, metric `MAX(data_as_of)` |
| Scorecard: Pothole on-time, last 28 days | `mart_service_snapshot` | Metric `on_time_rate_last_28d`, filter `service_name = Pothole`, percent format, subtitle "goal 80%" |
| Scorecard: Streetlight on-time, last 28 days | `mart_service_snapshot` | Same, filter `service_name = Street Light Outage` |
| Scorecard: open cases past target | `mart_service_snapshot` | `SUM(open_past_target_now)`, all services |
| Scorecard: cases opened, last 7 days | `mart_service_snapshot` | `SUM(opened_last_7d)`, all services |
| Line chart: weekly on-time vs goal | `mart_benchmark_weekly` | Dimension `week_start`, breakdown `service_name`, metric `on_time_rate_cityscore`; filter `eligible_cases >= 20`; reference line 0.8 labeled "CityScore goal" |
| Bar chart: biggest late backlogs | `mart_service_snapshot` | Dimension `service_name`, metric `open_past_target_now`, sort descending, top 10 |

## Page 2: Service Performance

| Element | Data source | Setup |
|---|---|---|
| Drop-down control | `mart_service_performance_weekly` | Field `service_name`, single select, default Pothole |
| Date range control | | Default: since 5/1/2026; date field `week_start` |
| Scorecards | `mart_service_performance_weekly` | `SUM(cases_opened)`, On-time rate (calculated), `SUM(open_past_target_now)` |
| Combo chart: volume and on-time | `mart_service_performance_weekly` | Dimension `week_start`; bars `SUM(cases_opened)`; line On-time rate on the right axis |
| Line chart: days to close | `mart_service_performance_weekly` | Dimension `week_start`, metric Median days to close (weekly) |
| Table: every service | `mart_service_snapshot` | Columns `service_name`, `opened_last_28d`, `on_time_rate_last_28d`, `open_now`, `open_past_target_now`, Share of open cases past target; sort by `open_past_target_now`; heatmap on `on_time_rate_last_28d`; this table ignores the drop-down |

The two weeks before each run have few eligible cases, because most targets haven't passed yet, so
their on-time rate is noisy. The benchmark chart's `eligible_cases >= 20` filter handles that on
the Overview page.

## Check your numbers

From the public 311 API on 11/4/2026, with the marts run in DuckDB. BigQuery should land close to
these, shifted by however much newer its last load is.

| What | Value |
|---|---|
| Services in the snapshot | 76 |
| On-time since 5/1, 311 rule | Pothole 29.6%, Street Light Outage 47.0% |
| Open past target now | Sidewalk Repair 2,060 · Street Light Outage 912 · Pruning Request 719 · Litter & Debris 528 · Pothole 517 |
| On-time, last 28 days | Pothole 35.0% (n = 311) · Street Light Outage 38.5% (n = 247) |
