-- Weekly performance for every service, by the week a case opened (dashboard: Service Performance).
-- Same overdue rule as fct_case_features and mart_benchmark_weekly's on_time_rate_311:
--   null until the target date has passed; closed -> closed after target; still open -> overdue
-- Cases opened since model_start_date, so every service is on one stable target rule.

{{ config(materialized='table') }}

with cases as (

    select
        service_name,
        case_status,
        open_date,
        close_date,
        target_close_date,
        date(open_date, 'America/New_York') as open_day,
        case
            when target_close_date is null then null
            when target_close_date >= current_timestamp() then null
            when case_status = 'Closed' then if(close_date > target_close_date, 1, 0)
            else 1
        end as is_overdue,
        if(case_status = 'Closed',
           timestamp_diff(close_date, open_date, minute) / 1440, null) as days_to_close
    from {{ ref('fct_cases') }}
    where open_date >= timestamp('{{ var("model_start_date") }}')
      and service_name is not null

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
