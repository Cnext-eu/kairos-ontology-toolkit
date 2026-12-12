### Fixed
- **Time Intelligence is applied before an authored calculation group (#1175, DD-268).** The
  generated group had precedence 0, below every authored group. A date-basis group that
  replaced the calendar filter therefore ran first, and `PY`, `PM` and the other
  prior-period items returned the current period. Time Intelligence now takes the precedence
  one above the highest authored group. **Upgrade note:** a product with its own calculation
  group gets different, correct prior-period numbers; check one combination by hand.

### Added
- **`PQ` (previous quarter) in the Time Intelligence group (#1176).** Appended, so no existing
  ordinal moves.
- **`calendar.fiscal-year-not-applied` (warning, practice
  `semantic-model.fiscal-year-not-applied`).** A calendar profile whose fiscal year does not
  start in January is reported: `dim_date` and the Time Intelligence group follow the
  calendar year.
