-- One clean, typed row per case from today's pull.

with src as (

    select * from {{ source('boston311_raw', 'raw_311') }}

)

select
    case_id,
    safe_cast(open_date         as timestamp) as open_date,
    safe_cast(target_close_date as timestamp) as target_close_date,
    safe_cast(close_date        as timestamp) as close_date,

    case_status,
    closure_reason,
    nullif(trim(closure_comments), '')        as closure_comments,
    on_time,

    service_name,
    case_topic,
    assigned_department,
    assigned_team,
    -- "PWD Street Lighting" and "PWD Street Lighting (BEAM)" -> same group
    trim(regexp_replace(assigned_team, r'\s*\(BEAM\)\s*$', '')) as team_group,
    report_source,

    neighborhood,
    public_works_district,
    city_council_district,
    full_address,
    safe_cast(latitude  as float64)           as latitude,
    safe_cast(longitude as float64)           as longitude,

    cast(_loaded_at as timestamp)             as loaded_at

from src
where case_id is not null
-- Defensive: if the API ever returns a case twice, keep one row.
qualify row_number() over (
    partition by case_id
    order by safe_cast(close_date as timestamp) desc nulls last
) = 1
