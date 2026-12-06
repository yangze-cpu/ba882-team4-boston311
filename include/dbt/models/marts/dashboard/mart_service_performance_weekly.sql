-- Service Performance page: one row per service per week (cases opened since model_start_date).
-- Rates are row-level; when grouping in the report, use SUM(overdue_cases) / SUM(eligible_cases).

{{ config(materialized='view', tags=['dashboard']) }}

select
    service_name,
    week_start,
    service_name in ({{ "'" ~ var('model_services') | join("','") ~ "'" }})  as is_model_service,
    count(*)                                                as cases_opened,
    countif(case_status = 'Closed')                         as cases_closed,
    count(dashboard_is_overdue)                             as eligible_cases,
    countif(dashboard_is_overdue = 1)                       as overdue_cases,
    avg(dashboard_is_overdue)                               as overdue_rate,
    1 - avg(dashboard_is_overdue)                           as on_time_rate,
    approx_quantiles(
        if(case_status = 'Closed', timestamp_diff(close_date, open_date, minute) / 1440.0, null),
        100
    )[offset(50)]                                           as median_days_to_close,
    countif(case_status != 'Closed')                        as open_now,
    countif(case_status != 'Closed' and dashboard_is_overdue = 1) as open_past_target_now
from {{ ref('v_dashboard_cases') }}
where open_date >= timestamp('{{ var("model_start_date") }}')
group by 1, 2
