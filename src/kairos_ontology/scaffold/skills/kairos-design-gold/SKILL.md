---
name: kairos-design-gold
description: Design optional Gold products that consume the canonical v5 CompilePlan.
---

# Kairos Gold Product Design

Gold is an optional consumer of the immutable CompilePlan. It must not resolve source inputs,
rebuild Silver planning, or override EntityBinding grain, identity, load, field, or relationship
facts. The registered implemented profile is `dimensional-powerbi-v1`; unknown profiles fail.

## Design fleet mode (DD-088)

Default is interactive. A fleet override applies only to this skill invocation and is never
inherited. Record rationale, confidence, and references for every AI-approved choice. Stop for
ambiguous measures, security, PII, proprietary data, destructive choices, or low-confidence
business semantics.

## Insights before measures

- Start from the decision, not the data: "what will someone do differently after reading
  this?" A product whose measures nobody asked for is a data dump with a star schema.
- Read `integration/discovery/bi/*-report-usage.yaml` first when the client has a legacy
  estate. It ranks measures by how often a report actually *places* them on a visual and
  fields by how often they are sliced on, which is the demand signal a model inventory
  cannot give — most legacy models define far more measures than any report uses.
- Propose personas and insights into `integration/discovery/bi/insights.yaml` with
  `status: draft`, then confirm them with the human. Only `confirmed` insights are checked
  against the product. One insight is one persona's question, the KPI that answers it, and
  the measures and dimensions it needs:

  ```yaml
  schema_version: "1"
  personas:
    - id: ops-manager
      description: Runs the terminal day to day
  insights:
    - id: on-time-departures
      persona: ops-manager
      question: How many departures left on time this week, by terminal?
      kpi: On-time departure rate
      comparison: prior week          # a KPI alone is a number; against a comparison
      product: bookings-overview      # it is information
      measures: [On Time Rate]
      dimensions: [dim_terminal.terminal_name, dim_date.full_date]
      status: draft
  ```

- Author the measures a confirmed insight needs in the product file,
  `model/products/<product>.ttl`, then re-run `emit-gold`: it reports which confirmed insights the product cannot answer yet and
  writes `<product>-insight-brief.md` beside the semantic model.
- That brief plus [`report-design-inspiration.md`](report-design-inspiration.md) is the
  hand-off to whoever builds the report. The hub governs the model; page layout and visual
  design are theirs.
- `report-design-inspiration.md` is **inspiration, not a gate**: nothing in it is validated
  by the toolkit or blocks an emit. Use it to shape the conversation about what a page
  should say — start from the decision, one message per page, every number against a
  comparison — and drop anything that does not fit this client.
- BI evidence is demand, never business authority (DD-147). A measure on 40 legacy visuals
  proves someone needs that number, not that the number is currently right.

## Where the hub stops and the report begins

- The hub owns everything governed: tables, relationships, measures, report parameters and
  calculation groups, calendar, security, column visibility and descriptions. It also emits `<Product>.Report`, which is
  **intentionally blank** (DD-236): one empty page so the project opens. The report
  deliverable is `<product>-insight-brief.md`.
- The BI engineer owns look and feel: pages, visuals, bookmarks, theme, and the report's
  own layout. Build that as a **separate Fabric item with its own name**, bound to the
  deployed model — the generated stub is republished on every hub release, so edits to it
  are lost.
- If a report needs something the model lacks, that is a hub change. Author it, or run
  `harvest-gold` to turn what was built in Desktop into a reviewable proposal. Working
  around the model in the report layer is how one governed measure acquires three competing
  definitions.

## Harvest Desktop and Fabric edits

- Desktop is a proposal tool; the hub stays the source of truth (DD-206 §8). Never tell a
  BI engineer to stop editing, and never hand-edit the emitted TMDL: run
  `kairos-ontology harvest-gold <product> --from <exported model>` after they have worked.
