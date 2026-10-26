{{ config(tags=['weather']) }}

-- One row per date at Logan. Each run re-pulls the last 14 days and NOAA revises recent days,
-- so a date arrives in several loads: keep the latest.
-- NOAA attributes are "measurement flag,quality flag,source flag[,obs time]".

with source as (
    select * from {{ source('weather', 'raw_weather') }}
),

latest as (
    select *
    from source
    qualify row_number() over (partition by date order by _loaded_at desc) = 1
),

renamed as (
    select
        cast(date as date)                                           as weather_date,
        station                                                      as station_id,

        safe_cast(trim(tmax) as float64)                             as tmax_f,
        safe_cast(trim(tmin) as float64)                             as tmin_f,
        safe_cast(trim(prcp) as float64)                             as prcp_in,
        safe_cast(trim(snow) as float64)                             as snow_in,
        safe_cast(trim(awnd) as float64)                             as avg_wind_mph,
        safe_cast(trim(wsf2) as float64)                             as max_wind_2min_mph,
        safe_cast(trim(wsf5) as float64)                             as max_gust_mph,

        -- a trace (too little to measure) is recorded as 0.00 with measurement flag T
        split(prcp_attributes, ',')[safe_offset(0)] = 'T'            as prcp_is_trace,
        split(snow_attributes, ',')[safe_offset(0)] = 'T'            as snow_is_trace,

        -- blank unless the value failed a NOAA quality check (none did from 6/2025 to 10/2026)
        nullif(split(tmax_attributes, ',')[safe_offset(1)], '')      as tmax_qc_flag,
        nullif(split(tmin_attributes, ',')[safe_offset(1)], '')      as tmin_qc_flag,
        nullif(split(prcp_attributes, ',')[safe_offset(1)], '')      as prcp_qc_flag,
        nullif(split(snow_attributes, ',')[safe_offset(1)], '')      as snow_qc_flag,

        -- 1 = NWS preliminary CF6 summary (recent days), W = ASOS summary from ISD (replaces CF6 later)
        split(prcp_attributes, ',')[safe_offset(2)]                  as source_flag,

        -- weather-type flags are only present on days the event happened
        wt01 is not null or wt02 is not null                         as had_fog,
        wt03 is not null                                             as had_thunder,
        wt04 is not null                                             as had_ice_pellets,
        wt05 is not null                                             as had_hail,
        wt06 is not null                                             as had_glaze,
        wt08 is not null                                             as had_smoke_haze,
        wt09 is not null                                             as had_blowing_snow,
        wt11 is not null                                             as had_high_wind,

        _loaded_at
    from latest
)

select * from renamed
