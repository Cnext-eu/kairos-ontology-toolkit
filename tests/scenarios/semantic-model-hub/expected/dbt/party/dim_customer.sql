{{ config(
    materialized='table',
    schema='gold_party'
) }}

-- Gold profile: dimensional-powerbi-v1/1.0.0
-- Explicit role: dimension
-- Actual Silver source: customer

with silver_source as (
    select * from {{ ref('customer') }}
)

select
    customer_sk as customer_sk,
    customer_id as customer_id,
    customer_name as customer_name,
    country_code as country_code,
    head_office_country_code as head_office_country_code,
    signed_up_on as signed_up_on,
    country_country_sk as country_country_sk,
    head_office_country_country_sk as head_office_country_country_sk,
    _source_identity_ref as _source_identity_ref,
    _loaded_at as _loaded_at
from silver_source