- `--from` takes a PBIP export folder, a `<Name>.SemanticModel` folder, or its
  `definition/` folder. Power BI Desktop writes one with **Save as PBIP**. A Direct Lake
  model cannot be saved as a PBIP from Desktop — export it through Fabric git integration
  instead.
- It writes `model/planning/gold-harvest/<product>.md` (what changed, including what
  cannot be harvested) and `<product>-proposal.ttl` (the changes that have authoring
  vocabulary). **It applies nothing.** Review the proposal, paste what you agree with into
  `model/products/<product>.ttl`, and re-emit.
- Harvested measures arrive at DD-113 lifecycle `provisional` with the author's own `///`
  description as the starting `measureDefinition`, and a guessed `measureDataType` marked
  `CHECK`. Confirm both before promoting the measure.
- A column un-hidden in Desktop is *not* proposed as an annotation. The hub hides by Silver
  column role (DD-221), so a report author needing one visible is a signal that the role is
  wrong or the column is really business data — that is a conversation, not an annotation.
- A renamed column is reported and never patched: the hub names columns after the Silver
  identifier, and every authored DAX expression and `measureColumnDependency` references
  that name.

## Authored Gold contract

- Declare the Gold profile and schema explicitly.
- Decide the product's scope before its tables (DD-222). A product follows a business
  process, not a domain: a fact from one domain with conformed dimensions from others.
  Declare it in `kairos.yaml` under `gold.products` with a `name` and its `domains`, and
  emit it with `emit-gold <product>`. Each participating domain still authors its own
  `<domain>-gold-ext.ttl` for the tables it owns, and each may appear in only one product
  unless it is listed under `gold.shared_domains` (DD-228). A hub that declares no product
  keeps one product per Gold-configured domain.
- **Data in the domain, the semantic model in the product (DD-266).** A domain's
  `<domain>-gold-ext.ttl` holds its data: tables, roles, sources, grain, incremental policy,
  `goldExcludeColumn` and the calendar profile. Everything about the model is authored in one
  self-contained file per product, `model/products/<product>.ttl` (`<domain>.ttl` for a
  domain standing alone): measures, `rolePlayingDate` (on the domain's `CalendarProfile`
  IRI), `goldHideColumn`, `goldPrimaryRelationship`, `goldExcludeRelationship`,
  `goldRelationshipCrossFilter`, `perspective` (on the class IRI), parameters, calculation
  groups, `practiceException`/`bpaIgnoreRule`, and the selection. Product-level values sit on
  the file's own `owl:Ontology` resource. Template: `model/products/product.ttl.template` in
  the toolkit scaffold. Any of these terms in a domain extension fails with
  `gold.model-asset-in-domain-extension`; a hub authored before DD-266 follows
  `docs/toolkit/how-to/migrate-semantic-model-assets-to-products.md`.
- A product file imports nothing and is never imported. A shared domain's measures are copied
  into each product file that reads it, and approved per product: a measure's result depends on
  the model it runs in. Everything a product file names must be in that product — a measure may
  read any table the product holds, whichever domain owns it, and a value naming anything else
  fails with that term's code. Nothing is deferred or skipped. A product with no file has every
  table and column of its domains, and no measures and no date roles.
- **Selecting** (DD-266 §4): `kairos-ext:goldSelectTable "dim_customer"` and
  `kairos-ext:goldSelectColumn "fact_invoice.amount"` make the product's model an allow-list;
  a selected table's key and the keys of the relationships kept come along, hidden. A listed
  domain contributing no table fails with `gold.product-domain-unused`. Selection is
  discoverability, not security: the Gold table keeps every column, and a workspace Viewer
  reads it over the SQL endpoint. Two products reading one domain need it shared.
