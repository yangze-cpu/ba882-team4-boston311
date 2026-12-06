-- Overview page: one row per service, current backlog over all history plus recent activity.
-- Recent windows are anchored to data_as_of (the latest ingestion), not to today.

{{ config(materialized='view', tags=['dashboard']) }}

with as_of as (

    select max(last_loaded_at) as data_as_of
    from {{ ref('v_dashboard_cases') }}

)

select
    c.service_name,
    c.service_name in ({{ "'" ~ var('model_services') | join("','") ~ "'" }}) as is_model_service,
    any_value(g.goal_rate)                                          as city_goal,
    any_value(a.data_as_of)                                         as data_as_of,
    countif(c.case_status != 'Closed')                              as open_now,
    countif(c.case_status != 'Closed' and c.dashboard_is_overdue = 1) as open_past_target_now,
    safe_divide(
        countif(c.case_status != 'Closed' and c.dashboard_is_overdue = 1),
        countif(c.case_status != 'Closed')
    )                                                               as share_of_open_past_target,
    countif(c.open_date  >= timestamp_sub(a.data_as_of, interval 7 day))  as opened_last_7d,
    countif(c.close_date >= timestamp_sub(a.data_as_of, interval 7 day))  as closed_last_7d,
    countif(c.open_date  >= timestamp_sub(a.data_as_of, interval 28 day)) as opened_last_28d,
    1 - avg(if(c.open_date >= timestamp_sub(a.data_as_of, interval 28 day),
               c.dashboard_is_overdue, null))                       as on_time_rate_last_28d,
    count(if(c.open_date >= timestamp_sub(a.data_as_of, interval 28 day),
             c.dashboard_is_overdue, null))                         as eligible_last_28d
from {{ ref('v_dashboard_cases') }} c
cross join as_of a
left join {{ ref('city_goals') }} g using (service_name)
group by 1
