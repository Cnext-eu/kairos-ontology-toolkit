### Added
- **One set of grant tables can serve several data products (#1305, DD-274).** When each
  grant row names the data product it is for, declare that column on the grant table with
  `kairos-ext:grantConditionColumn "data_product_code"` and the value on each product's policy
  with `kairos-ext:grantConditionValue "sales-360"`. The product then reads only its own
  rows: a grant written for another product, or a row with a blank, grants nothing. Before,
  two products that linked the same table each read the other's grants. Several values are
  allowed, for a product that also reads rows written for every product. The policies keep
  sharing one `GrantTable`. A policy that links such a table and declares no value fails with
  `security.invalid-grant-condition`. A grant table of the policy without the column is read
  whole and gets the warning `security.grant-table-unscoped`. The generated dbt tests judge
  the product's rows only, and the new `kairos_condition_value_present` test warns when the
  table holds no row for the policy's values, which is usually a misspelled value. This is
  scope per data product, not per report: scope per report is still not generated. A policy
  that does not use the terms gets identical output. See "One set of grant tables for
  several data products" in `secure-a-data-product.md`.

### Documentation
- **A guide to designing row-level security before writing a policy (#1305).**
  `design-row-level-security.md` covers what comes first: the level security works at (the
  data product, never a report), describing access as personas, choosing between one list
  per dimension and a grant table, what to ask of the access application, what cannot be
  offered, fact rows the filter does not reach, moving from a legacy security model, and
  what no generated test checks.
