-- The map and the service mart must count the same cases per service and week.
{{ config(severity='warn', tags=['dashboard']) }}

with s as (
    select service_name, week_start,
           sum(cases_opened) as n, sum(eligible_cases) as e, sum(overdue_cases) as o
    from {{ ref('mart_service_performance_weekly') }}
    group by 1, 2
),
m as (
    select service_name, week_start,
           sum(cases_opened) as n, sum(eligible_cases) as e, sum(overdue_cases) as o
    from {{ ref('mart_dashboard_neighborhood_map') }}
    group by 1, 2
)
select *
from s full join m using (service_name, week_start)
where s.n is null or m.n is null or s.n != m.n or s.e != m.e or s.o != m.o
