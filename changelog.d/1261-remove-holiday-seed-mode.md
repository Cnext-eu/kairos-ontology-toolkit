### Removed
- **`holidaySource "seed:<name>"` and `holidayCalendarCode` are gone.** 5.38.0 let the calendar
  fill `dim_date.is_holiday` from a hub seed, but the generated project never included that
  seed, so `dbt parse` failed downstream; no hub used it. A holiday list is now hub reference
  data, bound like any other list, and a working-day measure picks the locality (DD-268 §6,
  how-to "Handle dates and time"). A `seed:` value now fails the compile with
  `calendar.holiday-seed-retired`, which names that route. `holidaySource` keeps its other
  values: `none-...` gives `is_holiday` false, anything else leaves it empty. The diagnostics
  `calendar.invalid-holiday-source`, `calendar.missing-holiday-calendar-code`,
  `calendar.holiday-calendar-code-without-seed`, `calendar.invalid-holiday-calendar-code` and
  `calendar.missing-holiday-seed` are retired.
