-- ACS Demographic Analysis page: one row per census tract, service and week.
-- Only cases with a tract and exactly one neighborhood and one tract match (a documented subset).
-- Tract characteristics describe areas, not individual residents or causation.

{{ config(materialized='view', tags=['dashboard']) }}

select
    tract_geoid,
    service_name,
    week_start,
    count(*)                                         as cases_opened,
    count(dashboard_is_overdue)                      as eligible_cases,
    countif(dashboard_is_overdue = 1)                as overdue_cases,
    avg(dashboard_is_overdue)                        as overdue_rate,
    any_value(tract_median_household_income)         as tract_median_household_income,
    any_value(tract_income_censored)                 as tract_income_censored,
    any_value(tract_poverty_rate)                    as tract_poverty_rate,
    any_value(tract_poverty_rate_moe90_approx)       as tract_poverty_rate_moe90_approx,
    count(dashboard_is_overdue) < 30                 as small_sample_flag
from {{ ref('v_dashboard_geo_cases') }}
where tract_geoid is not null
  and neighborhood_match_count = 1
  and tract_match_count = 1
group by 1, 2, 3
