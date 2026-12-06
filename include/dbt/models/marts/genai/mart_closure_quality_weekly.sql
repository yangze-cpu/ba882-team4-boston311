-- Closure Quality page: per service and close week, how "closed" cases were really closed.
--   reported_on_time_rate : closed by the 311 target (what the on-time metric counts as success)
--   verified_repair_rate  : share of closed cases whose comment shows a physical repair
--   repaired_on_time_rate : closed on time AND a verified repair
-- Rates are over cases with a readable label (labeled_cases); use the counts to re-aggregate.

{{ config(materialized='table', tags=['genai']) }}

select
    service_name,
    close_week_start,
    count(*)                                                          as closed_cases,
    countif(closed_on_time)                                           as closed_on_time,
    countif(closure_category not in ('no_comment', 'not_labeled_yet')) as labeled_cases,
    countif(closure_category = 'repaired')                            as repaired,
    countif(closure_category = 'referred_to_other_party')             as referred_to_other_party,
    countif(closure_category = 'no_issue_found')                      as no_issue_found,
    countif(closure_category = 'duplicate')                           as duplicate,
    countif(closure_category = 'completed_no_detail')                 as completed_no_detail,
    countif(closure_category = 'other')                               as other,
    countif(closure_category = 'no_comment')                          as no_comment,
    countif(closure_category = 'not_labeled_yet')                     as not_labeled_yet,
    countif(closed_on_time and closure_category = 'repaired')         as repaired_on_time,
    safe_divide(countif(closed_on_time), count(*))                    as reported_on_time_rate,
    safe_divide(countif(closure_category = 'repaired'),
                countif(closure_category not in ('no_comment', 'not_labeled_yet'))) as verified_repair_rate,
    safe_divide(countif(closed_on_time and closure_category = 'repaired'),
                countif(closure_category not in ('no_comment', 'not_labeled_yet'))) as repaired_on_time_rate
from {{ ref('fct_closure_quality') }}
group by service_name, close_week_start
