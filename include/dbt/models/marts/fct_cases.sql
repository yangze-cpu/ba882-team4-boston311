-- One current row per case. Daily MERGE on case_id:
--   new case_id      -> inserted, opening-state columns filled
--   existing case_id -> updated, EXCEPT the opening-state columns (frozen)
-- last_changed_at moves only when a tracked field actually changed.

{{ config(
    materialized = 'incremental',
    unique_key = 'case_id',
    incremental_strategy = 'merge',
    merge_exclude_columns = [
        'team_at_open', 'department_at_open', 'topic_at_open',
        'target_close_date_at_open', 'first_seen_at'
    ]
) }}

with src as (

    select * from {{ ref('stg_311__cases') }}

)

{% if is_incremental() %}
, prev as (

    select case_id, case_status, close_date, closure_reason,
           closure_comments, on_time, assigned_team, target_close_date,
           last_changed_at
    from {{ this }}

)
{% endif %}

select
    src.case_id,
    src.open_date,
    src.target_close_date,
    src.close_date,
    src.case_status,
    src.closure_reason,
    src.closure_comments,
    src.on_time,
    src.service_name,
    src.case_topic,
    src.assigned_department,
    src.assigned_team,
    src.team_group,
    src.report_source,
    src.neighborhood,
    src.public_works_district,
    src.city_council_district,
    src.full_address,
    src.latitude,
    src.longitude,

    -- Opening state: written on insert, never updated (merge_exclude_columns).
    src.team_group          as team_at_open,
    src.assigned_department as department_at_open,
    src.case_topic          as topic_at_open,
    src.target_close_date   as target_close_date_at_open,
    src.loaded_at           as first_seen_at,

    src.loaded_at           as last_loaded_at,

    {% if is_incremental() %}
    case
        when prev.case_id is null then src.loaded_at
        when src.case_status       is distinct from prev.case_status
          or src.close_date        is distinct from prev.close_date
          or src.closure_reason    is distinct from prev.closure_reason
          or src.closure_comments  is distinct from prev.closure_comments
          or src.on_time           is distinct from prev.on_time
          or src.assigned_team     is distinct from prev.assigned_team
          or src.target_close_date is distinct from prev.target_close_date
        then src.loaded_at
        else prev.last_changed_at
    end                     as last_changed_at
    {% else %}
    src.loaded_at           as last_changed_at
    {% endif %}

from src
{% if is_incremental() %}
left join prev using (case_id)
{% endif %}
