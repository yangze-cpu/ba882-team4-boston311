# Dashboard data integration

Status checked: November 17, 2026 (America/New_York).

The Neighborhood Map and ACS pages now use the same overdue rule and weekly reporting scope as Adam's service marts. Both service marts have been deployed as BigQuery logical views and connected to the existing report. This completes the current data integration, not the full four-page dashboard or dbt deployment.

## Links

- [Live report](https://lookerstudio.google.com/reporting/8325f1aa-9555-4958-ba66-23081add30c7)
- [Deployed SQL and validation queries](integrate_dashboard_20261117.sql)
- [Adam's dashboard PR #2](https://github.com/yangze-cpu/ba882-team4-boston311/pull/2)

## Pages and ownership

| Page | Owner | Data source in boston311 | Status in this report |
|---|---|---|---|
| Neighborhood Map | Yangze | mart_dashboard_neighborhood_map | Existing page refreshed with the unified rule |
| ACS Demographic Analysis | Yangze | mart_dashboard_tract_equity | Existing charts refreshed; scope note updated |
| Overview | Adam | mart_service_snapshot | Data source connected; page not created in this report |
| Service Performance | Adam | mart_service_performance_weekly | Data source connected; page not created in this report |

All four connections showed Working after integration. This report currently has two pages. This does not establish whether Adam has charts in a separate report.

## Shared definitions

- Project: ba882-team4-boston311; dataset: boston311.
- Weekly service, neighborhood and ACS views use open_date >= TIMESTAMP('2026-05-01') and exclude null service names, matching Adam's documented scope. The timestamp cutoff is UTC; week_start uses Monday weeks in America/New_York. The first partial week can therefore have an April 27 week_start.
- A case is eligible only when its target_close_date exists and has passed the current timestamp.
- An eligible closed case is overdue when close_date is later than target_close_date. An eligible case with any non-Closed status is overdue.
- Overdue rate = SUM(overdue_cases) / SUM(eligible_cases). On-time rate = 1 - overdue rate. Return null when there are no eligible cases. Do not average grouped rate columns. Existing ACS charts express the ratio as 100 times this value.
- These are the 311 timestamp metrics, not the separate CityScore business-day metric. Do not substitute one for the other when showing a goal.
- Snapshot backlog covers all available history. Its recent-activity windows are anchored to the latest ingestion time, data_as_of. Do not compare this all-history backlog directly with the weekly cohort's backlog.
- Views evaluate overdue status at query time. data_as_of is the source ingestion time; Looker Studio's Data Last Updated is a report refresh/cache timestamp. Neither proves an Airflow deployment succeeded.

## What changed and why

The previous geo label compared calendar dates and recognized only a literal Open status for overdue unclosed cases. The source instead contained In progress, Needs Reallocation, Create and Submit. Those cases were excluded from the old eligible/overdue counts. The new label follows Adam's timestamp rule and includes all non-Closed statuses after their target. No Closed cases with missing close_date were found in this check; this should remain a data-quality check.

The old pages included data back to August 2025. Their reporting scope is now aligned to May 2026, so old PDF figures should not be compared directly with the refreshed report.

The original geo views, source tables, Airflow DAGs and ML models were not modified. Only the two report-facing views were replaced, with new shared views and service marts added.

## Data dependencies

1. fct_cases -> v_dashboard_cases: common case label and week_start; non-null service names.
2. v_dashboard_cases -> mart_service_performance_weekly and mart_service_snapshot.
3. v_dashboard_cases + boston311_geo.v_cases_geo_acs, joined by case_id -> v_dashboard_geo_cases.
4. v_dashboard_geo_cases -> neighborhood map (plus neighborhood geometry) and ACS marts.

The map retains all scoped cases in its totals, including unmatched geography rows that cannot be drawn as polygons. ACS retains only cases with a tract and exactly one neighborhood match and one tract match. Thus the ACS total is a documented subset, not a failed reconciliation. Unavailable in the charts means a missing ACS estimate among included cases; it does not count excluded spatial matches. Tract characteristics describe areas, not individual residents or causation.

## Validation on November 17, 2026

Source data_as_of: 2026-11-17 20:01:58.560869 UTC. These counts are a dated check, not fixed expected values for future refreshes.

| Check | Result |
|---|---:|
| Source cases before scope filters | 92,042 |
| Weekly service / map cases | 82,220 |
| Weekly service / map eligible cases | 79,188 |
| Weekly service / map overdue cases | 20,418 |
| ACS included cases | 82,139 |
| ACS eligible cases | 79,112 |
| ACS overdue cases | 20,390 |
| Cases excluded from ACS by spatial requirements | 81 |
| Duplicate case IDs in unified geo view | 0 |
| Service-week count mismatches: map vs service mart | 0 |
| Invalid weekly count/rate rows | 0 |
| ACS totals equal its filtered underlying cases | Passed |

| Service | Cases | Eligible | Overdue | On-time rate |
|---|---:|---:|---:|---:|
| Pothole | 2,614 | 2,606 | 1,837 | 29.51% |
| Street Light Outage | 2,594 | 2,287 | 1,267 | 44.60% |

The SQL file includes the queries used for these checks. Re-run them against a common source refresh when making changes. Also verify service-week uniqueness, snapshot service uniqueness and goal-key uniqueness when adopting the models in dbt; these were not separately asserted by the saved integration query.

## Deployment and recovery

This was a manual BigQuery view deployment. The SQL is committed for reproducibility; it is not automatically run by Airflow or dbt. Views read the current underlying tables without needing a separate rebuild, subject to Looker Studio caching. Adam's PR #2 remains unmerged and its planned materialization is tables, so reconcile ownership and materializations before deployment. Do not blindly run CREATE OR REPLACE VIEW over a future dbt table.

The old report definitions are retained as:

- boston311.mart_dashboard_neighborhood_map_preintegration_20261117
- boston311.mart_dashboard_tract_equity_preintegration_20261117

These are logical backups of the old definitions, not frozen historical data. To restore the old behavior, replace each report-facing view with SELECT * FROM its corresponding backup, then refresh the report. The unchanged original geo dependencies must remain available.

## Remaining work

- [ ] Add or bring Adam's Overview and Service Performance charts into this report and test filters.
- [ ] Add service/date controls and sample counts to ACS as a separate presentation improvement.
- [ ] Port the shared and geo views into dbt models with ref/source dependencies; reconcile with PR #2.
- [ ] Add both geo marts and the report URL to the boston311_dashboard exposure when the referenced models exist.
- [ ] Add the reconciliation and data-quality assertions to dbt and verify a scheduled end-to-end run.

No claim is made here that the four-page dashboard, PR merge or scheduled dbt integration is complete.
