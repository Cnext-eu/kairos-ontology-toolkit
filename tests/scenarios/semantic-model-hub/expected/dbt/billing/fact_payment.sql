{{ config(
    materialized='table',
    schema='gold_billing'
) }}

-- Gold profile: dimensional-powerbi-v1/1.0.0
-- Explicit role: fact
-- Actual Silver source: payment
-- Fact grain: one row per payment
-- Fact type: transaction

with silver_source as (
    select * from {{ ref('payment') }}
)

select
    payment_sk as payment_sk,
    payment_id as payment_id,
    payment_invoice_id as payment_invoice_id,
    payer_id as payer_id,
    paid_amount as paid_amount,
    payment_date as payment_date,
    posted_at as posted_at,
    cast(posted_at as date) as posted_at_date,
    invoice_sk as invoice_sk,
    customer_sk as customer_sk,
    _source_identity_ref as _source_identity_ref,
    _loaded_at as _loaded_at
from silver_source
