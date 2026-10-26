{{ config(tags=['weather']) }}

-- Weather features as they can be known when a case is scored. Grain: one row per as-of date
-- (the local date a case opened). Each row holds the windows ending weather_lag_days earlier, the
-- newest weather NOAA has reliably published by the morning after the case opens.
-- fct_case_features joins on as_of_date = date(c.open_date, 'America/New_York') for training and
-- scoring alike, so the model never trains on weather it won't have at scoring time.

select
    date_add(weather_date, interval {{ var('weather_lag_days') }} day)  as as_of_date,
    weather_date                                                         as wx_through_date,
    prcp_3d_in                                                           as wx_prcp_3d_in,
    prcp_7d_in                                                           as wx_prcp_7d_in,
    wet_days_7d                                                          as wx_wet_days_7d,
    snow_7d_in                                                           as wx_snow_7d_in,
    snow_30d_in                                                          as wx_snow_30d_in,
    freeze_thaw_days_14d                                                 as wx_freeze_thaw_days_14d,
    freeze_thaw_days_30d                                                 as wx_freeze_thaw_days_30d,
    tmin_min_7d_f                                                        as wx_tmin_min_7d_f,
    max_gust_3d_mph                                                      as wx_max_gust_3d_mph,
    thunder_days_3d                                                      as wx_thunder_days_3d,
    icing_days_7d                                                        as wx_icing_days_7d,
    observed_days_7d = 7 and observed_days_30d = 30                      as wx_is_window_complete
from {{ ref('int_weather__daily') }}
