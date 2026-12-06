-- Fails on any row the dashboard would show wrong: a duplicate service-week, a rate outside 0-1,
-- or counts that can't add up (more closed, eligible or open than opened).

{{ config(severity='warn', tags=['dashboard']) }}

with weekly as (

    select
        service_name,
        week_start,
        count(*) over (partition by service_name, week_start) as rows_per_grain,
        cases_opened, cases_closed, eligible_cases, overdue_cases, open_now, open_past_target_now,
        overdue_rate
    from {{ ref('mart_service_performance_weekly') }}

)

select 'weekly' as model, service_name, cast(week_start as string) as detail
from weekly
where rows_per_grain > 1
   or overdue_rate not between 0 and 1
   or cases_closed + open_now != cases_opened
   or eligible_cases > cases_opened
   or overdue_cases > eligible_cases
   or open_past_target_now > open_now

union all

select 'snapshot', service_name, 'rates or backlog out of range'
from {{ ref('mart_service_snapshot') }}
where on_time_rate_last_28d not between 0 and 1
   or share_of_open_past_target not between 0 and 1
   or open_past_target_now > open_now
