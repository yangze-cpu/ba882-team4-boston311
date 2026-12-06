-- Counts and rates in the weekly mart must be internally consistent.
{{ config(severity='warn', tags=['dashboard']) }}

select *
from {{ ref('mart_service_performance_weekly') }}
where overdue_cases > eligible_cases
   or eligible_cases > cases_opened
   or cases_closed + open_now != cases_opened
   or overdue_rate not between 0 and 1
   or open_past_target_now > open_now
