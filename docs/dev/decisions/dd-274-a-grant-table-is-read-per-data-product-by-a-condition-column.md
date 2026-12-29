# DD-274: A grant table is read per data product by a condition column

**Status:** Accepted
**Date:** 2026-12-24
**Affects:** `scaffold/kairos-ext.ttl` (`grantConditionColumn`, `grantConditionValue`),
`scaffold/kairos-ext-shapes.shacl.ttl`, `core/projections/dbt/policy_specs.py`,
`gold_specs.py`, `gold_security/security_bind.py`, `security_normalize.py`,
`security_shape.py`, `security_render.py`, `security_coverage.py`, `security_sources.py`,
`templates/dbt/macros/kairos_security_tests.sql`. Extends
[DD-265](dd-265-row-level-security-is-generated-from-grant-tables-or-across-grants-and-inside-one.md).
**Issue:** #1305

### Context

An access portal writes one permission table per dimension (company, branch, client), for
every data product together. A hub has several data products, each a semantic model with its
own policy, and a user's access differs per product. The portal therefore names, on each
grant row, the product the row is for.

A `GrantTable` read every row of the signed-in user. Two products that linked the same table
each read the other's rows: a user open in one product was open in both. DD-265 left this
out on purpose ("needs its own decision").

The ways around it all cost something the model should not pay:

- **A warehouse view per product.** The grant tables are hidden Direct Lake tables. Direct
  Lake over a view falls back to DirectQuery, or fails when fallback is off.
- **One set of tables per product.** The portal writes N times the tables, and each new
  product needs new tables and a portal change.
- **The product as an extra dimension.** A dimension is matched with a column of a Gold
  table, and no Gold table has a column holding the product's name.
- **A dbt model per product.** Built and dropped in DD-265: a revocation would wait for the
  next build.

### Decision

**1. The scope is the data product, not the report.** A data product is one semantic model.
Inside it a user has one scope, whichever report they open. DD-265's "per-report scope is
not part of this" stands unchanged: scope per report is still not generated.

**2. The column is declared on the grant table, the value on the policy.**
`kairos-ext:grantConditionColumn` names the text column of a `GrantTable` that says which
product a row is for. `kairos-ext:grantConditionValue` on the `SecurityPolicy` names the
values its product reads; it may repeat. The column is a fact about the table and the value
a fact about the product. A `GrantTable` is a resource several policies link, so with the
value on the policy the table is still declared once.

**3. Only the product's rows are read, everywhere the user's rows are read.** The filter
`<column> IN { <values> }` is added to the user's rows in the list form, in the grants form,
in a lookup copy's filter, and in the grant table's own `tablePermission`. A row with
another value, or a blank, is not in the set and grants nothing: the form fails closed. The
hidden model table carries the column. Past the user's rows nothing changes: the test of a
target row is the one DD-265 generates.

**4. The value is always written.** It does not default to the product's name. With a
default, renaming a product would close it for every user without any change to the policy.
The convention is to write the product's name as the value, so a data product has one
identifier and no separate list of codes exists. A data product is one semantic model, so
this is also "one code per semantic model"; the code is not the model's display name.

**5. Column and value go together.** A policy that links a grant table with a condition
column and declares no value fails with `security.invalid-grant-condition`. It is never read
whole instead: that would be every other product's grants. A value on a policy none of whose
grant tables has the column fails with the same code.

**6. One value set per policy; each table names its own column.** A grant table of the
policy without a column is read whole, as before, because a table can be the same for every
product (a list of countries). It gets the warning `security.grant-table-unscoped`, and the
product report shows its `condition_column` as `null`, so a column forgotten on one table
does not widen it unnoticed.

**7. No wildcard in the condition column.** A product that also reads rows written for every
product names that value as a second `grantConditionValue`. A row then applies in the
products whose policies name its value and in no other, and which products those are is
read in the hub.

**8. The dbt tests judge the product's rows.** The generated tests of the grant source take
the condition as `where`, with both sides lowered: the semantic model compares text ignoring
case and a Fabric warehouse does not by default. The condition column gets warn-level
`not_null`, `kairos_not_blank` and `kairos_not_padded` on every row, and
`kairos_condition_value_present`, which reports a table holding no row for any of the
policy's values. `kairos_case_collision` reads Gold, not the grant table, and is unchanged.

**9. A policy without the terms emits what it did.** The role, the hidden tables, the dbt
source and the product report are byte-identical; the report gains `grant_condition_values`
and `condition_column` only when the policy declares a value.

### Consequences

- One set of portal tables serves every product. A new product needs a policy with its
  value, and no new table.
- Splitting one model into several products, so that scope differs between groups of
  reports, costs less on the grants side, because the tables are shared. Each product is
  still a model of its own to build, deploy and refresh. This decision does not propose
  that route.
- The portal must write the value the policy reads. A misspelled value closes the product
  for every user. `kairos_condition_value_present` reports it at `dbt build` only when no
  row holds any of the policy's values: with several values, one misspelled value goes
  unreported while another has rows.
- `security.duplicate-grant-table` stays a check inside one policy. One product cannot read
  one warehouse table under two different column sets.

### Rejected

- **The value on the `GrantTable`.** Each product would need its own `GrantTable` resource
  for the same warehouse table: N products with M lists become N times M near-identical
  declarations, and "grant tables are shared" would no longer hold.
- **The value defaulting to `securesProduct`.** See point 4.
- **A wildcard value in the data.** It brings back what DD-265 warns about: a user open in
  one place being open everywhere, decided by a row and not by the hub.
- **An error for a grant table without the column.** A table shared by every product on
  purpose would need a declaration to say so; the warning and the report cover the forgotten
  column at less cost to the author.
- **Scope by `CUSTOMDATA()`.** Rejected in DD-265 and for the same reason: the client
  supplies the value.

### Verification

Run on a dev Fabric workspace on 2026-12-29 (`product_grants_run.py`, #1305): two semantic
models, `sales` and `finance`, over one warehouse grant table, built with dbt-fabric 1.12 on
the generated code of 5.41.0rc1.

- All seven personas passed in both models. A row written for one product had no effect in
  the other, several values and case-insensitive matching worked, and a blank, null,
  leading-space or unknown value granted nothing.
- The hidden grant table showed each persona only their own rows for the model's product.
- Every partition was Direct Lake, with fallback turned off.
- `kairos_condition_value_present` passed in both builds. The warnings were the expected
  ones for the synthetic blank, null and padded rows and the case collisions.

The limits of the run: the maintainer impersonated the role over XMLA (`Roles=`, with
`--object-id session`), so no separate restricted account was used, and a value with a
trailing space was not among the rows.
