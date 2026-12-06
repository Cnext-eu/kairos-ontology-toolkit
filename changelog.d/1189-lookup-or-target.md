### Added
- **A Gold security lookup target can test several columns, ORed.** An `EntitlementTarget`
  with a lookup may now list several `targetColumn` values on one table, like a direct target.
  The lookup's returned values are computed once, and a row is visible when any of the
  columns holds one of them. This covers an account manager who should see a job when the
  customer they manage is its local client **or** its controlling customer, without an extra
  dbt model and Gold bridge that pre-join staff to jobs. Before, such a target failed with
  `security.invalid-lookup: a lookup target has exactly one targetColumn`. Every target column
  must have the lookup return column's type (`security.key-type-mismatch`), and a protected
  dimension that filters such a table is refused, as for a direct OR target
  (`security.protected-dimension-conflict`). DD-263 is amended. (#1189)