- A cross-domain relationship needs a DD-138 `externalReference` in the child's
  EntityBinding; without one the compile blocks on `safety.relationship-endpoint` before
  Gold sees it. After emit, read the `unresolved_relationships` warning: it lists foreign
  keys whose join column is emitted but whose target table is not in the product, which is
  a dead column until the owning domain joins the product. When the owning domain is
  already in the product but its class has no Gold table, the finding is
  `gold.dimension-key-without-dimension` instead: add the dimension (`goldTableName`),
  remove the key (`goldExcludeColumn`), or record a `practiceException` on the column.
- Author the calendar profile in exactly one participating domain: it defines `dim_date`,
  which is built once; two declarations fail closed. Its date roles belong to each product's
  file, with no domain default. Security is authored per product in `model/security/`
  (below).
- Declare each fact, dimension, or bridge role, emitted name, source entity, and grain explicitly.
- Keep history exposure consistent with the compiled entity's load contract.
- Define measures as first-class resources with stable IDs, definitions, dependencies, result
  types, formats, and folders. Projection does not prove business correctness.
- Generate calendars only from explicit bounds, fiscal settings, locale, time zone, and role-playing
  date bindings.
- Control column visibility with the right term of three (DD-221). Surrogate keys, generated
  foreign keys, source-identity, entity-IRI, audit and SCD history columns are hidden
  automatically by their Silver role, and the mapped column a join reads from stays visible.
  Author `kairos-ext:goldHideColumn "Table.column"` only for a business-looking column this
  product should not browse; it hides, and the column keeps its relationships and DAX.
  `kairos-ext:goldExcludeColumn` (DD-217) removes a column from the product entirely, and
  row-level security controls which rows a user sees. Both column terms are fail-closed:
  a value naming no emitted column blocks the compile. There is no per-role column hiding
  (object-level security); exclude the column, or select it out of one product with
  `goldSelectColumn`, which narrows the model but not the SQL endpoint.
- Generate row-level security only from a complete fail-closed policy with grant tables
  (see "Row-level security" below). Who is granted what, and role membership, remain
  downstream responsibilities.
- Keep platform-specific behavior inside supported Fabric/Databricks capability contracts.
- Environment IDs belong to the dataplatform, not the hub (DD-255). Leave
  `gold.databricks_connection` (`directQuery` on `databricks`) and
  `gold.direct_lake_connection` (Fabric Direct Lake) out of `kairos.yaml` by default: the
  emitted model then carries an unresolved placeholder, and the dataplatform's deploy binds it
  to each environment from its dbt target, failing closed when it cannot. Declare a block —
  `server_hostname` + `http_path`, or `workspace_id` + `item_id` (the Warehouse dbt writes
  Gold into) per environment — only when the hub itself must open the model against a real
  workspace; the emitted fabric-cicd `parameter.yml` then rewrites those values per
  environment.

## Report parameters and calculation groups (DD-262)

A report live-connected to the deployed model cannot add a calculated table, so anything a
viewer *switches* comes from the hub. Pick the shape by what the selection must do:

| The viewer picks… | Author | Emitted |
|---|---|---|
| which column or measure a visual shows | `kairos-ext:Parameter`, `parameterKind "field"` | field-parameter table |
| a label that measures react to (YoY of the pick, share, dynamic title) | `parameterKind "selector"` | `DATATABLE` + hidden `<name> Value` measure |
| a number (Top N, tolerance, target) | `parameterKind "range"` | `GENERATESERIES` + `<name> Value` measure |
| how every measure is evaluated (date basis, scale) | `kairos-ext:CalculationGroup` | `calculationGroups/<id>.tmdl` |

- Link each one from the product (`kairos-ext:parameter`, `kairos-ext:calculationGroup`), as
  you link measures; an unlinked one fails closed.
- Write `parameterItem` and `parameterValue` as **one Turtle collection**, `( "A" "B" )`: RDF
  keeps repeated values as an unordered set, so `"A", "B"` is refused. A field item is
  `Label=column:<Gold table>.<column>` or `Label=measure:<measureId>`; each must resolve to
  an emitted column or measure of the product.
