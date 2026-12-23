---
name: kairos-develop-dbt-transformation
description: >
  Interactive v5 workflow for ordinary dbt SQL and properties YAML when an
  EntityBinding needs a contracted relational or grain-changing source model.
---
<!-- kairos-ontology-toolkit:managed v2.35.0 -->

# Develop a Contracted dbt Transformation

Use this skill only when a direct relation plus closed scalar binding expressions
cannot express the required result. The outputs are ordinary dbt SQL and
properties YAML under `integration/transforms/dbt/models/`, plus — when the logic
needs small static reference data — a seed CSV under
`integration/transforms/dbt/seeds/`.

## Design fleet mode (DD-088)

Default is interactive. Confirm source relations, business meaning, output grain,
key columns, relational logic, fallback behavior, output columns/types, adapter
scope, tests, and the exact patch before writing.

An explicit AI-approved override applies only to this skill invocation and is
never inherited. Record rationale, confidence, and evidence for every AI-approved
checkpoint. Stop for ambiguity, low confidence, policy-sensitive choices,
destructive changes, or proprietary/PII risk.


## Model naming and layering

Use these conventions for hand-authored contracted transforms:

- Single-source model: `int_<source>__<entity>`, for example
  `int_qlik__transport_routes`.
- Multi-source survivorship model: `int_merged__<entity>`.
- Multi-source layering is three layers, and the boundaries are rules, not
  suggestions:
  - `stg_<source>__<entity>` must be a 1:1 clean and cast of one source table,
    with no joins.
  - `int_<source>__<entity>` holds that source's joins, filters, rankings and
    code mapping.
  - `int_merged__<entity>` must only combine `int_<source>__` models (union and
    survivorship) and must never call `source()`.
  `validate-dbt-contracts` warns on `dbt-contract.merge-model-reads-source` and
  `dbt-contract.staging-model-joins`. To migrate an existing merge model, move
  each source's `source()` reads and rules into its own `int_<source>__` model,
  `ref()` those from the merge model, and compare Silver row counts and keys
  before and after.
  Prefer the toolkit macros `kairos_clean_sentinel`, `kairos_normalize_key`,
  `kairos_survivor`, and `kairos_source_system_label` for portable cleanup,
  key normalization, deterministic survivor ranking, and source labels.
- Never read the clock (`getdate()`, `current_date`, `kairos_current_date()`):
  ageing such as "days overdue" changes daily without a source change, so it
  belongs in Gold from `dim_date.day_offset`, not in a model that feeds Silver.
  Where a model needs today, use `kairos_as_of_date('<calendar time zone>')`.
  `validate-dbt-contracts` warns `dbt-contract.clock-read`. For date arithmetic
  use dbt's `dbt.datediff`/`dbt.dateadd`/`dbt.date_trunc`, which are portable
  between Fabric and Databricks (`docs/toolkit/how-to/handle-dates-and-time.md`).

