### Performance
- **The generated dbt package checks nulls in one query per model (DD-271).** A Silver or
  Gold model's `not_null` column tests are now one `kairos_not_null_columns` test, which
  counts the nulls of every listed column in a single query. dbt ran one warehouse query per
  column before, and on a wide Fabric table each took 30 to 42 seconds. A failure returns one
  row with the number of nulls per column. A `not_null` with its own config keeps its own test.
- **A Gold table no longer repeats the Silver tests of the columns it passes through.** When a
  Gold table is rebuilt from its Silver model on every run, a column it selects unchanged keeps
  the Silver model's `not_null` and `unique` guarantees, so the Gold test is left out. An
  incremental Gold table, a derived column, and a source model outside the package keep their
  tests.

### Added
- **Hand-authored models can use `kairos_not_null_columns` too.** The compiler reads it as
  declaring its columns not null, exactly like a `not_null` on each column.
  `validate-dbt-contracts` warns (`dbt-contract.not-null-per-column`) on a contracted model with
  two or more `not_null` column tests and shows the test to write instead.

### Changed
- **The emitted Silver and Gold YAML changes for every hub.** Run
  `kairos-ontology compile --all --emit --confirm-emit` after upgrading, or the drift gate
  fails. `compile --explain` now reports a binding's `not-null` check as
  `kairos_not_null_columns`.
