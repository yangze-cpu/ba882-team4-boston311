-- One row per service per neighborhood (dashboard: Neighborhood Map).
-- Same overdue rule and the same "as of the last load" clock as mart_service_performance_weekly:
--   null until the target date has passed; closed -> closed after target; still open -> overdue
-- Cases opened since model_start_date, so every service is on one stable target rule.
-- Neighborhood is the 311 record's own field; its names match the city's neighborhood boundaries.

{{ config(materialized='table') }}

with as_of as (

    select max(last_loaded_at) as data_as_of from {{ ref('fct_cases') }}

),

cases as (

    select
        c.service_name,
        c.neighborhood,
        c.case_status,
        case
            when c.target_close_date is null then null
            when c.target_close_date >= a.data_as_of then null
            when c.case_status = 'Closed' then if(c.close_date > c.target_close_date, 1, 0)
            else 1
        end as is_overdue
    from {{ ref('fct_cases') }} c
    cross join as_of a
    where c.open_date >= timestamp('{{ var("model_start_date") }}')
      and c.service_name is not null
      and c.neighborhood is not null

)

select
    service_name,
    neighborhood,
    count(*)                                             as cases_opened,
    count(is_overdue)                                    as eligible_cases,   -- target date passed
    sum(is_overdue)                                      as overdue_cases,
    avg(is_overdue)                                      as overdue_rate,
    1 - avg(is_overdue)                                  as on_time_rate,
    countif(case_status != 'Closed')                     as open_now,
    countif(case_status != 'Closed' and is_overdue = 1)  as open_past_target_now
from cases
group by service_name, neighborhood
