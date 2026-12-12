### Added

- **`dim_date.day_offset` and one as-of date per build (DD-268).** `day_offset` counts days
  from the day the dbt run started, in the calendar's time zone, so "last 7 days" and
  "overdue" filters agree across every model of a build. The new macro
  `kairos_as_of_date('<zone>')` gives that date to an authored model. `validate-dbt-contracts`
  warns `dbt-contract.clock-read` on `getdate()`, `current_date`, `kairos_current_date()` and
  similar in authored models.

### Changed

- **The calendar's time zone must be an IANA name** (`calendar.invalid-time-zone` fails the
  compile otherwise). The toolkit now depends on `tzdata` so the check works on Windows.
- **`dim_date` is rebuilt with different values every day**, because `day_offset` is relative
  to the build.
