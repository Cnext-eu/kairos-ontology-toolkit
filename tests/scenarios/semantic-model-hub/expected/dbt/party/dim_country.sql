{{ config(
    materialized='table',
    schema='gold_party'
) }}

-- Gold profile: dimensional-powerbi-v1/1.0.0
-- Explicit role: dimension
-- Actual Silver source: country

with silver_source as (
    select * from {{ ref('country') }}
)

select
    country_sk as country_sk,
    code as code,
    country_name as country_name,
    _source_identity_ref as _source_identity_ref,
    _loaded_at as _loaded_at
from silver_source
