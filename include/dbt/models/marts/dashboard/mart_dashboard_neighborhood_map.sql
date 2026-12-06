-- Neighborhood Map page: one row per neighborhood, service and week, with the polygon.
-- Keeps every scoped case in its totals, including rows with no neighborhood match.

{{ config(materialized='view', tags=['dashboard']) }}

with m as (

    select
        spatial_neighborhood_id,
        spatial_neighborhood_name,
        service_name,
        week_start,
        count(*)                                 as cases_opened,
        count(dashboard_is_overdue)              as eligible_cases,
        countif(dashboard_is_overdue = 1)        as overdue_cases,
        avg(dashboard_is_overdue)                as overdue_rate,
        countif(tract_geoid is not null)         as cases_with_tract,
        countif(neighborhood_match_count > 1)    as ambiguous_neighborhood_cases
    from {{ ref('v_dashboard_geo_cases') }}
    group by 1, 2, 3, 4

)

select
    m.*,
    n.geography
from m
left join {{ source('boston311_geo', 'v_neighborhood') }} n
    on m.spatial_neighborhood_id = n.neighborhood_id
