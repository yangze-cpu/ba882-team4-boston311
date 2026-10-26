-- Weekly on-time rates vs the city's published CityScore goal, per service.
-- Two rates:
--   on_time_rate_311       : closed by the 311 target_close_date (same rule as the model label)
--   on_time_rate_cityscore : closed by the end of the Nth business day after opening,
--                            our reconstruction of the CityScore definition
-- The city stopped publishing these CityScore values in Oct 2025, so the goal
-- (seed city_goals) is a static reference and there is no published value to compare.

{{ config(materialized='table') }}

with goals as (

    select * from {{ ref('city_goals') }}

),

cases as (

    select
        c.case_id,
        c.service_name,
        c.case_status,
        c.open_date,
        c.close_date,
        c.target_close_date,
        date(c.open_date,  'America/New_York') as open_day,
        date(c.close_date, 'America/New_York') as close_day,
        g.goal_rate,
        g.window_business_days
    from {{ ref('fct_cases') }} c
    join goals g using (service_name)
    where c.open_date >= timestamp('{{ var("model_start_date") }}')

),

with_deadline as (

    select
        cases.*,
        dl.date_day as cityscore_deadline_day
    from cases
    join {{ ref('dim_date') }} od
        on od.date_day = cases.open_day
    join {{ ref('dim_date') }} dl
        on dl.is_business_day
       and dl.business_day_index = od.business_day_index + cases.window_business_days

),

labeled as (

    select
        *,
        -- 311 rule; null until the target date has passed
        case
            when target_close_date >= current_timestamp() then null
            when case_status = 'Closed' then if(close_date <= target_close_date, 1, 0)
            else 0
        end as on_time_311,
        -- CityScore-style rule; null until the business-day deadline has passed
        case
            when cityscore_deadline_day >= current_date('America/New_York') then null
            when case_status = 'Closed' then if(close_day <= cityscore_deadline_day, 1, 0)
            else 0
        end as on_time_cityscore
    from with_deadline

)

select
    service_name,
    date_trunc(open_day, week(monday))                         as week_start,
    count(on_time_cityscore)                                   as eligible_cases,
    avg(on_time_311)                                           as on_time_rate_311,
    avg(on_time_cityscore)                                     as on_time_rate_cityscore,
    any_value(goal_rate)                                       as city_goal,
    safe_divide(avg(on_time_cityscore), any_value(goal_rate))  as score   -- 1.0 = goal met
from labeled
group by service_name, week_start
