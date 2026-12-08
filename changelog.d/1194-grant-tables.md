### Changed (BREAKING)
- **Row-level security is authored as grant tables; entitlement tables are retired.** 5.36
  generated security from one entitlement table per dimension, each a list of keys per user,
  all ANDed. That loses which values go together: "road jobs of company BE, and rail jobs of
  company US" also showed rail jobs of BE and road jobs of US, and grants that leave different
  columns open showed everything. There is now one concept, the `kairos-ext:GrantTable`: one
  row per grant, one `grantDimension` per column. Inside a row every column must match; a
  user's rows add up; several grant tables on a policy are ANDed; only the wildcard means
  "any", and a blank grants nothing. An entitlement table is a grant table with one dimension,
  and keeps its set-based filter and its lookups. A grant change is live; nothing is built in
  dbt.

  **What to change in a hub that authored entitlement tables.** Its policy fails with
  `security.retired-term`, and the message shows the rewrite: `EntitlementTable` becomes
  `GrantTable`, linked with `grantTable`; `entitlementSchema`, `entitlementTableName` and
  `entitlementUserColumn` become `grantSchema`, `grantTableName` and `grantUserColumn`; the
  key column, its type and wildcard move into one `grantDimension` (`grantColumn`,
  `grantColumnType`, `grantWildcard`) together with `targetColumn` and any lookup. Put
  dimensions that go together in one grant table. In the dataplatform, rename the source
  binding from `<product>_entitlements` to `<product>_grants`; the warehouse tables do not
  change. See "Retired: entitlement tables" in `docs/guide/how-to/secure-a-gold-product.md`.

  **What else differs.** The hidden model tables are `grant_<name>`. The product report lists
  `grant_tables` with the filter form of each (`list` or `grants`). A blank value in a list is
  ignored; it used to match rows whose column is blank. Blank dimensions warn in `dbt build`
  (`kairos_not_blank`), they do not stop it. Codes: `security.grant-table-missing`,
  `security.invalid-grant-table`, `security.grant-dimension-missing`,
  `security.duplicate-grant-table`, `security.grant-name-collision`,
  `security.grant-wildcard-missing`, `security.grant-dimension-table-mismatch`,
  `security.grant-lookup-with-other-dimensions`; the `security.entitlement-*` and
  `security.invalid-entitlement-table` codes are gone.

  **Limits.** A grant with several conditions is matched on one row of one Gold table: every
  dimension is a column of that table, or of each table the grant table filters (one
  `grantTarget` per table). A lookup is allowed only in a grant table with one dimension.
  (Refs #1194)

### Decisions
- **DD-265: row-level security is generated from grant tables: OR across grants, AND inside
  one.** Replaces the entitlement-table parts of DD-263. (Refs #1194)
