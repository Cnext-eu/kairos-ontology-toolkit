### Added
- **A domain can put its Silver models in a schema of its own (#1267, DD-272).** Every
  Silver model used to land in `silver`, and `kairos-ext:silverSchema` was ignored in v5, so
  SQL access could not be granted per domain (Power BI row-level security does not protect
  the SQL endpoint). `kairos-ext:silverSchema "silver_financial"` on the domain's
  `owl:Ontology` now sets the schema of all its Silver models, their constraints and DDL. The
  default stays `silver`, so a hub that sets nothing emits the same models. The files stay
  under `models/silver/<domain>/`. A value that is not a plain identifier fails with
  `silver.schema-invalid`.
- **A hyphenated `goldSchema` warns** (`gold.schema-not-portable`), because every query has
  to bracket it. The scaffolded Gold extension now writes `gold_<domain>` with underscores.
  Name schemas by layer and domain, never by data product (`compile-and-emit.md`).

### Changed
- **`dbt_project.yml` no longer declares per-domain `+schema` lines.** Each generated model
  sets its schema in its own `config()`, so `silver_<domain>` and `gold_<domain>` never
  applied, and their hyphenated spelling misled readers. Tags, materialization and the seeds'
  `reference` schema are unchanged. The next `compile --all --emit` rewrites the file; no
  table moves.
