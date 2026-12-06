-- Shared case-level base for every dashboard page: fct_cases plus a Monday week_start
-- (America/New_York) and the common overdue label.
-- Label: null until the target timestamp has passed; then a closed case is overdue if it closed
-- after target, and any non-Closed status is overdue. Same rule as fct_case_features.is_overdue.
-- Ported from the manual view in docs/dashboard/integrate_dashboard_20261117.sql (same columns).

{{ config(materialized='view', tags=['dashboard']) }}

select
    c.*,
    date_trunc(date(c.open_date, 'America/New_York'), week(monday)) as week_start,
    case
        when c.target_close_date is null then null
        when c.target_close_date >= current_timestamp() then null
        when c.case_status = 'Closed' then if(c.close_date > c.target_close_date, 1, 0)
        else 1
    end as dashboard_is_overdue
from {{ ref('fct_cases') }} c
where c.service_name is not null
