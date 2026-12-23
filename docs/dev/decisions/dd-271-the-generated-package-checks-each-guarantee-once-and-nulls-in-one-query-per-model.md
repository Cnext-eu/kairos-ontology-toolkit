# DD-271: The generated package checks each guarantee once, and nulls in one query per model

**Status:** Accepted
**Date:** 2026-12-23
**Affects:** `core/projections/dbt/null_tests.py` (new), `model_renderers._schema_context`,
`gold_render._schema_yaml` and `render_gold_dbt_artifacts`, `render.py`,
`templates/dbt/macros/kairos_null_tests.sql` (new), `core/dbt_contracts.py`,
`core/compiler/dbt_source.py`, `core/compiler/kernel.py` (explain), `core/dbt_contract_lint.py`.
**Issue:** #1275

### Context

On a 17-domain hub (485 models, 3,655 data tests, Fabric Warehouse) tests took 68% of a
selective build's thread time. `not_null` was 1,376 of the 2,322 tests that ran and 54% of the
test time; `unique` was 403 tests and 24%. One `not_null` on a wide table took 30 to 42 seconds.
Each one is a separate warehouse query, and the cost per query, not the column scanned,
dominates. The same column was also tested on the Silver model and again on the Gold table that
selects it unchanged.

The issue proposed emitting `not_null` as a column constraint on contracted tables, so the
warehouse rejects a null while it builds the table. That was checked against dbt-fabric 1.12.0,
the newest release, and its main branch, and does not hold:

- dbt-fabric 1.11.2 and later reload an existing table in place when its column definitions are
  unchanged (`get_table_refresh_plan`, `build_refresh_plan`). A nullable target column and a
  nullable query column count as unchanged, and the contract's `not_null` is not part of the
  comparison. A table built before the change keeps its nullable columns, `--full-refresh`
  included, and Fabric cannot add `NOT NULL` to an existing column.
- A dataplatform chooses its own dbt-fabric version, so the toolkit cannot rely on any one.

Dropping the test in favour of the constraint would therefore remove the only null check on
every existing Fabric hub, without any warning.

### Decision

1. **One null test per model.** A model's plain `not_null` column tests become one model-level
   `kairos_not_null_columns` test (`macros/kairos_null_tests.sql`). It computes the number of
   null rows of every listed column in one aggregate and fails with one row holding those
   counts. The counts are not a union of per-column selects, because an engine may inline a
   shared CTE once per reference and bring the scans back. An empty model passes. A `not_null`
   with a `config` (a severity, a `where`) keeps its own test, because one query cannot apply a
   config per column. This applies to Silver and Gold. The combining happens at render time:
   the specs keep the per-column test, which is what the Gold rule below reads.

2. **Gold does not repeat a Silver guarantee.** A Gold column that passes a Silver column
   through unchanged (no `expression`) is not tested again for `not_null` or `unique` when the
   Silver model already tests it, and:
   - the Gold model is a `table`, rebuilt from the Silver model on every run (an incremental
     table keeps rows from earlier runs, which the current Silver tests did not see);
   - the Silver model is emitted in the same package, so the same build runs its test;
   - for `unique` restricted to some Silver rows (an SCD2 key, unique among current rows), the
     Gold model keeps exactly those rows (`current_filter` equals the test's `where`).

   Selecting a subset of rows cannot introduce a null or a duplicate, so the Silver test covers
   the Gold column. Any other Gold test (`accepted_values`, the engine date range, a derived
   column) stays.

3. **The hand-authored layer may use the same test.** The compiler and the contract parser read
   a model-level `kairos_not_null_columns` as declaring its columns not null, exactly as a
   `not_null` on each column. Without that, moving the tests would make the Silver columns
   nullable and drop their checks. `validate-dbt-contracts` warns
   (`dbt-contract.not-null-per-column`) on a contracted model with two or more plain
   per-column `not_null` tests and shows the test to write instead. A warning, because the
   per-column form checks the same thing.

4. **`compile --explain` names the test that carries a binding's `not-null` check:**
   `kairos_not_null_columns`, not `not_null`.

### Consequences

- The emitted Silver and Gold YAML changes for every hub. The changes are test placement only.
  Run `compile --all --emit --confirm-emit` after upgrading, or the drift gate fails.
- A failure reports per-column null counts instead of failing rows. With `store_failures` the
  stored row shows which columns had nulls and how many.
- The saving depends on the warehouse's per-query cost. It was not measured on the hub that
  reported it; that measurement is owed.
- The `unique` tests stay one per column: uniqueness needs a grouping per column, so it cannot
  be combined the same way.

Rejected or deferred:

- **`not_null` as a column constraint.** Unsafe on dbt-fabric 1.11.2 and later, as above. If
  dbt-fabric compares the contract's nullability when it plans a reload, revisit it.
- **Tagging emitted tests by purpose** (`kairos_structural`, `kairos_quality`), proposal 3 of
  #1275. dbt tags add up down the folder tree, and a test does not inherit its model's tags.
  A folder tag on `gold` would also land on the date checks in `tests/gold/products`, so the
  two classes cannot be separated by folder; a tag on each test would add three YAML lines to
  each of thousands of tests. The tags only matter to a deploy that selects tests, which is
  the deploy refactor #1276 belongs to, so the taxonomy is decided there.