- A measure that reads a parameter declares `kairos-ext:measureParameterDependency
  "<parameterId>"`; only then may its DAX name `'Volume unit'[Volume unit]` or
  `[Volume unit Value]`. A measure that reads nothing else (a dynamic title) lives on the
  parameter's table.
- A selector measure switching units gets `kairos-ext:measureFormatStringExpression`
  (`semantic-model.selector-measure-format`).
- A calculation group takes a positive `calculationGroupPrecedence`, unique in the model;
  Time Intelligence holds 0. Every column an item's DAX reads is a
  `calculationItemColumnDependency`.
- Name parameters and groups for the product, not for one report: every report on the product
  sees them (`semantic-model.parameter-belongs-to-the-product`).

## Row-level security (DD-263, DD-265)

Row-level security is generated from **grant tables** (one row per grant, one column per
dimension), never built by hand in the workspace: the deploy replaces the whole model and
wipes a hand-built role. Read `row-level-security.md` beside this skill before authoring; the
operator guide is `docs/toolkit/how-to/secure-a-gold-product.md`.

- The model: inside a grant every column must match (AND); a user's grants add up (OR); `*`
  means any value and a blank means nothing; several grant tables on one policy are ANDed. A
  grant table with one column is a plain list of values per user.
- Ask the business first, and record it with `kairos-design-discovery`: which dimensions access
  depends on, **which of them go together** (company with mode) and which are independent,
  which columns one dimension covers (OR), the wildcard, the identity (`objectId` for an
  embedding portal, `upn`, `upnOrObjectId`), and what a user with no grant sees (nothing).
- Dimensions that go together belong in **one** grant table. Two lists lose which value goes
  with which: "road for company BE, rail for company US" as a company list and a mode list
  also shows rail for BE. Dimensions that are independent can each be a list. Every
  combination of a few lists is lists, not a grant table with thousands of rows.
- Security belongs to a **Gold product**, not a domain. Author one policy per product in
  `model/security/<product>.ttl`, naming the product with `kairos-ext:securesProduct` (a
  product in `gold.products`, or a domain standing alone) and linking its tables with
  `kairos-ext:grantTable`. Template: `model/security/product-security.ttl.template` in the
  toolkit scaffold. Grant tables are resources several products' policies can link. That
  folder is the only place security is read from: never write security in
  `<domain>-gold-ext.ttl` (`security.policy-in-domain-extension`), and put waivers only in
  `kairos.yaml`.
- Retired, refused with `security.retired-term`: the entitlement-table terms of 5.36
  (`EntitlementTable`, `entitlementTable`, `entitlementTarget`, `entitlementSchema`,
  `entitlementTableName`, `entitlementUserColumn`, `entitlementKeyColumn`, `entitlementKeyType`,
  `entitlementWildcard`); rewrite such a table as a `GrantTable` with one `grantDimension`.
  Also `securityPolicy`, `securityNotRequired`, `entitlementSource`, `identityMapping`,
  `filterDirection` and `securityBinding`.
- One role per policy (`rolePolicy`, optional, default `Reader`): roles are unioned, so a
  second one could never differ. Test labels, evidence and `failClosed` are optional.
- Match **role-specific business-key columns** (`Job.local_client_code`), never surrogate keys
  (`security.surrogate-target`). Never propose bidirectional security filtering on a role
  bridge: it ORs the roles and leaks under the wildcard.
- **The one-row rule.** A grant with several conditions is matched on one row of one Gold
  table, so every dimension is a column of that table
  (`security.grant-dimension-table-mismatch`). A lookup through a bridge (a multi-valued role
  such as consignee) is allowed only in a grant table with one dimension; beside another
  dimension it is refused (`security.grant-lookup-with-other-dimensions`). For a value on
  another table, propose bringing it onto the target table in Gold. A one-dimension table of
  its own is ANDed and no longer keeps that value with the others; say so when proposing it.
