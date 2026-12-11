{{ config(
    materialized='table',
    schema='gold_billing'
) }}

-- Gold profile: dimensional-powerbi-v1/1.0.0
-- Explicit role: fact
-- Actual Silver source: invoice
-- Fact grain: one row per invoice
-- Fact type: transaction

with silver_source as (
    select * from {{ ref('invoice') }}
)

select
    invoice_sk as invoice_sk,
    invoice_id as invoice_id,
    amount as amount,
    cost as cost,
    customer_id as customer_id,
    ship_to_id as ship_to_id,
    invoice_date as invoice_date,
    due_date as due_date,
    billed_to_customer_sk as billed_to_customer_sk,
    ship_to_customer_sk as ship_to_customer_sk,
    _source_identity_ref as _source_identity_ref,
    _loaded_at as _loaded_at
from silver_source
