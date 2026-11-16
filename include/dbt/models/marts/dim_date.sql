-- One row per calendar day, with business-day flags.
-- business_day_index counts business days up to and including each date, so
-- "the Nth business day after day D" is the business day whose index is index(D) + N.

{{ config(materialized='table') }}

with days as (

    select d as date_day
    from unnest(generate_date_array('2025-10-01', '2027-12-31')) as d

),

flags as (

    select
        days.date_day,
        extract(dayofweek from days.date_day) in (1, 7) as is_weekend,   -- Sun = 1, Sat = 7
        h.holiday_date is not null                         as is_holiday
    from days
    left join {{ ref('holidays') }} h
        on h.holiday_date = days.date_day

)

select
    date_day,
    is_weekend,
    is_holiday,
    not is_weekend and not is_holiday as is_business_day,
    sum(if(not is_weekend and not is_holiday, 1, 0)) over (order by date_day) as business_day_index
from flags
