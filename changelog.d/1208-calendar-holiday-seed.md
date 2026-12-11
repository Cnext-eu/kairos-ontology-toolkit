### Added
- **`dim_date.is_holiday` can be filled from a hub seed.** The generated calendar could never
  mark a holiday: a `holidaySource` starting `none-` rendered false on every day and any other
  value rendered null. A calendar profile may now declare `kairos-ext:holidaySource
  "seed:<name>"`, naming a hub dbt seed with a `holiday_date` column; `is_holiday` is then true
  on every listed date and false on every other day, on Fabric and Databricks. The seed's dates
  are made distinct first, so a date listed twice cannot duplicate a calendar row. A name dbt
  cannot `ref()` fails normalization with `calendar.invalid-holiday-source`. Existing values
  keep their meaning, so a hub sees no change until it declares a seed; re-emit Gold after
  adding one. (#1208)
