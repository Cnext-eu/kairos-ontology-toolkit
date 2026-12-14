### Added
- **As-of columns: ageing, days past and due status computed in Gold (DD-269, #1266).** A
  domain's Gold extension can declare `kairos-ext:AsOfDays` (whole days `since` or `until` a
  date column, optionally only on rows whose text column holds given values) and
  `kairos-ext:AsOfBucket` (ordered `"<label>=<low>..<high>"` ranges with an empty label). The
  Gold SQL computes them against `kairos_as_of_date` in the calendar's zone, the day
  `dim_date.day_offset` counts from, so these columns no longer have to be computed in an
  authored model and carried through Silver. A bucket label sorts by a hidden `<name>_order`
  column in the semantic model, and the dbt build tests that every row holds one of its
  labels. Products select them like any other column. The compile refuses them on an
  incremental table, without a calendar profile, on a column that is not a date, and when the
  ranges leave a day without a label. A hub that authors none gets the same output. How-to:
  "Handle dates and time".
