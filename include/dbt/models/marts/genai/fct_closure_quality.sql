-- One row per closed case in the model services (since model_start_date), with how it was actually
-- closed according to Gemini's reading of the crew's closure comment.
-- closure_category: a Gemini category, 'no_comment' (no text to read) or 'not_labeled_yet'.
-- closed_on_time follows the 311 target rule (same as the overdue label): closed by target_close_date.

{{ config(materialized='table', tags=['genai']) }}

with cases as (

    select *
    from {{ ref('fct_cases') }}
    where case_status = 'Closed'
      and service_name in ({{ "'" ~ var('model_services') | join("','") ~ "'" }})
      and open_date >= timestamp('{{ var("model_start_date") }}')

),

labels as (

    -- latest label per comment, should a newer prompt version relabel it
    select *
    from {{ source('genai', 'closure_comment_labels') }}
    qualify row_number() over (partition by comment_hash order by labeled_at desc) = 1

)

select
    c.case_id,
    c.service_name,
    c.neighborhood,
    c.open_date,
    c.close_date,
    c.target_close_date,
    date_trunc(date(c.close_date, 'America/New_York'), week(monday))  as close_week_start,
    c.closure_reason                                                  as city_closure_reason,
    c.closure_comments,
    case
        when c.closure_comments is null then 'no_comment'
        when l.category is null then 'not_labeled_yet'
        else l.category
    end                                                               as closure_category,
    l.reason                                                          as genai_reason,
    l.model                                                           as genai_model,
    l.prompt_version                                                  as genai_prompt_version,
    c.target_close_date is not null and c.close_date <= c.target_close_date as closed_on_time,
    l.category = 'repaired'                                           as is_verified_repair
from cases c
left join labels l
    on l.comment_hash = to_hex(sha256(c.closure_comments))
