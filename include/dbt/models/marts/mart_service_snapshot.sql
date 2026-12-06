-- One row per service as of the latest pipeline run (dashboard: Overview scorecards and tables).
-- Backlog counts cover every open case, however old; recent-activity and on-time columns use the
-- same overdue rule as mart_service_performance_weekly.

{{ config(materialized='table', tags=['dashboard']) }}

with as_of as (

    -- "Now" is the last load, not the clock: case statuses are only as fresh as that load, so a
    -- target that passed since then can't be judged yet. In a scheduled run the two are the same.
    select max(last_loaded_at) as data_as_of from {{ ref('fct_cases') }}

),

cases as (

    select
        c.service_name,
        c.case_status,
        c.open_date,
        c.close_date,
        c.target_close_date,
        case
            when c.target_close_date is null then null
            when c.target_close_date >= a.data_as_of then null
            when c.case_status = 'Closed' then if(c.close_date > c.target_close_date, 1, 0)
            else 1
        end as is_overdue
    from {{ ref('fct_cases') }} c
    cross join as_of a
    where c.service_name is not null

),

goals as (

    select service_name, goal_rate from {{ ref('city_goals') }}

)

select
    c.service_name,
    c.service_name in ('{{ var("model_services") | join("', '") }}') as is_model_service,
    any_value(g.goal_rate)                                            as city_goal,
    any_value(a.data_as_of)                                           as data_as_of,

    -- Backlog right now
    countif(c.case_status != 'Closed')                                as open_now,
    countif(c.case_status != 'Closed' and c.is_overdue = 1)           as open_past_target_now,
    safe_divide(countif(c.case_status != 'Closed' and c.is_overdue = 1),
                countif(c.case_status != 'Closed'))                   as share_of_open_past_target,

    -- Last 7 and 28 days before the last load
    countif(c.open_date >= timestamp_sub(a.data_as_of, interval 7 day))   as opened_last_7d,
    countif(c.close_date >= timestamp_sub(a.data_as_of, interval 7 day))  as closed_last_7d,
    countif(c.open_date >= timestamp_sub(a.data_as_of, interval 28 day))  as opened_last_28d,

    -- On-time rate for cases opened in the last 28 days whose target has passed
    1 - avg(if(c.open_date >= timestamp_sub(a.data_as_of, interval 28 day), c.is_overdue, null))
                                                                      as on_time_rate_last_28d,
    count(if(c.open_date >= timestamp_sub(a.data_as_of, interval 28 day), c.is_overdue, null))
                                                                      as eligible_last_28d
from cases c
cross join as_of a
left join goals g using (service_name)
group by c.service_name
