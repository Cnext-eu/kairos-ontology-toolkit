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
    _loaded_at as _loaded_at,
    cast({{ dbt.datediff('cast(due_date as date)', kairos_as_of_date('Europe/Brussels'), 'day') }} as {{ dbt.type_bigint() }}) as days_past_due,
    case
        when (cast({{ dbt.datediff('cast(due_date as date)', kairos_as_of_date('Europe/Brussels'), 'day') }} as {{ dbt.type_bigint() }})) is null then 'Unknown'
        when (cast({{ dbt.datediff('cast(due_date as date)', kairos_as_of_date('Europe/Brussels'), 'day') }} as {{ dbt.type_bigint() }})) <= 0 then 'Not Due'
        when (cast({{ dbt.datediff('cast(due_date as date)', kairos_as_of_date('Europe/Brussels'), 'day') }} as {{ dbt.type_bigint() }})) between 1 and 30 then 'Overdue 1-30 Days'
        when (cast({{ dbt.datediff('cast(due_date as date)', kairos_as_of_date('Europe/Brussels'), 'day') }} as {{ dbt.type_bigint() }})) >= 31 then 'Overdue 31+ Days'
    end as ageing_bucket,
    case
        when (cast({{ dbt.datediff('cast(due_date as date)', kairos_as_of_date('Europe/Brussels'), 'day') }} as {{ dbt.type_bigint() }})) is null then 4
        when (cast({{ dbt.datediff('cast(due_date as date)', kairos_as_of_date('Europe/Brussels'), 'day') }} as {{ dbt.type_bigint() }})) <= 0 then 1
        when (cast({{ dbt.datediff('cast(due_date as date)', kairos_as_of_date('Europe/Brussels'), 'day') }} as {{ dbt.type_bigint() }})) between 1 and 30 then 2
        when (cast({{ dbt.datediff('cast(due_date as date)', kairos_as_of_date('Europe/Brussels'), 'day') }} as {{ dbt.type_bigint() }})) >= 31 then 3
    end as ageing_bucket_order
from silver_source
