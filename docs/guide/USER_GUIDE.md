# Kairos Ontology Toolkit v5 — User Guide

V5 turns reviewed ontology and source contracts into one immutable `CompilePlan`, then
checks, explains, or emits that plan. It is deliberately stateless and has no v4
compatibility or migration path.

## 1. Install or create a hub

Python 3.12+, Git, and [uv](https://docs.astral.sh/uv/) are required.

```bash
uv sync
uv run kairos-ontology init --company-domain example.org --domain customer
```

Use synthetic organization and person data in examples and tests. Never commit credentials,
raw personal data, or proprietary samples.

## 2. Author only canonical inputs

```text
ontology-hub/
├── kairos.yaml
├── catalog-v001.xml
├── model/
│   ├── ontologies/<domain>.ttl
│   ├── shapes/                              # optional
│   ├── extensions/                          # optional: <domain>-gold-ext.ttl,
│   │                                        #   ddd-contexts-ext.ttl, <domain>-ddd-ext.ttl
│   ├── products/<product>.ttl               # optional: a data product's semantic model
│   └── security/<product>.ttl               # optional: a data product's row-level security
├── integration/
│   ├── sources/<source>/*.ttl
│   ├── bindings/*.binding.yaml
│   ├── discovery/                           # confirmed context; class-dispositions.yaml
│   ├── transforms/dbt/models/               # optional SQL/YAML
│   └── transforms/dbt/seeds/                # optional static reference CSV
└── output/                                  # generated
```

The authored authorities are:

- canonical domain and reference semantics in OWL/Turtle;
- source relations and columns in source-vocabulary Turtle;
- exactly one closed `EntityBinding` per source relation or contracted dbt model;
- ordinary contracted dbt SQL and model YAML only for relational logic outside the closed
  scalar-expression grammar;
- optional dbt seed CSVs for small, static, hand-maintained reference data that belongs in
  version control rather than a warehouse source, organised by who edits them
  (`seeds/reference/`, `extensions/`, `crosswalks/`, `hub-lists/`, DD-260), with an optional
  sibling `<name>.yml` for column docs; and
- optional Gold and MDM policy TTL; and
- the optional DDD architecture layer — one hub-wide `model/extensions/ddd-contexts-ext.ttl`
  (bounded contexts, context map) and one `model/extensions/<domain>-ddd-ext.ttl` per domain
  (context membership, aggregates, invariants, language) — plus the class ledger
  `integration/discovery/class-dispositions.yaml` recording why a class is deliberately not
  bound. Documentation only: the compiler never opens a DDD file, so the ontology may run
  ahead of the sources without changing Silver. `project --target ddd` renders it as context
  diagrams, `ubiquitous-language.ttl` and `concept-guide.md` under
  `ontology-hub-publish/architecture/ddd/`.

The binding owns source-to-canonical execution. Unknown YAML fields, duplicate keys,
unresolved terms, unsupported expressions, and incomplete runtime policies fail closed.
Multi-source entities use separate bindings joined by one explicit conformance contract.

V5 does not author claims, preparation/Silver extension policy, lifecycle/readiness state,
transformation evidence registries, release baselines, or generated output.

### Read the ontology through the CLI

A domain `.ttl` carries only its own triples; the parents, inherited properties and
inverse relations live in the modules it `owl:imports`. Inspect meaning with
`kairos-ontology show-class-inventory --domain <domain>`,
`list-class-properties <IRI> --domain <domain>` and `explain-term <IRI> --domain <domain>`,
which resolve that closure; never read the file as text to answer a semantic question
(DD-103). The same holds for an AI agent working in the hub: it is told to run those
commands, and on Claude Code a read of a domain `.ttl` is followed by a note naming what the
file does not contain (DD-245). `kairos-ontology mcp install` also registers the hub's MCP
server for Claude Code and Copilot, so the commands become tools; it is opt-in (DD-264),
because every IDE session then keeps a server running from the hub's environment.

## 3. Configure the adapter

`ontology-hub/kairos.yaml` is the authority:

```yaml
version: 5
name: sample-ontology-hub
adapter: fabric-warehouse
```

Set it at scaffold time so you never have to remember to:

```powershell
kairos-ontology init --adapter databricks --company-domain acme.com
```

| Adapter | Engine | SQL dialect | dbt adapter |
|---|---|---|---|
| `fabric-warehouse` | Microsoft Fabric Warehouse | T-SQL | `dbt-fabric` |
| `databricks` | Azure Databricks | Spark SQL | `dbt-databricks` |

The id names the **engine**, not the vendor, because that is what decides the SQL. Fabric
Lakehouse is Spark SQL rather than T-SQL, so `fabric-lakehouse` is recognised and
rejected rather than compiled as Fabric Warehouse — there is no Spark SQL profile for it
yet, and emitting T-SQL would produce a project that compiles cleanly and fails on its
first warehouse run. Any other value is rejected too; nothing is ever silently mapped to
another dialect, and there is no default (DD-215).

> **`adapter: fabric` still works** and resolves to `fabric-warehouse`, with a warning.
> Adopting the canonical id changes the hub's provenance hash, so the first compile after
> you change it will report drift until you re-emit — the same re-emit a toolkit upgrade
> already asks for.

The adapter also decides the SQL the compiler emits, and the SQL you may hand-write in
`integration/transforms/dbt/`. The dialects are not interchangeable: on
`fabric-warehouse` a `bit` column needs `where flag = 1`, while on `databricks` the same
column needs a bare `where flag` and rejects `= 1`. Write for the target the hub declares
rather than trying to satisfy both; if some logic genuinely must serve both, express it in
the binding, which the compiler renders per adapter.

On `databricks`, the Gold Power BI semantic model is generated as `directQuery` over a
Databricks SQL warehouse, so it needs connection coordinates the ontology cannot supply.
Declare them per environment — one released semantic model is promoted across
environments:

```yaml
adapter: databricks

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

The projected TMDL partitions carry the `default_environment` values, and the projector
emits a fabric-cicd `parameter.yml` beside them whose `find_replace` entries rewrite those
two values for the environment being deployed to (`FabricWorkspace(environment=...)` in
`.github/workflows/deploy-powerbi-semantic-model.yml`). `parameter.yml` must stay at the
root of the directory fabric-cicd is pointed at.

`default_environment` may be omitted only when a single environment is declared. A
malformed block fails closed with `gold.databricks-connection-invalid`. Fabric Direct Lake
uses the sibling `gold.direct_lake_connection` block instead, declaring a `workspace_id` and
`item_id` per environment. `item_id` is the Fabric Warehouse dbt writes Gold into: the model
reads its `gold_*` Delta tables through OneLake (DD-239); `lakehouse_id` is a deprecated
alias. A Direct Lake model binds through a named expression that embeds those GUIDs. Both
modes emit a root `parameter.yml` so fabric-cicd can rewrite the environment-specific values
at deploy time. Environment keys are case-insensitive and normalised to lowercase.

Both blocks are optional (DD-255). A hub that declares neither holds no environment IDs at
all: the TMDL carries an unresolved placeholder, `parameter.yml` declares no environment,
and the dataplatform's deploy fills in the one it deploys to from its committed dbt target
(`apply-gold-connection --from-dbt-target`), failing closed when nothing does. Declare a
block only when the hub itself must open the model against a real workspace, for example
for local development.

### Data products span domains

Gold has two parts. A domain builds its **Gold tables** — the star-schema facts, dimensions,
bridges and calendar — from `model/extensions/<domain>-gold-ext.ttl` (skill
`kairos-design-gold`). A **data product** is one Power BI semantic model over those tables
(skill `kairos-design-data-product`), and a data product follows a business process rather than
an ontology domain: a fact from one domain joined to conformed dimensions from several
others. Declare it in `kairos.yaml`:

```yaml
gold:
  products:
    - name: bookings-overview        # lower-case, digits, hyphens: used in file paths
      display_name: Bookings Overview # optional; names the item in the Fabric workspace
      domains: [booking, party, reference-data]
```

`emit-gold bookings-overview` compiles each listed domain — Silver compilation stays per
domain — and shapes them into one model, so a cross-domain foreign key resolves instead of
leaving a dead surrogate-key column. Every participating domain authors its own
`<domain>-gold-ext.ttl` for the data it owns: its Gold tables and, in exactly one domain, the
calendar profile. A domain belongs to at most one product unless it is listed under
`gold.shared_domains`.

The semantic model is the product's: its measures, date roles, hidden columns, relationship
choices, perspectives, parameters, calculation groups, practice exceptions and selection are
authored in one self-contained file, `model/products/<product>.ttl` (DD-266). A hub authored
before that follows
[Migrate semantic-model assets to data products](how-to/migrate-semantic-model-assets-to-products.md).
Row-level security is generated from grant tables and authored in
`model/security/<product>.ttl`: see [Secure a data product](how-to/secure-a-data-product.md).

Without a `products` block nothing changes: each Gold-configured domain is its own product
under its own name, with the paths a hub already has.

A cross-domain relationship reaches the compiler only through a DD-138 `externalReference`
in the child's EntityBinding. After emitting, read the unresolved-relationship warning: it
lists foreign keys whose join column is emitted but whose target table is not in the
product.

### The hub governs the model; the report belongs downstream

The hub emits the semantic model and a **stub** report item. Real report design — pages,
visuals, bookmarks, theme — belongs to the BI engineer, who builds it as a separate Fabric
item with its own name, bound to the deployed model. The generated `<Product>.Report` is
republished on every hub release, so edits to it are lost.

Edits made to the *model* in Power BI Desktop or Fabric come back through
`kairos-ontology harvest-gold <product> --from <exported model>`, which diffs the edited
model against the hub and writes a review document plus a ready-to-paste Turtle snippet
under `model/planning/gold-harvest/`, to merge into `model/products/<product>.ttl`. It
applies nothing: authored inputs are never rewritten behind the author's back. See
[Design a data product](how-to/design-a-data-product.md).

## 4. Compile

Each invocation resolves its inputs afresh and builds one immutable, graph-free
`CompilePlan`.

```bash
# Write-free validation
uv run kairos-ontology compile customer --check

# Write-free normalized plan inspection
uv run kairos-ontology compile customer --explain
uv run kairos-ontology compile customer --explain --format json

# Deterministic, atomic output to the fixed publish location
uv run kairos-ontology compile customer --emit --confirm-emit
```

The three modes are mutually exclusive. `--check` and `--explain` do not modify the hub.
`--emit` renders only safe entities to the fixed
`ontology-hub-publish/medallion/dbt` location, owns only manifest-listed paths there,
removes stale owned files, and preserves unrelated files. It also keeps a run log under
the repository root's `.kairos/logs/` and names it as its last line; `kairos-ontology logs show` reads it back.
Check success means the
static compile contract passed; it is not deployment, runtime validation, or release
certification.

Gold and MDM are optional consumers of the same `CompilePlan`; they do not re-resolve
ontology, binding, or source authority.

## 5. Complex relational transformations

Keep joins, windows, rankings, aggregation, JSON expansion, fallback logic, and grain
changes in ordinary dbt SQL with authoritative model-contract YAML. Reference both paths
from `source.dbtModel` in one binding. Do not embed raw SQL in binding expressions or
introduce a second Kairos evidence/readiness authority.

## 6. Consume generated artifacts

Publish emitted artifacts at an immutable Git revision or versioned artifact location.
Downstream dataplatforms pin the artifact, run `dbt deps`, `dbt parse`, `dbt build`, and
`dbt test`, and use package-qualified `ref()`. Runtime connection, adapter, and data-test
failures belong to the dataplatform; compiler diagnostics belong to the hub.

See [CompilePlan consumption](CONSUMING_COMPILE_PLAN.md).

## 7. Toolkit updates

```bash
# Refresh managed files
uv run kairos-ontology update

# Preview managed-file drift
uv run kairos-ontology update --check

# Upgrade through the configured stable/preview channel
uv run kairos-ontology update --upgrade

# Reversibly test an unreleased immutable commit
uv run kairos-ontology update --test-ref <branch-or-sha>
uv run kairos-ontology update --restore
```

`--test-ref` resolves a branch or SHA to an immutable commit, saves the exact prior
dependency source, and refreshes managed files. `--restore` restores that source.
Neither operation publishes a tag, package, release asset, or GA release.

## 8. V4 cutover

There is no compatibility flag, dual authoring, automated upgrade, or v4-to-v5 migration
command. Rebuild the hub with the lean v5 scaffold and port only canonical semantics,
source vocabularies, binding intent, ordinary contracted dbt, and current optional
Gold/MDM policy. Historical design decisions remain available for provenance but are not
active guidance.

For step-by-step recipes for individual tasks, see the [how-to guides](how-to/README.md). For the exact supported command list, see [CLI reference](CLI_REFERENCE.md). For the
normative compiler contract, see
[DD-133](https://github.com/Cnext-eu/kairos-ontology-toolkit/blob/main/docs/dev/dd-133-v5-entity-binding-compile.md).
