### Fixed
- **A calendar role on a timestamp now matches its day (#1109, DD-268).** A relationship
  matches on the exact value, so a role bound to a timestamp column joined it straight to the
  day-level `dim_date.full_date`, and every row with a time of day matched no date: it was
  missing from every date-filtered view, with no warning. Every business timestamp in a Gold
  table now gets a hidden `<column>_date` key beside it (the day the value was stored in), and
  a role on a timestamp relates through that key. The timestamp column is unchanged.
  - Authored DAX that relates the timestamp itself to `dim_date` (`USERELATIONSHIP`,
    `CROSSFILTER`, `TREATAS`) now fails the compile with `calendar.dax-names-timestamp-role`,
    naming the key to use. A `goldPrimaryRelationship` that names the timestamp keeps working.
  - A role on an audit timestamp such as `_loaded_at` fails with
    `calendar.timestamp-role-without-date-key`; a key whose name the table already uses fails
    with `gold.timestamp-date-key-collision`.
  - On a calendar outside UTC, a role on a timestamp is reported
    (`calendar.timestamp-day-is-stored-day`, practice
    `semantic-model.timestamp-role-is-the-stored-day`): the stored day is the calendar's day
    only for a source that stores local time.
  - New how-to: *Handle dates and time*.

### Changed
- **Incremental Gold models fail on a schema change** (`on_schema_change='fail'`). dbt's
  default kept an incremental table's old columns while the semantic model declared the new
  ones, and the Direct Lake refresh failed far from the cause. **Upgrade note:** after this
  release, run each incremental Gold fact that has a business timestamp once with
  `--full-refresh` so it receives its date keys.
