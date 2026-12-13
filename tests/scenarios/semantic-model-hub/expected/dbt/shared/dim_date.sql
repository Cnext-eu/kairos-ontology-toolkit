{{ config(materialized='table', schema='gold_shared') }}

-- Approved governed calendar; no date bounds are inferred.
with date_spine as (
    select dateadd(day, value, cast('2020-01-01' as date)) as date_day
    from generate_series(0, 4017)
)
select
    cast(convert(varchar(8), date_day, 112) as bigint) as date_key,
    cast(date_day as date) as full_date,
    datepart(year, date_day) as year_number,
    datepart(quarter, date_day) as quarter_number,
    datepart(month, date_day) as month_number,
    {{ kairos_month_name("date_day") }} as month_name,
    convert(varchar(7), date_day, 23) as year_month,
    cast({{ dbt.date_trunc('month', 'date_day') }} as date) as month_start_date,
    datepart(day, date_day) as day_of_month,
    (((datediff(day, cast('19000101' as date), date_day) % 7) + 7) % 7) + 1 as day_of_week,
    cast(datename(weekday, date_day) as varchar(30)) as weekday_name,
    datepart(iso_week, date_day) as week_number,
    cast(dateadd(day, -(((datediff(day, cast('19000101' as date), date_day) % 7) + 7) % 7), date_day) as date) as week_start_date,
    year(dateadd(day, 3 - (((datediff(day, cast('19000101' as date), date_day) % 7) + 7) % 7), date_day)) as iso_year,
    {{ dbt.datediff(kairos_as_of_date('Europe/Brussels'), 'date_day', 'day') }} as day_offset,
    1 as fiscal_year_start_month,
    'iso-8601-monday' as week_pattern,
    'en-BE' as calendar_locale,
    'Europe/Brussels' as calendar_time_zone,
    'finance-approved-period-status' as period_closure_policy,
    case when holiday.holiday_date is not null then cast(1 as bit) else cast(0 as bit) end as is_holiday
from date_spine
left join (
    select distinct cast(holiday_date as date) as holiday_date
    from {{ ref('public_holidays') }}
    where calendar_code = 'BE'
) as holiday
    on holiday.holiday_date = cast(date_day as date)