- An integer dimension has a wildcard only when it declares one (`grantWildcard "-1"`), and
  needs one in a grant table with several dimensions (`security.grant-wildcard-missing`).
- Every fact and bridge must be reached by every grant table through active one-to-many
  relationships (`security.uncovered-table`). A second table that repeats the same columns
  and is not related (a claim with the job's company) takes one `grantTarget` per table on
  every dimension. When that table has no value for one dimension (a quote has no sales rep),
  the dimension may declare `grantNotApplicable "<table>: <reason>"`: the table is then
  matched on the dimensions that apply, which is open for the one skipped (a user restricted
  to their own sales rep sees every quote of the company). Propose it only after the data
  owner confirms that widening and gives the reason; never declare it to make a mismatch go
  away. If the business means everyone sees the table, that is `securityPublicTable`.
  Dimensions are public unless listed in `securityProtectedTable`. A fact no
  access rule is about (exchange rates) is declared `securityPublicTable "<table>: <reason>"`;
  ask the data owner for the reason, never invent it. Do not activate a relationship to a
  filtered table with `USERELATIONSHIP`.
- Every `security.*` finding blocks `emit-gold`, and `compile --check` / `--emit` on the whole
  product; all findings are listed at once. An uncovered fact names the relationship that
  breaks the path; fix it in the file the diagnostic names.
- Do not invent grant contents, users or role members. Do not read the warehouse's grant
  rows; they may be personal data.

## Best practice by design (DD-238, DD-240)

Every rule the model is judged by is in the practices catalogue:
`docs/toolkit/practices/semantic-model.md` in a hub lists each one with its enforcement, the
stage that checks it, and whether it can be excused. It covers the model's shape (facts,
dimensions and the paths between them) and summarises Microsoft's Best Practice Analyzer
rules, whose per-target dispositions are in `docs/toolkit/BPA_PROFILE.md`. Both pages are
generated from the toolkit, so read them rather than this skill for what is enforced where.
**This skill advises; the compiler enforces** (DD-163). Ask the questions below while
designing, so `compile --check` has nothing to say.

Design the product as a Kimball star (DD-240). Start from the business process and its
grain, then the dimensions that describe it, and draw the bus matrix before any TTL: one row
per fact, one column per dimension. For the shape of the product, confirm:

- **One business process per product** (`semantic-model.product-is-one-process`): its facts
  share at least one conformed dimension besides the calendar.
- **Facts reference dimensions only** (`semantic-model.fact-to-fact`). A fact pointing at a
  fact filters one by the other's rows; share a dimension or model the header as one.
- **A star, not a snowflake** (`semantic-model.star-schema`): a dimension carries its own
  attributes instead of referencing another. An outrigger is a deliberate exception. A chain
  the fact also shortcuts (`semantic-model.snowflake-chain`) is always a problem.
- **One conformed dimension per concept** (`semantic-model.conformed-dimension`): reuse the
  shared domain's table instead of a second copy.
- **Every fact has a date** (`semantic-model.every-fact-has-a-date`), and a snapshot has the
  shape its type needs (`semantic-model.snapshot-fact-shape`): a snapshot date for a periodic
  snapshot, a date role per milestone for an accumulating one.
- **Each role of a role-playing dimension is decided** (`semantic-model.role-playing-dimension`):
  one active relationship plus `USERELATIONSHIP` measures, or a separate copy of the dimension.
- **Every deactivated relationship is intended** (`semantic-model.ambiguous-path`). Only one
  filter path between two tables can be active. Keep the right one active with
  `kairos-ext:goldPrimaryRelationship`, add a `USERELATIONSHIP` measure, remove the redundant
  route with `kairos-ext:goldExcludeRelationship "Table.column -> Table.column"`, or record
  why. Excluding an edge leaves the Silver relationship and its column alone; it is a product
  decision, not a correction of Silver. These choices are the product's, in its product
  file, and are checked when the product is shaped.
