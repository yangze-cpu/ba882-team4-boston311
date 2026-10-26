{{ config(severity='warn', tags=['weather']) }}

-- Days with values outside what Boston has ever recorded (or a low above the high). These usually
-- mean a unit or parsing problem upstream, e.g. NOAA's default tenths of °C sneaking in without units=standard.

select *
from {{ ref('stg_weather__daily') }}
where tmin_f > tmax_f
   or tmax_f not between -30 and 110
   or tmin_f not between -30 and 110
   or prcp_in not between 0 and 12
   or snow_in not between 0 and 40
   or avg_wind_mph not between 0 and 80
