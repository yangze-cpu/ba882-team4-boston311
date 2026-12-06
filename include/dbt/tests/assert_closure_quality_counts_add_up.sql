-- Every closed case falls in exactly one closure category, so the categories add up to closed_cases.
{{ config(severity='warn', tags=['genai']) }}

select *
from {{ ref('mart_closure_quality_weekly') }}
where repaired + referred_to_other_party + no_issue_found + duplicate + completed_no_detail + other
      + no_comment + not_labeled_yet != closed_cases
   or repaired_on_time > repaired
   or labeled_cases > closed_cases
