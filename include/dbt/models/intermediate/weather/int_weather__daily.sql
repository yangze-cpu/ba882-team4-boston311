{{ config(tags=['weather']) }}

-- One row per calendar date from the first to the newest weather date, with daily flags and
-- trailing windows that END on that date. Dates NOAA skipped still get a row (is_observed = false),
-- so a 7-day window is always 7 calendar days. Values NOAA flagged as failing QC are dropped here.

with weather as (
    select * from {{ ref('stg_weather__daily') }}
),

spine as (
    select weather_date
    from unnest(generate_date_array(
        (select min(weather_date) from weather),
        (select max(weather_date) from weather)
    )) as weather_date
),

daily as (
    select
        spine.weather_date,
        weather.weather_date is not null                         as is_observed,
        if(weather.tmax_qc_flag is null, weather.tmax_f, null)   as tmax_f,
        if(weather.tmin_qc_flag is null, weather.tmin_f, null)   as tmin_f,
        if(weather.prcp_qc_flag is null, weather.prcp_in, null)  as prcp_in,
        if(weather.snow_qc_flag is null, weather.snow_in, null)  as snow_in,
        weather.prcp_is_trace,
        weather.snow_is_trace,
        weather.avg_wind_mph,
        weather.max_gust_mph,
        weather.had_fog,
        weather.had_thunder,
        weather.had_ice_pellets,
        weather.had_hail,
        weather.had_glaze,
        weather.had_smoke_haze,
        weather.had_blowing_snow,
        weather.had_high_wind,
        weather.source_flag
    from spine
    left join weather on weather.weather_date = spine.weather_date
),

flags as (
    select
        *,
        (tmax_f + tmin_f) / 2                     as tavg_f,
        -- crossed 32°F both ways in one day: water in cracks freezes, expands, thaws, and potholes form
        tmin_f <= 32 and tmax_f > 32              as is_freeze_thaw,
        tmin_f <= 32                              as is_freezing,
        prcp_in >= 0.01                           as is_wet,         -- measurable (a trace is 0.00)
        prcp_in >= 1.0                            as is_heavy_rain,
        snow_in >= 0.1                            as is_snow,
        -- ice on lines and poles (glaze, sleet) and strong gusts are what knock street lights out
        had_glaze or had_ice_pellets              as is_icing,
        max_gust_mph >= 46                        as is_wind_advisory_gust   -- NWS wind-advisory gust level
    from daily
),

rolling as (
    select
        *,
        sum(prcp_in) over last_3                  as prcp_3d_in,
        sum(prcp_in) over last_7                  as prcp_7d_in,
        countif(is_wet) over last_7               as wet_days_7d,
        sum(snow_in) over last_7                  as snow_7d_in,
        sum(snow_in) over last_30                 as snow_30d_in,
        countif(is_freeze_thaw) over last_14      as freeze_thaw_days_14d,
        countif(is_freeze_thaw) over last_30      as freeze_thaw_days_30d,
        min(tmin_f) over last_7                   as tmin_min_7d_f,
        max(max_gust_mph) over last_3             as max_gust_3d_mph,
        countif(had_thunder) over last_3          as thunder_days_3d,
        countif(is_icing) over last_7             as icing_days_7d,
        -- the windows above are only whole when these equal the window length
        countif(is_observed) over last_7          as observed_days_7d,
        countif(is_observed) over last_30         as observed_days_30d
    from flags
    window
        last_3 as (order by weather_date rows between 2 preceding and current row),
        last_7 as (order by weather_date rows between 6 preceding and current row),
        last_14 as (order by weather_date rows between 13 preceding and current row),
        last_30 as (order by weather_date rows between 29 preceding and current row)
)

select * from rolling
