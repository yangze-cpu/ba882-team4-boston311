-- One row per case in the model services: label, split and features known at open.
-- Rows with is_overdue = null are not yet eligible (target date not passed):
-- they are left out of training and are the cases the daily scoring task scores.

{{ config(materialized='table') }}

with all_cases as (

    select * from {{ ref('fct_cases') }}

),

cases as (

    select *
    from all_cases
    where service_name in ({{ "'" ~ var('model_services') | join("','") ~ "'" }})
      and open_date >= timestamp('{{ var("model_start_date") }}')

),

-- Team backlog at the moment each case opened (point-in-time: uses only
-- cases opened earlier and still open then; counts all services for that team).
backlog as (

    select
        c.case_id,
        count(o.case_id) as team_open_backlog
    from cases c
    left join all_cases o
        on  o.team_at_open = c.team_at_open
        and o.open_date < c.open_date
        and (o.close_date is null or o.close_date > c.open_date)
    group by c.case_id

)

select
    c.case_id,
    c.open_date,

    -- Label from dates, not the on_time flag (it lags for open cases).
    case
        when c.target_close_date >= current_timestamp() then null       -- not eligible yet
        when c.case_status = 'Closed' then if(c.close_date > c.target_close_date, 1, 0)
        else 1                                                          -- open, past target
    end as is_overdue,

    -- Time-based split by open date; null = not eligible yet.
    case
        when c.target_close_date >= current_timestamp() then null
        when c.open_date < timestamp('{{ var("validation_start") }}') then 'train'
        when c.open_date < timestamp('{{ var("test_start") }}') then 'validation'
        else 'test'
    end as split,

    -- Features known when the case opened.
    c.service_name,
    coalesce(c.team_at_open, 'Unknown')            as team_at_open,
    coalesce(c.neighborhood, 'Unknown')            as neighborhood,
    coalesce(c.public_works_district, 'Unknown')   as public_works_district,
    coalesce(c.report_source, 'Unknown')           as report_source,
    timestamp_diff(c.target_close_date_at_open, c.open_date, hour) as target_window_hours,
    extract(dayofweek from datetime(c.open_date, 'America/New_York')) as open_dow,
    extract(hour      from datetime(c.open_date, 'America/New_York')) as open_hour,
    extract(month     from datetime(c.open_date, 'America/New_York')) as open_month,
    coalesce(b.team_open_backlog, 0)               as team_open_backlog

    -- To add next (all point-in-time, using only data from before open_date):
    --   service_cases_7d, team_overdue_rate_30d, prior_reports_90d_50m,
    --   is_holiday (join the holidays seed), lagged weather (join dim_weather_daily).

from cases c
left join backlog b using (case_id)
