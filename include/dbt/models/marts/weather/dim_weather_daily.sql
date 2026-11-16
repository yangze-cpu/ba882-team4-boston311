{{ config(tags=['weather']) }}

-- Grain: one row per calendar date at Boston Logan, from the first to the newest published date.
-- The dashboard and analysis read this; the model's features come from int_weather__as_of instead,
-- which shifts these windows by the publishing lag.

select * from {{ ref('int_weather__daily') }}
