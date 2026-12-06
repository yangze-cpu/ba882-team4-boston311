-- One row per service and week in the Service Performance mart.
{{ config(severity='warn', tags=['dashboard']) }}

select service_name, week_start, count(*) as n
from {{ ref('mart_service_performance_weekly') }}
group by 1, 2
having count(*) > 1