- **Many-to-many bridges are allocated or confirmed** (`semantic-model.bridge-allocation`,
  `semantic-model.bridge-weight-used`).
- **Measures live on facts** (`semantic-model.measures-live-on-facts`), and a balance over a
  periodic snapshot takes one date's value over time instead of a `SUM`
  (`semantic-model.semi-additive-snapshot-measure`).

For each measure, confirm:

- **A display name** (`kairos-ext:measureDisplayName`): what report users read in the field
  list. `measureId` stays the stable key. Other measures reference it by this name.
- **A description** (`measureDefinition`, mandatory) and **a format string**
  (`measureFormatString`, mandatory past `intent`).
- **Qualified column references**: `SUM(fact_sale[amount])`, never `SUM([amount])`.
  Reference measures unqualified by their display name, `[Total Sales]`. Prefer `DIVIDE()` to
  `/` wherever the denominator can be zero.

For each many-to-many bridge, decide **which way filters flow**. By default the bridge's edge
to its fact-side endpoint filters both ways, so a slicer on the far dimension reaches the
fact. When neither endpoint, or both, is on the fact side, the product report lists the bridge
under `undecided_bridge_filters` and it stays single-direction. Decide it with
`kairos-ext:goldRelationshipCrossFilter "bridge_x.a_sk -> dim_a.a_sk = both"`.

Per target:

- **Fabric (Direct Lake).** No calculated columns, and no calculated tables beyond report
  parameters (which read no model data, DD-262); model a value in Silver. A Delta source must be a table, not a SQL view: a view silently falls
  back to DirectQuery. Row counts are bounded by the capacity's Direct Lake guardrails.
  Fallback and guardrails are checked after deploy.
- **Databricks (DirectQuery).** The Time Intelligence calculation group costs a warehouse
  round trip per query, so weigh it against query volume. `relyOnReferentialIntegrity` is
  deliberately not emitted: Silver leaves an unmatched foreign key null, and the inner join it
  enables would drop those rows. The post-deploy check needs Premium, PPU or Fabric capacity.

The shape rules are reported by `compile --check` once every domain of the product compiles
in the same run (`--all`, or name them all), and by `emit-gold`; `uv run kairos-ontology logs
show --group-by code` lists every finding of the last `emit-gold` with counts, which is the
place to work through them from. **After `emit-gold`, review
`deactivated_relationships` in `<product>-gold-product.json`**
(`semantic-model.review-deactivated-relationships`): each entry is a relationship that filters
nothing unless a measure activates it. Fix it or excuse it; do not leave it unexamined. Then
review `<product>-bus-matrix.md` with the business (`semantic-model.review-bus-matrix`):
which facts share which dimensions, and which dimensions no fact uses.

When a rule genuinely does not hold for one object, record it rather than working around it:
`kairos-ext:practiceException "semantic-model.fact-to-fact on relationship
fact_charge.consignment_id -> fact_consignment.consignment_id: <reason>"` on the product
file's `owl:Ontology` resource. BPA rules use the same form
(`"DAX_COLUMNS_FULLY_QUALIFIED on measure sales.margin: <reason>"`), and
`kairos-ext:bpaIgnoreRule` keeps working as its original name. The reason is mandatory. An
exception that excuses nothing fails the check that would have made the finding, so it cannot
outlive its reason. Findings from the post-deploy run come back here as authoring, never as
edits to the deployed model (DD-206, DD-224).

Run `kairos-ontology compile --all --check` before Gold generation: a single-domain compile
no longer checks a product's model, the product stage does. Gold consumes
the returned CompilePlan view through the registered projector; it never calls a legacy Silver/dbt
projection path. Review generated dbt/DDL, TMDL, DAX, relationships, and security scaffolding, then
validate them in the target toolchain.

Gold produces the first generated report and semantic-model version, packaged and checksummed as
part of the hub release. Target-workspace deployment, environment promotion, and business
acceptance of that report are downstream responsibilities — see `CICD.md`.
