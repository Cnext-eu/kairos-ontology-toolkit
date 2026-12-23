# DD-272: Silver and Gold schemas are named by layer and domain

**Status:** Accepted
**Date:** 2026-12-23
**Affects:** `core/compiler/adapter.py` (`ResolutionContext.schema_name`, the model path),
`core/compiler/kernel.py` (`_silver_schema`), `templates/dbt/dbt_project.yml.jinja2`,
`core/projections/dbt/gold_shape.py` (`_check_schema_names`), `scaffold/kairos-ext.ttl`,
`scaffold/ontology-hub/model/extensions/gold-ext.ttl.template`.
**Issue:** #1267

### Context

In v5 every canonical Silver model was emitted with `schema='silver'`. The compiler never
read `kairos-ext:silverSchema`; only the retired v4 projector did, so a hub could not give
one domain's Silver a schema of its own. Fabric Warehouse grants `SELECT` per schema, and
Power BI row-level security does not protect the SQL endpoint, so with all of Silver in one
schema a hub could not keep a sensitive domain (cost and margin) from readers of the others.

The emitted `dbt_project.yml` also declared `+schema: 'silver_<domain>'` and
`+schema: 'gold_<domain>'` per domain. Every model sets its schema in its own `config()`,
which wins over folder config, so those lines never applied. They used the raw domain name
(`silver_data-quality`), a delimited identifier in T-SQL, and they were the first place a
reader looked for the schema layout. The scaffolded `goldSchema "gold_{domain}"` had the same
hyphen problem.

### Decision

1. **Silver's schema is the domain's `kairos-ext:silverSchema`, default `silver`.** It is
   read from the domain's `owl:Ontology` in the import closure and carried by
   `ResolutionContext.schema_name` into every Silver model of the domain: entities, source
   branches, unions, lineage and reconciliation models, their constraints and the DDL. The
   default stays `silver`: a hub that sets nothing emits what it did.
2. **The folder is the layer, not the schema.** Model files stay under
   `models/silver/<domain>/` whatever the schema. Deriving the path from the schema would
   move every file of a domain that sets one and break the folder-level config and tags.
3. **A schema is a plain identifier.** A `silverSchema` with anything but letters, digits
   and underscores, or declared twice, fails with `silver.schema-invalid`, which suggests the
   underscored spelling. There was no v5 behaviour to keep. A `goldSchema` that is not plain
   warns with `gold.schema-not-portable` instead: hubs already build and grant such schemas,
   so refusing would break them.
4. **`dbt_project.yml` declares no model schema.** The per-domain `+schema` lines are gone;
   tags and materialization stay. The seeds' `+schema: 'reference'` stays: seeds have no
   config of their own, so it is the one that applies.
5. **Schemas are named by layer and domain, never by product or environment.** The scaffold
   writes `gold_{domain_snake}` and the docs say why: a product is a semantic model that reads
   tables and creates no schema, and the environment is the workspace.

### Consequences

- Every hub's emitted `dbt_project.yml` loses the dead `+schema` lines on its next emit. No
  table moves, because none of them applied.
- A domain that adds `silverSchema` moves its tables to the new schema on its next build. The
  old tables stay until dropped, and grants on the new schema are the hub's to make.
- Gold still reads Silver with `ref()`, so no Gold model changes when a Silver schema does.

**Rejected:** a `silver_<domain>` default, the v4 behaviour. It would move every hub's Silver
tables on upgrade, for an access split most hubs do not need. Rendering the `+schema` lines
from the resolved names: two places would state one fact, and the folder config would still
be overridden.