`stg_*` is internal to a hand-authored contracted transform and does not
contradict the generated-Silver "no staging layer" rule. The EntityBinding
references the final `int_*` model via `source.dbtModel`. The layer boundaries
are linted as warnings by `validate-dbt-contracts` (#949), so an existing hub can
migrate model by model.

**`scaffold-staging` generates this layering (issue #399).**
`kairos-ontology scaffold-staging --entity <entity> --domain <domain> --source
<system>.<table> --source <system>.<table> [...]` writes, per `--source`, one
`int_<source>__<entity>.sql` passthrough (where that source's joins, filters and
rules go, #949) over one `stg_<source>__<entity>.sql`, each with properties YAML
(the stage reusing the same
per-table staging SELECT `scaffold-binding`'s passthrough archetype already
generates, each independently contracted with `config.contract.enforced: true`
and no `meta.kairos` — a stage is never itself a bindable virtual source) plus
one `int_merged__<entity>.sql` + properties YAML with the full `meta.kairos`
block. The merged model reads only the `int_<source>__` models, unions only the
columns common to every source, and leaves `<CONFIRM_NATURAL_KEY_COLUMN>`/`<CONFIRM_PRIORITY_COLUMN>`
sentinels for `kairos_survivor` (irreducible modeling judgment, not something a
scaffold can infer); its YAML leaves `<CONFIRM_TARGET_CLASS>`/
`<CONFIRM_VIRTUAL_SOURCE_IRI>`/`<CONFIRM_GRAIN_KEY_COLUMN>`/
`<CONFIRM_SUPPORTED_ADAPTER>` sentinels, so `compile --check` rejects the
contract until a human confirms them — the same sentinel-skeleton philosophy
`scaffold-binding` already uses for grain and identity. Prefer this over
hand-authoring the layering from scratch; only fall back to the plain SQL
pattern above for the attribute-level outer-join strategy, which the scaffold
does not attempt to generate (it always starts from the survivorship shape).

### Two reconciliation strategies for `int_merged__<entity>`

Sources feeding a merged model either compete for the same attributes or
complement each other. Pick the strategy that matches the actual relationship
between the sources, not the pattern that happens to be more familiar:

- **Survivorship (competing sources).** Two or more sources supply the same
  attributes for overlapping keys and only one row per key may win. Union the
  per-source `int_<source>__*` models, rank with `kairos_survivor` over a mandatory total
  order (`priority_column` plus deterministic tiebreaks), and keep the rank-1
  row per natural key. This is the existing pattern the toolkit macros above
  already support.

- **Attribute-level outer join (complementary sources).** Two or more sources
  supply *different*, non-overlapping attributes at the same key grain — for
  example one source has commercial/order attributes and another has
  operational/routing attributes for the same order key. No row is discarded;
  instead `full outer join` the sources on the shared natural key, select each
  source's own non-overlapping columns directly (or `coalesce` any columns
  that legitimately exist on both sides), and add an explicit boolean
  presence flag per source (for example `in_<source_a>`, `in_<source_b>`) so
  downstream consumers can tell which source(s) contributed to each row and
  scope reports accordingly:

  ```sql
  select
      coalesce(a.order_id, b.order_id) as order_id,
      a.commercial_terms,
      b.route_code,
      a.order_id is not null as in_source_a,
      b.order_id is not null as in_source_b
  from {{ ref('int_source_a__orders') }} as a
  full outer join {{ ref('int_source_b__orders') }} as b
      on a.order_id = b.order_id
  ```

  A dedicated merge macro is optional; prefer authoring the plain SQL pattern
  above unless the same shape repeats across several models.

Both strategies still author a single contracted `int_merged__<entity>` model
with one output grain and one properties YAML — the choice only changes the
SQL between the `int_<source>__*` union and the final select.

## Seeds for static reference data (issue #586)

Some contracted logic needs a lookup table that has no upstream system: ISO
country codes, currency lists, a hand-curated status or code mapping. Author
these as a dbt **seed** instead of inventing a source vocabulary for data nobody
extracts:

```text
integration/transforms/dbt/seeds/<kind>/<name>.csv   # the data
integration/transforms/dbt/seeds/<kind>/<name>.yml   # optional column docs
```

`<kind>` says who edits the seed (DD-260): `reference/` for lists `export-reference-list`
generates (never edited), `extensions/` for `<list>_local` rows and hub-owned attributes,
`crosswalks/` for `<source>_<list>_map` code maps, and `hub-lists/` for the hub's own code
lists. After moving seeds between folders, run `compile --all --emit --confirm-emit`, which
retires the old published paths for every domain at once.

Author a seed when the data is **small, static, hand-maintained, and belongs in
version control** — a maintainer edits it in a pull request, not a pipeline. If
the data comes out of a real system, or changes often enough that a human editing
CSV is the wrong loop, it is a source, not a seed: import it and bind it normally.

**Code-list seeds (DD-257).**
- **A list the reference models ship as individuals** (UNECE, ISO 3166):
  generate the seed with `kairos-ontology export-reference-list <class>
  --domain <domain>`. Never copy members out of the `.ttl`.
  - The seed is keyed on `(code_list, code)`, with the upstream IRI as a column.
  - Each row also carries `list_version`, `list_source`, `deprecated` and one
    column per datatype property of the members (ISO 4217: `numeric_code`,
    `minor_unit`, ...) (DD-258). Bind those columns; never type a snapshot date
    or a shipped attribute into SQL or a sibling seed. Name the columns in a
    `_local` union: an upgrade can add a fact column.
  - Its generated docs describe every column and type it as text.
  - Never edit the generated seed. After a reference-models upgrade, run
    `export-reference-list --all`, which regenerates every generated seed from
    the class and domain its docs record. `pr-validate` runs `--all --check`
    and fails on a stale seed.
  - A new seed goes to `seeds/reference/` (DD-260); an existing one is
    regenerated in whatever folder it is in.
- **Seed folders by kind:** `reference/` (generated), `extensions/`,
  `crosswalks/`, `hub-lists/`. dbt names a seed by its file name, so a folder
  never changes a `ref()`; never prefix names by kind, and never give two seeds
  one name (`dbt-contract.seed-duplicate-name`).
- **Local extension rows** go in a `<list>_local` seed, not into the
  ontology. The model unions them in with an `origin` column. Their codes come
  from the standard's user-assigned range when it has one; the binding's
  `unique` check catches a later release that reuses one.
- **Hub-owned attributes** go in a sibling seed joined on the code.
- **Crosswalks** (`<source>_<list>_map`) are left-joined, and the codes they leave
  unmapped on purpose are named in their docs.
  - In the seed docs, put a dbt `relationships` test on the target column
    pointing at the list as Silver sees it, the model that unions the shipped
    seed with its `_local` extension
    (`to: "ref('int_reference__<list>')"`, `field: code`).
  - `validate-dbt-contracts` reads that model through its seeds and rejects a
    code the list lacks (`dbt-contract.crosswalk-unknown-code`). A test on the
    generated seed that maps to a local code warns
    (`dbt-contract.crosswalk-targets-shipped-only`): dbt would fail it.
  - An empty cell means unmapped on purpose.
- **Never inner-join a fact or master model to a reference list.** An unknown
  code then drops the row.

Worked examples: the how-to `use-reference-data.md`.

Rules that matter while authoring:

- **The file stem is the dbt resource name**, whatever the folder.
  `seeds/hub-lists/event_category.csv` is reached by `{{ ref('event_category') }}` from
  any authored model — a seed is a `ref()`
  target exactly like a model is, and needs no `source()` declaration.
- **The stem must not collide with any model stem**, authored or generated. dbt
  resolves `ref()` in one resource namespace; a collision is a hard failure in the
  compiler, in the bundle, and in `validate-dbt-contracts`
  (`dbt-contract.seed-model-collision`). Rename one of the two.
- **The CSV must be UTF-8 with a non-empty header row.** A cp1252 export from
  Excel fails the compile as an unresolved dependency.
- **The sibling YAML is dbt's plain `seeds:` properties form and must not carry
  `meta.kairos`.** A seed is not a bindable virtual source, so it declares no
  output contract — the CSV owns the resource name and the YAML only describes it:

  ```yaml
  version: 2
  seeds:
    - name: country_codes
      description: ISO 3166-1 alpha-2 reference list.
      columns:
        - name: alpha_2
          description: Two-letter country code.
  ```

A seed reached by a selected model's `ref()` closure joins the `CompilePlan` as a
leaf and is emitted under `seeds/` alongside its properties YAML, so the generated
project stays self-contained. Seeds are never text-scanned for `ref()`/`source()`.

**On an existing hub, create the directory first.** `update` does not backfill hub
directories — only `init`/`new-repo` create them. Run
`mkdir integration/transforms/dbt/seeds` before authoring the first seed; this is
expected behavior, not a bug.

## Alternative entry path: author outside the hub, then promote (issue #634)

Steps 1-6 below assume authoring directly inside the ontology hub. An engineer who
prefers to iterate in their own dataplatform repo instead may develop and test the
`int_merged__<entity>`/`int_<source>__<entity>` model there as an ordinary local dbt
model -- same naming convention, same `contract: {enforced: true}`, same `meta.kairos`
block, validated with plain `dbt build`/`dbt test` against seed data, with zero hub
involvement during active development. Once the model is stable, run:

```powershell
uv run kairos-ontology promote-transform <path-to-model.sql> --domain <domain>
```

from inside the dataplatform repo (or pass `--hub-root` explicitly). This copies
(never moves -- the dataplatform-authored SQL and properties YAML are left untouched
at promotion time) the model's SQL and just its own properties-YAML entry into
`integration/transforms/dbt/models/intermediate/<domain>/` in the hub, then runs the
same offline `validate-dbt-contracts` check step 6 below documents. A validation
failure rolls back (deletes both just-written files) so an invalid model is never left
in the hub tree. Pass `--dry-run` to preview the destination paths first, and
`--force` to overwrite an already-promoted copy.

**Required cleanup once the promotion ships (issue #673):** the local copy staying
untouched is only true up to promotion. Once the hub compiles and emits with this
model wired into an EntityBinding, and this dataplatform repo runs `dbt deps` again,
the installed `kairos_medallion_project` package now contains the same model name --
and this repo's own still-present local copy collides with it (`dbt parse` fails with
"two resources with identical database representations"). Delete (or otherwise exclude
from this project) the local SQL/properties files once the promoted model has reached
a hub release and been reinstalled via `dbt deps`. `promote-transform`'s own CLI output
prints this reminder at promotion time.

`promote-transform` only replaces steps 1-6's *authoring location* -- it does not wire
the EntityBinding or record a Decision Log entry. Steps 7 and 8 below (the Decision Log
entry for an `int_merged__` model, and returning to kairos-design-mapping to wire
`source.dbtModel`) are still required either way, whichever entry path was used.

## Workflow

1. Read the target ontology through `list-class-properties <IRI> --domain <domain>`
   (never the `.ttl` as text: a `.ttl` carries only its own triples; the parents, inherited properties and inverse relations live in the modules it `owl:imports`, and only the CLI resolves that closure, DD-103), then the source vocabulary,
   PII-safe samples, current binding, and existing dbt project files.
2. Confirm one output row grain and its physical key columns.
3. Present the proposed `source()`/`ref()` graph, relational operations, null and
   error behavior, deterministic ordering, and adapter assumptions. Obtain the
   active mode's checkpoint decision.
4. Author SQL with `source()` and `ref()`; do not hard-code physical relation names.

   **Write for the hub's declared target, and check which one it is first.** dbt does
   not abstract SQL dialects: your model body is passed to the engine verbatim, so
   `dbt parse` and `dbt compile` will not catch a dialect error. Read `adapter:` from
   `ontology-hub/kairos.yaml` before writing SQL.

   `fabric-warehouse` (T-SQL) rules that differ from Postgres/Snowflake/Databricks,
   which is where most SQL habits come from:

   - **A `bit` column is not a condition.** `where is_debtor` is invalid; write
     `where is_debtor = 1`. Same in `case when`, and in any `and`/`or`/`not` operand.
     This is a real reported production failure, not a hypothetical. Note that `= 1`
     also excludes NULL, which is usually what a flag column means.
   - **A condition is not a value.** `select (x is null) as flag` is invalid; write
     `select case when x is null then 1 else 0 end as flag`.
   - `LEN`, not `LENGTH`. `ROUND` requires two arguments. `GETDATE()`, not `NOW()`.
   - Prefer dbt's cross-database macros over raw functions where one exists --
     `{{ dbt.length(...) }}`, `{{ dbt.dateadd(...) }}`, `{{ dbt.safe_cast(...) }}`.
     They are the one portability surface someone else maintains per adapter.

   `databricks` (Spark SQL) accepts a bare boolean column as a condition, and rejects
   `boolean = 1`. The two targets' correct spellings are mutually exclusive, so do not
   try to write one file that satisfies both -- write for the declared target. If a
   model genuinely needs to serve two targets, that is the signal to move the logic
   into the binding, which the compiler renders per adapter.

   Fabric Lakehouse is not a supported target: it is Spark SQL and the compiler has
   no profile for it (DD-215).
5. Author `version: 2` properties YAML with `config.contract.enforced: true`, every
   output column name/type, focused dbt tests, and `meta.kairos` containing grain,
   `grain_key`, target class, `virtual_source_iri`, and supported adapters. The
   legacy-named IRI identifies the contracted model output only; do not generate a
   separate virtual-source artifact or registry.

   Tests on a `stg_`/`int_` model in the closure go in that model's own properties
   file, which is published whole with the closure. A singular test under `tests/`
   is published only when every `ref()` it makes is published. Otherwise
   `compile --check` warns `dbt-source.test-not-published` (DD-261).
   A `ref()` in a properties test (a `relationships` `to:`) publishes its model
   or seed with the closure; one that names nothing authored or generated
   warns `dbt-source.properties-ref-unresolved`, because dbt would disable it.

   **`fabric-warehouse` adapter caveat:** when `supported_adapters` includes `fabric-warehouse` and
   `config.contract.enforced: true`, `dbt-fabric`'s materialization macro rejects the
   model if it detects a "nested CTE" — but its detector just counts literal
   occurrences of the substring `"with "` (case-insensitive) across the *entire*
   compiled SQL text, including `--` comments, not an actual parse of `WITH` clauses.
   A model with zero real CTEs can still fail to build if its own comments happen to
   use the word "with" twice. Keep that substring to at most one occurrence anywhere
   in the model file — SQL and comments alike — when targeting Fabric. This is
   upstream `dbt-fabric` behavior, not a real SQL constraint.
6. Validate the contract you just authored, **before** binding it:

   ```powershell
   $env:KAIROS_SKILL_CONTEXT = "1"
   uv run kairos-ontology validate-dbt-contracts --format json
   ```

   This is offline (no dbt install, no adapter, no warehouse) and checks the whole
   hand-authored tree at once: `meta.kairos` completeness, `grain_key` against the
   declared output columns, `config.contract.enforced`, that `target_class` resolves
   to a real class in the hub's import closure, that `virtual_source_iri` is unique
   hub-wide, and that no `<CONFIRM_...>` sentinel is left unreplaced. It also warns
   when a `stg_*` model declares a `meta.kairos` block or an `int_*` model lacks one.
   It is seed-aware too (issue #586): a seeds-only transforms tree is linted rather
   than reported as having no transforms, seed docs naming no authored CSV
   (`dbt-contract.seed-docs-unmatched`) and unreadable or header-less CSVs
   (`dbt-contract.seed-unreadable`) are warnings, and a seed/model name collision
   (`dbt-contract.seed-model-collision`) is an error because dbt cannot parse it.
   Before issue #504 none of this was checkable until a binding existed and
   `compile --check` ran for its domain — which is one step too late to be useful here.

   Then validate with the dbt commands already configured by the project. Fix parse,
   contract, compile, and focused test failures before handoff.
7. When the model authored in this pass is an `int_merged__<entity>`
   (survivorship or attribute-level outer-join) model, persist a Decision Log
   entry with `kairos-ontology decision new`, not ad hoc markdown, capturing
   the grain, the natural key, which reconciliation strategy was chosen and
   why, and any sample-evidence/row-count reconciliation performed.
8. Return to **kairos-design-mapping**. Set `source.dbtModel.name`, `sqlPath`, and
   `contractPath`; make binding grain and source key exactly match the contracted
   `grain_key`, and make `target.class` resolve to the same IRI as the contract's
   `meta.kairos.target_class`. All three are compiler-enforced (issue #503):
   `dbt-source.grain-mismatch`, `dbt-source.identity-mismatch`, and
   `dbt-source.target-mismatch` respectively — "make them match" is no longer an
   unchecked manual step.
9. Run the stateless binding feedback loop:

   ```powershell
   $env:KAIROS_SKILL_CONTEXT = "1"
   uv run kairos-ontology compile <domain> --check --format text
   uv run kairos-ontology compile <domain> --explain --format text
   ```

The dbt output contract is physical source authority. It does not define canonical
ontology meaning, and this skill does not emit generated Kairos artifacts.
