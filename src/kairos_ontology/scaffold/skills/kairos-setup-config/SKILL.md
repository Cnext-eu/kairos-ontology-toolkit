---
name: kairos-setup-config
description: Configure the stateless v5 ontology-hub layout and authored inputs.
---

# Hub Configuration

Use `kairos-ontology init` through this skill; do not hand-create toolkit-managed files.
Set `KAIROS_SKILL_CONTEXT=1` before CLI calls.

## V5 layout

```text
model/ontologies/<domain>.ttl
model/shapes/
integration/discovery/
integration/sources/<source>/
integration/bindings/<source>-to-<domain>.binding.yaml
integration/transforms/dbt/models/
kairos.yaml
../ontology-hub-publish/
```

`integration/bindings/` contains closed EntityBinding YAML and is the sole source-to-canonical
execution authority. Complex joins, windows, aggregations, JSON expansion, fallback logic, or grain
changes belong in ordinary contracted dbt SQL and properties YAML, then are referenced by
`source.dbtModel`. `../ontology-hub-publish/` (a sibling of the hub) is derived and safe to regenerate.

Configure namespace, catalog, adapter, and selected roots in `kairos.yaml`. Keep each domain in an
OWL ontology with labels/comments and explicit imports. Add optional SHACL in `model/shapes/`.
Validate ontology inputs, then run `compile --check` before emission.

## Row-level security switch (`gold.security`, DD-263)

Row-level security is optional. A hub enables it with `gold.security: required` in
`kairos.yaml`, or by adding any `model/extensions/*-security-ext.ttl`. From then on every Gold
product must declare a security policy (authored with `kairos-design-gold`) or record why it
needs none: `security: {required: false, reason: "..."}` on a product under `gold.products`,
or `kairos-ext:securityNotRequired "<reason>"` on one domain's ontology for an undeclared
product. A missing declaration fails `compile --check` and `emit-gold` with
`security.product-undeclared`. Ask who approved a waiver and put that in the reason; never
invent one.

## Target platform (`adapter:`)

This is the single most consequential line in `kairos.yaml`: it decides the SQL dialect the
compiler emits, and the dialect any hand-authored dbt model must be written in.

| Value | Engine | Dialect | dbt adapter |
|---|---|---|---|
| `fabric-warehouse` | Microsoft Fabric Warehouse | T-SQL | `dbt-fabric` |
| `databricks` | Azure Databricks | Spark SQL | `dbt-databricks` |

Prefer setting it at scaffold time — `kairos-ontology init --adapter <value>` — so a hub is never
born with the wrong one. There is **no default**: the compiler fails closed when `adapter:` is
absent or unsupported, so nothing is ever silently emitted as Fabric.

The id names the engine, not the vendor. `fabric-lakehouse` is recognised and **rejected**: it is
Spark SQL, there is no profile for it, and emitting T-SQL would compile cleanly and then fail on the
first warehouse run. `fabric` still resolves to `fabric-warehouse` with a deprecation warning
(DD-215).

Changing `adapter:` on an existing hub changes its provenance hash, so the next compile reports
drift until the hub re-emits. That is expected — tell the user before they change it, not after.

## Databricks Gold semantic-model connection

With `adapter: databricks`, the Gold Power BI semantic model is `directQuery` over a Databricks SQL
warehouse. Authoring cannot be inferred from the ontology, so declare it per environment in
`kairos.yaml`:

```yaml
gold:
  databricks_connection:
    default_environment: dev
    environments:
      dev:
        server_hostname: adb-1111111111111111.11.azuredatabricks.net
        http_path: /sql/1.0/warehouses/dev0000000000000
      prod:
        server_hostname: adb-2222222222222222.22.azuredatabricks.net
        http_path: /sql/1.0/warehouses/prod000000000000
```

The projected TMDL partitions carry the `default_environment` values, and a generated
fabric-cicd `parameter.yml` (at the root of the semantic-model package) rewrites them for the
environment being deployed to. `default_environment` may be omitted only with a single
environment. Environment keys are case-insensitive and normalised to lowercase (`dev`, `uat`,
`prod`), the spelling dbt targets and the deploy use.

`adapter: fabric-warehouse` (Direct Lake) takes the same shape under
`gold.direct_lake_connection`: per environment, the `workspace_id` and the `item_id` of the
Warehouse dbt writes Gold into, which the Direct Lake partition's OneLake URL embeds.

Both blocks are optional (DD-255). A hub that declares neither holds no environment IDs at
all: the TMDL carries an unresolved placeholder, `parameter.yml` declares no environment,
and the dataplatform's deploy fills in the one it deploys to from its committed dbt target
(`apply-gold-connection --from-dbt-target`), failing closed when nothing does. Declare a
block only when the hub itself must open the model against a real workspace, for example
for local development. Do not ask a user for workspace or item GUIDs to put here unless they want that;
the default is to leave both blocks out and let the dataplatform resolve them.

## Pin the accelerator (multi-pack hubs)

When the hub ships more than one reference-model accelerator pack,
`validate`, and `compile` cannot guess which pack to resolve inventories against and abort
with an `Accelerator selection is ambiguous` error. Pin the pack once in the hub
`pyproject.toml` (not `kairos.yaml`) so every command resolves it without a per-invocation
`--accelerator` flag:

```toml
[tool.kairos]
accelerator = "logistics"
```

An explicit `--accelerator <pack>` on any single command still overrides the pin. A hub with
exactly one installed pack needs neither the pin nor the flag.
