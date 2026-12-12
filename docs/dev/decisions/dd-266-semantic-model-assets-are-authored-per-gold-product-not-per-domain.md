# DD-266: Semantic-model assets are authored per Gold product, not per domain

**Status:** Accepted
**Date:** 2026-12-11
**Affects:** authored inputs (`model/extensions/<domain>-gold-ext.ttl`, new
`model/products/<product>.ttl`), the compiler's Gold binding
(`core/projections/dbt/policy_bind.py`, `policy_normalize.py`, `core/compiler/kernel.py`), Gold
shaping and rendering (`gold_shape.py`, `gold_specs.py`, `gold_render.py`, `dbt/render.py`),
`compile`, `emit-gold`, `harvest-gold`, `import-tmdl` (`core/gold_harvest.py`), insights
(`core/insights.py`), the practices catalogue (`practices/semantic-model/rules.yaml`,
`gold_shape_checks.py`), `scaffold/kairos-ext.ttl` and its SHACL shapes, the
`gold-ext.ttl.template`, a new product file template, `kairos.yaml.template`, the
`kairos-design-gold` skill and the Gold how-tos. Amends
[DD-112](dd-112-gold-product-profiles-and-explicit-dimensional-design.md),
[DD-113](dd-113-governed-semantic-model-lifecycle.md),
[DD-222](dd-222-gold-product-scope-is-a-bus-matrix-concern-declared-in-kairosyaml.md),
[DD-228](dd-228-a-domain-may-be-declared-shared-and-is-then-read-by-several-products-rather-than-built-by.md),
[DD-262](dd-262-report-parameters-and-calculation-groups-are-authored-in-the-hub.md) and
[DD-263](dd-263-dynamic-row-level-security-is-generated-from-entitlement-tables-in-an-optional-module.md) §2a.
**Issue:** #1211 (supersedes #1210)
**Implementation:** stacked PRs. The product files and the refusal (§2, §3, §5, §6) ship
first; selection (§4), the removal of the deferral and skip machinery (§8) and the guide
(§10) follow. The guard is `tests/scenarios/semantic-model-hub` with
`tests/test_semantic_model_baseline.py` (#1212): its committed `expected/` did not change when
the hub was migrated. `tests/test_gold_product_model_files.py` covers the refusals.

### Context

A measure exists only inside a semantic model: its result depends on that model's
relationships, which of them are active, its calendar and its row-level security. Yet a measure
is authored one level higher, in `<domain>-gold-ext.ttl`, and every product that lists the
domain gets it. The same holds for calendar roles, primary, excluded and cross-filtered
relationships, hidden columns, perspectives, parameters, calculation groups and practice
exceptions (DD-112, DD-113, DD-238, DD-240, DD-262).

Since products span domains (DD-222) and share them (DD-228), that placement costs three things.

- **A product cannot differ from another on the same domains.** It cannot leave out the cost
  and margin columns and measures that an internal product needs and an external audience must
  not see. DD-263 tells authors to "publish a separate Gold product" for that, which a shared
  domain does not allow.
- **A measure that reads two domains has no home.** It is refused today: the domain compile
  fails with `measure.unresolved-dax-table-reference` on any DAX that names another domain's
  table (found building the #1212 baseline hub, whose README records it).
- **The compiler works around the placement.** A domain compile cannot check a reference to
  another domain's table, so it defers it (`deferred_references`, #763, #1003, #1012). A
  product that lacks a table a shared domain refers to skips the reference
  (`outside_references`, `_without_omitted`, #1092, #1193), and a hub-wide pass then decides
  whether any product applied it (#1168). Each fix was right for its issue. Together they are
  the cost of authoring a product's assets in a file that does not know the product.

DD-263 met the same problem for security and moved the policy to `model/security/<product>.ttl`
because "a hub with three products sharing most domains could not author a policy all of them
accept". This decision does the same for the rest of the semantic model.

### Decision

**1. Data in the domain, the semantic model in the product.**

| Layer | Authored in | Owns | Emits |
|---|---|---|---|
| Domain Gold (data) | `model/extensions/<domain>-gold-ext.ttl` | `goldSchema`, `goldProductProfile`, `namingConvention`; tables with role, name, source, grain, fact type, exposure, version binding, bridge and incremental settings; `goldExcludeColumn`; `calendarProfile` and the `CalendarProfile` resource except its roles | Gold dbt models, `dim_date` |
| Product (semantic model) | `model/products/<product>.ttl` | the selection (§4); `measure` and `Measure` resources; `rolePlayingDate`; `goldHideColumn`; `goldPrimaryRelationship`, `goldExcludeRelationship`, `goldRelationshipCrossFilter`; `perspective`; `parameter` and `Parameter` resources; `calculationGroup` and its resources; `bpaIgnoreRule`, `practiceException` | TMDL and the product report |
| Product security (unchanged) | `model/security/<product>.ttl` | the policy (DD-263, DD-265) | the role |

**2. Same vocabulary, same grammar, new file.** No moved term is renamed or reshaped.
Product-level values sit on the product file's own `owl:Ontology` resource, as they sat on the
domain's. `perspective` stays on the class IRI it describes. `rolePlayingDate` stays on the
`CalendarProfile` IRI the domain declares. Migrating is moving Turtle triples, not rewriting
them, and that is what makes a byte-identical result checkable.

**3. One self-contained file per product.** The semantic model is a boundary of isolation, and
its file is too. The product is named by the file: `model/products/<product>.ttl` for a product
declared in `kairos.yaml`, or `<domain>.ttl` for a domain that stands alone as its own product
(DD-222). A file naming no product fails with `gold.unknown-product-file`. A product with no
file has no model assets: every table and column of its domains, no measures, no calendar
roles. A product file imports nothing and is never imported: a product's assets are exactly
what its one file says, and no other product's file can change them. Each file is read on its
own, never merged with another product's, so the same `Measure` IRI may appear in two product
files with different values and stay two measures. A tool that reads every product file (SHACL
validation, inspection) reads them one at a time.

**4. Selection is an allow-list in the product file.** Two new terms, in the grammar of
`goldExcludeColumn`:

- `kairos-ext:goldSelectTable "fact_invoice"` and
- `kairos-ext:goldSelectColumn "fact_invoice.amount"`.

The product takes the tables named by either term. When neither term is present it takes every
table of its domains. Within a selected table it takes the columns `goldSelectColumn` names, or
every column when none is named for that table. The table's own key and the key columns of
every kept relationship come along, hidden. A relationship is kept only when both of its tables
are selected, and a foreign key to a table the selection left out is not reported as
unresolved. `dim_date` is selectable like any table and is kept when a calendar role is.

The selection changes the semantic model only. Gold dbt models, the physical tables and the
other products are unchanged. An allow-list is chosen over an exclusion list because a column
added to the domain later must not reach an external product unseen.

**5. Every reference must resolve in the product.** A measure, calendar role, relationship
choice, parameter item, calculation-item dependency or practice exception that names a table,
column or measure the product does not hold fails with the term's existing code. Nothing is
deferred or skipped, because the author of the product file knows what the product holds. A
measure may read any table the product holds, whichever domain owns it.

**6. Refusing the old form.** A domain Gold extension that carries a moved term fails `compile`
and `emit-gold` with `gold.model-asset-in-domain-extension`. The message names the term, the
file to move it to and the migration guide. There is no transition mode, as for
`security.policy-in-domain-extension` in DD-263.

**7. Answers to the issue's open questions.**

- **Calendar.** The `CalendarProfile` stays with the domain that declares it: its bounds,
  fiscal and week pattern, locale, holidays, time zone, closure policy and approval define the
  `dim_date` data, which the Gold dbt layer builds once. Its IRI is unchanged, so the dbt
  metadata that names it is unchanged. Roles move entirely to the product, and there is no
  domain default: a product's semantic model has exactly the date roles its file authors. A product without roles keeps no `dim_date` relationship, which
  `semantic-model.every-fact-has-a-date` reports.
- **Selection syntax.** Turtle in the product file (§4), not `kairos.yaml`. One reviewed file
  holds everything about one model. `kairos.yaml` keeps the delivery decision of which domains
  a product reads (DD-222).
- **Measure lifecycle (DD-113).** Lifecycle, owner, tests and evidence are recorded per
  product, on the `Measure` in that product's file. A measure's result depends on the model it
  runs in, so evidence gathered against one model does not approve the same DAX in another.
  Two products holding a measure with the same `measureId` hold two governed measures that
  share a name, each approved on its own. `gold_status.measures` moves from the domain compile
  to the product report, which lists the lifecycle of every measure the product holds. Within
  one product a `measureId` stays unique: its one file fails with `measure.duplicate-id`.
- **A listed domain that contributes no table** fails with `gold.product-domain-unused`. The
  domain belongs in a different product or out of this one's `kairos.yaml` entry. A domain
  whose only selected table is `dim_date` counts as used.

**8. What goes.** A domain compile no longer shapes model assets: `deferred_references` and its
printing, `outside_references` and `references_outside_product`, `_without_omitted`, the
hub-wide "no product applied this reference" pass (#1092, #1168, #1193), and their tests. The
`references_outside_product` and `deferred_references` keys leave the product report.

**9. Row-level security** is checked on the tables the product holds after selection, as today
(DD-263, DD-265). Leaving out the dimension a grant filters fails closed: the grant's target
names no table of the product (`security.unknown-target-column`), and a fact no kept route
reaches is `security.uncovered-table`. The `security_lookup_*` copies are built whatever the
selection.

**10. Migration is by hand, following a guide.** The toolkit ships no migration code. A how-to,
`docs/guide/how-to/migrate-semantic-model-assets-to-products.md`, mirrored in
`scaffold/docs/how-to/`, gives:

- the table in §1, term by term, with a before and after;
- the mechanical recipe: each product gets `model/products/<product>.ttl`, into which the moved
  terms of every domain it reads are copied verbatim, so a shared domain's terms are copied
  into each product that reads it;
- what to do with each entry a product report lists under `references_outside_product` before
  the upgrade: copy it only into the files of the products that hold the table;
- verification: emit every product before and after and compare the `.SemanticModel` folders,
  which must be identical;
- a refusal-code-to-action table;
- how to narrow a product afterwards.

`tests/scenarios/semantic-model-hub` is migrated by exactly that recipe, and its committed
baseline must not change.

### Consequences

- A shared domain's model assets are duplicated: a measure on `party` appears once in each
  product file that reads `party`. The copies may drift. Where they differ on purpose, that is
  the point of this decision. Where they drift by accident, nothing in this decision detects it
  (see the business KPI below).
- Two products on one shared domain can differ. An external product selects away cost columns
  and authors its own measures, and an internal one keeps them, with no extra domain and no
  extra Gold table. Two products may read one domain only when it is declared in
  `gold.shared_domains` (DD-228), so the fact domain of such a pair is declared shared too.
  The product DDL then says "Shared fact owned by domain ..." where it said "Conformed
  dimension" of every shared table.
- A measure that reads two domains is authorable in the product that holds both.
- The product's model assets are no longer checked by a single-domain `compile <domain>
  --check`. They are checked by the product stage that already exists: `compile --all --check`
  and `compile` naming every member domain, both of which shape each product whose domains all
  compiled, and by `emit-gold`. A domain compile that names only its own domain no longer warns
  about references it cannot see. Where `compile` notes a product that does not shape as a
  warning, a product that has a product file fails the run instead: its model is checked
  nowhere else.
- A column left out of a semantic model is still in the Gold table, and a workspace Viewer
  reads it over the SQL endpoint until the model reads through a fixed-identity connection
  (#1200 part C). The how-to and the `kairos-design-gold` skill say so: selection is
  discoverability, not security, like a perspective (DD-113).
- Authored reports (DD-253) bind to their model by name. A report field the model no longer
  holds is not detected by this change (follow-up issue).
- Every hub with Gold measures must migrate in the release that ships this. That release is
  marked breaking in its notes, which link the guide, and the refusal message names the guide.
- Recorded as amendments in their own files: DD-112 (the dimensional profile's semantic-model
  terms are authored per product); DD-113 (measures and calendar roles per product; lifecycle
  and evidence per product); DD-222 (the #1003/#1012 deferral and #1193 skip amendments are
  withdrawn); DD-228 (a shared domain shares data only; its model assets are copied into each
  product that reads it); DD-262 (report objects are authored in the product file, and nothing
  is deferred); DD-263 §2a ("publish a separate Gold product" becomes "select it out of the
  product, mindful of the SQL endpoint").
- Rejected: **a transition mode** that reads both places. Two sources for one measure have no
  defensible precedence, and a hub that never migrates keeps every workaround §8 removes.
- Rejected: **products override domain defaults.** It keeps the deferral and skip machinery,
  and "which file defined this measure" stays a question for every reader.
- Rejected: **selection in `kairos.yaml`.** It splits one model's definition across two files
  with two review paths.
- Rejected: **an exclusion list** (`goldOmitColumn`). It is safe only for the columns that exist
  when it is written (§4).
- Rejected: **shared product files** (`model/products/shared/*.ttl`, imported whole by several
  products, as the issue proposed). A shared file is a domain extension under another name:
  it carries relationship choices, calendar roles and practice exceptions that belong to one
  model, and fails in every importing product that lacks a table it names, so the author splits
  it anyway. Sharing a measure's DAX does not share its meaning, which depends on the model,
  and one approval could not cover several models. Its only lasting benefit, a shorter
  migration, ends with the migration. If duplication hurts, a shared definition can be added
  later without breaking any product file; removing shared files once shipped would be a
  second breaking change.
- Rejected: **migration code.** The recipe is mechanical, but where each skipped reference
  belongs is an authoring judgement, and a tool that guessed it would hide that judgement.

### Later: a business KPI as the shared definition

What two products legitimately share is the business meaning of a measure, not its DAX: what is
counted, in what unit, under which rules, owned by whom. A later decision may add a **business
KPI** concept to the ontology, authored with the domain's business vocabulary. A KPI holds the
business definition and is the one shared resource. Each product's `Measure` declares that it
realizes the KPI and keeps its own DAX, its own approval and its own evidence. That gives the
reuse the shared files promised without crossing the model boundary. It would also give a
check of accidental drift (measures realizing one KPI with diverging definitions) and a home
for the business definitions that insights (DD-223) and the business validation document
already cite. It is additive: no product file written under this decision would change.

## Amendment (#1230): a migration command

§10 rejected migration code because placing a skipped reference looked like an authoring
judgement. A migration of a real hub (17 domains, 5 products, about 3,000 moved triples) with
5.38.0rc1 showed it is not one. Where each value belongs is already recorded: the previous
toolkit's product report lists the values each product skipped, and the judgement was made
when the value was authored. The manual recipe also had a gap. Toolkits before this decision
skipped a `goldExcludeRelationship` naming a table outside the product without listing it under
`references_outside_product`, so following §10 exactly copied such values into products that
fail on them. Two did.

`kairos-ontology migrate-product-files` (`core/projections/dbt/product_migration.py`) now does
the recipe: dry run by default, `--write` to apply. It:

- copies every domain's moved terms into the file of each product that reads it, as §10 says;
- leaves a value out of a product when that product's report shows it never applied it: listed
  under `references_outside_product`, or a `goldExcludeRelationship` absent from
  `excluded_relationships`. It names each value it leaves out. A product without a report gets
  every value and is named, so `compile --all --check` then reports any that does not apply;
- removes the moved triples from the domain extensions;
- reads and writes with rdflib, so a rewritten extension keeps its triples, not its comments
  (amended after 5.38.0rc2: it now writes from the authored text, so comments move with their
  values, and falls back to rdflib only for a file it cannot keep; see the changelog);
- refuses to overwrite an existing product file.

The guide documents the command first and keeps the manual recipe, with the exclusion case
added to step 3.4. Unchanged: there is still no transition mode, and the command runs once per
hub.

A product shape error found by `compile --all --check` is now reported under its own code. When
the product requires security, `security.coverage-unchecked` is added beside it instead of
wrapping it, so a stale relationship value no longer reads as a security problem.
