### Added

- **`dim_date.is_holiday` can be filled from a hub seed (#1208, DD-268).** A calendar profile
  may declare `kairos-ext:holidaySource "seed:<name>"` and `kairos-ext:holidayCalendarCode
  "<code>"`, naming a hub dbt seed with `calendar_code` and `holiday_date` columns; `is_holiday`
  is then true on every date the seed lists for that code and false on every other day, on
  Fabric and Databricks. One seed holds every locality's holidays, so a second country needs
  rows, not a new seed. The seed's dates are made distinct first, so a date listed twice
  cannot duplicate a calendar row.
- A seed the hub does not have fails the compile (`calendar.missing-holiday-seed`), and the
  build warns when the seed lists no date of the code in the calendar's last year
  (`kairos_holiday_seed_covers_calendar` on `dim_date`).
- New normalization errors: `calendar.invalid-holiday-source` (a name dbt cannot `ref()`),
  `calendar.missing-holiday-calendar-code`, `calendar.holiday-calendar-code-without-seed`
  and `calendar.invalid-holiday-calendar-code`.

Existing `holidaySource` values keep their meaning, so a hub sees no change until it declares
a seed; re-emit Gold after adding one.
