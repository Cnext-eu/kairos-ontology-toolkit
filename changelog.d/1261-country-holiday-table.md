### Added
- **A country holiday table beside a country-neutral `dim_date` (#1261).** `dim_date.is_holiday`
  marks one locality for every product, which does not fit a hub that spans countries. A
  calendar profile can now name `kairos-ext:holidayTableSource "seed:<name>"`: the hub seed
  (`country_code`, `holiday_date`, `holiday_name`, `source`) is published as
  `gold_shared.dim_public_holiday` in every product with the calendar, without relationships, and
  a business-day measure picks the country, for example as `NETWORKDAYS`' holiday table. A
  measure may name its columns as dependencies. The compile fails when the seed is missing or
  lacks a column (`calendar.holiday-table-seed-columns`); the build fails on a duplicate
  (country, day), a code that is not two letters, and a country without a holiday in a calendar
  year, because that year would count every day as a working day. Another country is more rows.
  Independent of `holidaySource`, so a hub can use either or both.

### Fixed
- **A seed only the calendar reads is published (#1261).** Seeds reached only the generated
  project through a binding's `ref()` closure, so the seed of `holidaySource "seed:<name>"` was
  not emitted and `dim_date`'s `ref()` to it failed `dbt parse` downstream. The seeds a calendar
  profile names, and their properties files, are now planned and published with the domain, and
  join its provenance, so a seed edit is caught by the drift check.
