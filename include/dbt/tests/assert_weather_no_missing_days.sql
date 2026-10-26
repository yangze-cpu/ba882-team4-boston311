{{ config(severity='warn', tags=['weather']) }}

-- Dates NOAA hasn't published inside our history. The features around them are flagged
-- (wx_is_window_complete = false), but a gap usually means a run should be re-pulled with a backfill.

select weather_date
from {{ ref('dim_weather_daily') }}
where not is_observed
