-- Shared case-level base for the map and ACS pages: fct_cases plus a Monday week_start
-- (America/New_York) and the common overdue label.
-- Label: null until the target has passed; then a closed case is overdue if it closed after target,
-- and any non-Closed status is overdue. "Passed" is judged as of the last load (data_as_of), not the
-- clock, because case statuses are only as fresh as that load. Same rule as
-- mart_service_performance_weekly and mart_service_snapshot, so all dashboard pages agree.
-- Ported from the manual view in docs/dashboard/integrate_dashboard_20261117.sql (same columns).

{{ config(materialized='view', tags=['dashboard']) }}

with as_of as (

    select max(last_loaded_at) as data_as_of from {{ ref('fct_cases') }}

)

select
    c.*,
    date_trunc(date(c.open_date, 'America/New_York'), week(monday)) as week_start,
    case
        when c.target_close_date is null then null
        when c.target_close_date >= a.data_as_of then null
        when c.case_status = 'Closed' then if(c.close_date > c.target_close_date, 1, 0)
        else 1
    end as dashboard_is_overdue
from {{ ref('fct_cases') }} c
cross join as_of a
where c.service_name is not null
