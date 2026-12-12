### Added
- **`dim_date` has `month_start_date`, `iso_year` and two hierarchies (DD-268).**
  - `month_start_date` is the month as a date; `iso_year` is the ISO week-numbering year that
    pairs with `week_number` (2021-01-03 is in week 53 of 2020).
  - The semantic model's `dim_date` gets two hierarchies, **Calendar** (Year, Quarter, Month,
    Day) and **ISO Week** (ISO Year, Week, Date). Direct Lake creates no automatic date
    hierarchy, so a date field could not be drilled.
  - `dim_date` carries a known-dates test (`kairos_calendar_known_dates`, warning) that checks
    the generated columns in the hub's dbt build on dates that are easy to get wrong.

### Fixed
- **`month_name` and `weekday_name` no longer claim the calendar locale.** The warehouse names
  them in its own session language, English by default; the descriptions now say so.
