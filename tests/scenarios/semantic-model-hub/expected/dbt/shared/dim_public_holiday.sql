{{ config(materialized='table', schema='gold_shared') }}

-- Public holidays per country (holidayTableSource). dim_date stays country-neutral;
-- a business-day measure picks the country from this table.
select
    cast(upper(trim(country_code)) as varchar(2)) as country_code,
    cast(holiday_date as date) as holiday_date,
    cast(holiday_name as varchar(200)) as holiday_name,
    cast(source as varchar(400)) as source
from {{ ref('country_holidays') }}
