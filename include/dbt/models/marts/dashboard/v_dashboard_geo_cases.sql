-- Case-level base for the map and ACS pages: geo/ACS attributes per case plus the shared label.

{{ config(materialized='view', tags=['dashboard']) }}

select
    g.*,
    c.dashboard_is_overdue,
    c.week_start
from {{ ref('v_dashboard_cases') }} c
left join {{ source('boston311_geo', 'v_cases_geo_acs') }} g using (case_id)
where c.open_date >= timestamp('{{ var("model_start_date") }}')
