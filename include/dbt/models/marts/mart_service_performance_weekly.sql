-- Weekly performance for every service, by the week a case opened (dashboard: Service Performance).
-- Same overdue rule as fct_case_features and mart_benchmark_weekly's on_time_rate_311:
--   null until the target date has passed; closed -> closed after target; still open -> overdue
-- "Passed" is judged as of the last load, not the clock, because case statuses are only as fresh as
-- that load (in a scheduled run the two are the same moment).
-- Cases opened since model_start_date, so every service is on one stable target rule.

{{ config(materialized='table', tags=['dashboard']) }}

with as_of as (

    select max(last_loaded_at) as data_as_of from {{ ref('fct_cases') }}

),

cases as (

    select
        c.service_name,
        c.case_status,
        c.open_date,
        c.close_date,
        c.target_close_date,
        date(c.open_date, 'America/New_York') as open_day,
        case
            when c.target_close_date is null then null
            when c.target_close_date >= a.data_as_of then null
            when c.case_status = 'Closed' then if(c.close_date > c.target_close_date, 1, 0)
            else 1
        end as is_overdue,
        if(c.case_status = 'Closed',
           timestamp_diff(c.close_date, c.open_date, minute) / 1440, null) as days_to_close
    from {{ ref('fct_cases') }} c
    cross join as_of a
    where c.open_date >= timestamp('{{ var("model_start_date") }}')
      and c.service_name is not null

)

select
    service_name,
    date_trunc(open_day, week(monday))                       as week_start,
    service_name in ('{{ var("model_services") | join("', '") }}') as is_model_service,
    count(*)                                                 as cases_opened,
    countif(case_status = 'Closed')                          as cases_closed,
    count(is_overdue)                                        as eligible_cases,   -- target date passed
    sum(is_overdue)                                          as overdue_cases,
    avg(is_overdue)                                          as overdue_rate,
    1 - avg(is_overdue)                                      as on_time_rate,
    approx_quantiles(days_to_close, 100)[offset(50)]         as median_days_to_close,
    countif(case_status != 'Closed')                         as open_now,
    countif(case_status != 'Closed' and is_overdue = 1)      as open_past_target_now
from cases
group by service_name, week_start
