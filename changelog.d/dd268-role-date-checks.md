### Added
- **Calendar role dates are checked in the dbt build (DD-268).** Bad role dates used to
  surface only as rows missing from reports. Now:
  - Every business date and timestamp column of a domain Gold table gets the generic test
    `kairos_date_in_engine_range` (error): a value before 1899-12-30, which Power BI cannot
    represent, made every query on that column fail.
  - `compile --emit` writes two singular tests per calendar role of each product, under
    `tests/gold/products/<product>/` (warnings): values outside the calendar's range, and
    more than 10% of the rows without a date. A role on a timestamp is checked on its date
    key.
  - **Upgrade note:** a hub with a placeholder date such as `0001-01-01` in a business column
    now fails `dbt build` until the binding maps it to null.
