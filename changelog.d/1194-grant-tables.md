### Added
- **Row-level security from a grant table: several grants per user that add up.** Entitlement
  tables are ANDed per dimension, so "road jobs of company BE, and rail jobs of company US"
  also showed rail jobs of BE and road jobs of US, and grants that leave different columns
  open showed everything. A policy can now link a `kairos-ext:GrantTable` with `grantTable`:
  the access application's table, one row per grant, one `grantDimension` per column. The
  semantic model carries it as a hidden table and the row filter keeps a row when any of the
  user's grants matches it on every dimension. Only a dimension's wildcard means "any"; a
  blank or null grants nothing, and `dbt build` warns about it. Every dimension is a column
  of one Gold table; a lookup is allowed only in a grant table with one dimension
  (`security.grant-lookup-with-other-dimensions` otherwise). A grant table can filter several
  Gold tables that carry the same columns, with one `grantTarget` per table. A grant table is ANDed with the policy's entitlement tables,
  a grant change is live, and a policy without a grant table emits what it emitted before.
  A grant table with one dimension is a plain list and keeps the set-based filter. New checks: `security.invalid-grant-table`, `security.grant-dimension-missing`,
  `security.grant-wildcard-missing`, `security.grant-dimension-table-mismatch`. A new test
  macro, `kairos_not_blank`, ships with the entitlement source. See "Several grants per user"
  in `docs/guide/how-to/secure-a-gold-product.md`. (Refs #1194)

### Decisions
- **DD-265: a grant table is evaluated in the row filter: OR across grants, AND inside
  one.** Amends DD-263. (Refs #1194)
