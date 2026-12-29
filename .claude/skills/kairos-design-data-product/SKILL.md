---
name: kairos-design-data-product
description: Design a data product — one Power BI semantic model over domain Gold tables — with its measures, relationships, selection and row-level security.
---

# Kairos Data Product Design

Two things are designed for Gold, by two skills:

| | Domain Gold tables | Data product |
|---|---|---|
| What it is | the star-schema tables one domain builds in the Gold layer | one Power BI semantic model a business process reads |
| Authored in | `model/extensions/<domain>-gold-ext.ttl` | `kairos.yaml` (`gold.products`), `model/products/<product>.ttl`, `model/security/<product>.ttl` |
| Emitted as | Gold dbt models, `dim_date` | TMDL, the product report, the insight brief |
| Skill | `kairos-design-gold` | **this skill** |

A data product reads the Gold tables of one or more domains and adds everything a model needs:
which tables and columns it shows, measures, date roles, relationship choices, perspectives,
report parameters, calculation groups, practice exceptions and row-level security (DD-266). If a
table, column or grain is missing, that is a domain Gold table change: hand it to
`kairos-design-gold`. The registered profile is `dimensional-powerbi-v1`.

## Design fleet mode (DD-088)

Default is interactive. A fleet override applies only to this skill invocation and is never
inherited. Record rationale, confidence, and references for every AI-approved choice. Stop for
ambiguous measures, security, PII, proprietary data, destructive choices, or low-confidence
business semantics.

## Scope: which domains a data product reads (DD-222, DD-228)

- A data product follows a business process, not a domain: a fact from one domain with
  conformed dimensions from others. Declare it in `kairos.yaml` under `gold.products` with a
  `name` and its `domains`, and emit it with `emit-gold <product>`. A hub that declares no
  product keeps one data product per Gold-configured domain, under the domain's name.
- A domain belongs to at most one data product unless it is listed under
  `gold.shared_domains`: its Gold tables are then built once and read by every product that
  lists it. Two products presenting one fact domain differently need that domain shared too.
- A cross-domain relationship needs a DD-138 `externalReference` in the child's EntityBinding;
  without one the compile blocks on `safety.relationship-endpoint` before Gold sees it. After
  emit, read the `unresolved_relationships` warning: a foreign key whose target table is not in
  the product is a dead column until the owning domain joins the product. When the owning
  domain is in the product but its class has no Gold table, the finding is
  `gold.dimension-key-without-dimension`: add the dimension (`kairos-design-gold`), remove the
  key (`goldExcludeColumn`), or record a `practiceException` on the column.

## The product file (DD-266)

- Everything about the model is authored in one self-contained file per data product,
  `model/products/<product>.ttl` (`<domain>.ttl` for a domain standing alone): measures,
  `rolePlayingDate` (on the domain's `CalendarProfile` IRI), `goldHideColumn`,
  `goldPrimaryRelationship`, `goldExcludeRelationship`, `goldRelationshipCrossFilter`,
  `perspective` (on the class IRI), parameters, calculation groups,
  `practiceException`/`bpaIgnoreRule`, and the selection. Product-level values sit on the
  file's own `owl:Ontology` resource. Template: `model/products/product.ttl.template` in the
  toolkit scaffold.
- These terms in a domain's Gold extension fail with `gold.model-asset-in-domain-extension`;
  a hub authored before DD-266 moves them with `kairos-ontology migrate-product-files` (a dry
  run, then `--write`), as `docs/toolkit/how-to/migrate-semantic-model-assets-to-products.md`
  describes. Run it before emitting with the new toolkit: it reads the previous product reports.
- A product file imports nothing and is never imported. A shared domain's measures are copied
  into the file of each product that reads it, and approved per product: a measure's result
  depends on the model it runs in.
- Everything a product file names must be in that product. A measure may read any table the
  product holds, whichever domain owns it; a value naming anything else fails with that term's
  code. Nothing is deferred or skipped. A product with no file has every table and column of
  its domains, and no measures and no date roles.
- **Selecting** (DD-266 §4): `kairos-ext:goldSelectTable "dim_customer"` and
  `kairos-ext:goldSelectColumn "fact_invoice.amount"` make the model an allow-list; a selected
  table's key and the keys of the relationships kept come along, hidden. A listed domain
  contributing no table fails with `gold.product-domain-unused`. Selection is discoverability,
  not security: the Gold table keeps every column, and a workspace Viewer reads it over the SQL
  endpoint.
- **Column visibility** has three terms (DD-221). Surrogate keys, generated foreign keys,
  source-identity, entity-IRI, audit and SCD history columns are hidden automatically by their
  Silver role. Author `kairos-ext:goldHideColumn "Table.column"` only for a business-looking
  column this product should not browse; it hides, and the column keeps its relationships and
  DAX. `goldSelectColumn` leaves a column out of this product's model. `goldExcludeColumn`
  (in the domain Gold tables) removes it from Gold entirely. There is no per-role column hiding
  (object-level security).
- **Date roles.** The calendar profile is a domain Gold table decision. Its roles are this
  product's: `kairos-ext:rolePlayingDate "Role=Table.column"` on the domain's
  `CalendarProfile` IRI, with no domain default. A role on a timestamp relates through the
  timestamp's hidden `<column>_date` key (DD-268), so DAX names the key:
  `USERELATIONSHIP(fact[posted_at_date], dim_date[full_date])`; naming the timestamp fails
  (`calendar.dax-names-timestamp-role`). On a calendar outside UTC such a role is reported
  (`calendar.timestamp-day-is-stored-day`); excuse it when the source stores local time
  (`docs/toolkit/how-to/handle-dates-and-time.md`).
- Environment IDs belong to the dataplatform, not the hub (DD-255). Leave
  `gold.databricks_connection` (`directQuery` on `databricks`) and
  `gold.direct_lake_connection` (Fabric Direct Lake) out of `kairos.yaml` by default: the
  emitted model then carries an unresolved placeholder, and the dataplatform's deploy binds it
  to each environment from its dbt target, failing closed when it cannot. Declare a block —
  `server_hostname` + `http_path`, or `workspace_id` + `item_id` (the Warehouse dbt writes
  Gold into) per environment — only when the hub itself must open the model against a real
  workspace; the emitted fabric-cicd `parameter.yml` then rewrites those values per
  environment.

## Insights before measures

- Start from the decision, not the data: "what will someone do differently after reading
  this?" A data product whose measures nobody asked for is a data dump with a star schema.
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

- Author the measures a confirmed insight needs in the product file, then re-run
  `emit-gold`: it reports which confirmed insights the product cannot answer yet and writes
  `<product>-insight-brief.md` beside the semantic model.
- That brief plus [`report-design-inspiration.md`](report-design-inspiration.md) is the
  hand-off to whoever builds the report. The hub governs the model; page layout and visual
  design are theirs.
- `report-design-inspiration.md` is **inspiration, not a gate**: nothing in it is validated
  by the toolkit or blocks an emit. Use it to shape the conversation about what a page
  should say — start from the decision, one message per page, every number against a
  comparison — and drop anything that does not fit this client.
- BI evidence is demand, never business authority (DD-147). A measure on 40 legacy visuals
  proves someone needs that number, not that the number is currently right.
- Define measures as first-class resources with stable IDs, definitions, dependencies, result
  types, formats, and folders. Projection does not prove business correctness.

## Where the hub stops and the report begins

- The hub owns everything governed: tables, relationships, measures, report parameters and
  calculation groups, calendar, security, column visibility and descriptions. It also emits
  `<Product>.Report`, which is **intentionally blank** (DD-236): one empty page so the project
  opens. The report deliverable is `<product>-insight-brief.md`.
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

## Report parameters and calculation groups (DD-262)

A report live-connected to the deployed model cannot add a calculated table, so anything a
viewer *switches* comes from the hub. Pick the shape by what the selection must do:

| The viewer picks… | Author | Emitted |
|---|---|---|
| which column or measure a visual shows | `kairos-ext:Parameter`, `parameterKind "field"` | field-parameter table |
| a label that measures react to (YoY of the pick, share, dynamic title) | `parameterKind "selector"` | `DATATABLE` + hidden `<name> Value` measure |
| a number (Top N, tolerance, target) | `parameterKind "range"` | `GENERATESERIES` + `<name> Value` measure |
| how every measure is evaluated (date basis, scale) | `kairos-ext:CalculationGroup` | `calculationGroups/<id>.tmdl` |

- Link each one from the product file (`kairos-ext:parameter`, `kairos-ext:calculationGroup`),
  as you link measures; an unlinked one fails closed.
- Write `parameterItem` and `parameterValue` as **one Turtle collection**, `( "A" "B" )`: RDF
  keeps repeated values as an unordered set, so `"A", "B"` is refused. A field item is
  `Label=column:<Gold table>.<column>` or `Label=measure:<measureId>`; each must resolve to
  an emitted column or measure of the product.
- A measure that reads a parameter declares `kairos-ext:measureParameterDependency
  "<parameterId>"`; only then may its DAX name `'Volume unit'[Volume unit]` or
  `[Volume unit Value]`. A measure that reads nothing else (a dynamic title) lives on the
  parameter's table.
- A selector measure switching units gets `kairos-ext:measureFormatStringExpression`
  (`semantic-model.selector-measure-format`). Keep its `measureFormatString` too: it is
  required, but only the dynamic one is emitted, because Fabric refuses a measure with both.
- A calculation group takes a positive `calculationGroupPrecedence`, unique in the model;
  Time Intelligence takes the next one above all of them, so it is applied first (DD-268). A
  date-basis group applies its role with `TREATAS(VALUES('dim_date'[full_date]), fact[role_date])`,
  not a filter between the minimum and maximum selected date, which is wrong for a
  selection with gaps. Every column an item's DAX reads is a
  `calculationItemColumnDependency`.
- Time Intelligence compares correctly only with one complete period in context. Ask whether a
  page opens without a year selected, filters a range of years, or shows the current year. If
  so, copy the **Year in View** group from `docs/toolkit/how-to/handle-dates-and-time.md`
  section 6 instead of writing `TODAY()` or `MAX(year_number)` measures. It leaves out rows
  dated after the as-of date, so forward-looking visuals keep the plain measure.
- A measure that must hold a comparison (conditional formatting) applies the item and declares
  `kairos-ext:measureCalculationGroupDependency "<calculationGroupId>"`, or
  `"time-intelligence"`, besides the measure it reads (DD-273). Give a percentage its own
  percentage format. Such a measure shows wrong numbers on a page with a date-basis slicer; put
  the item on the visual there.
- Name parameters and groups for the product, not for one report: every report on the product
  sees them (`semantic-model.parameter-belongs-to-the-product`).

## Row-level security (DD-263, DD-265)

Row-level security secures a **data product**: it is a role in that product's semantic model,
not a property of a domain's Gold tables. It is generated from **grant tables** (one row per
grant, one column per dimension), never built by hand in the workspace: the deploy replaces the
whole model and wipes a hand-built role. Read `row-level-security.md` beside this skill before
authoring; the operator guide is `docs/toolkit/how-to/secure-a-data-product.md`.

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
- Author one policy per data product in `model/security/<product>.ttl`, naming the product
  with `kairos-ext:securesProduct` (a product in `gold.products`, or a domain standing alone)
  and linking its tables with `kairos-ext:grantTable`. Template:
  `model/security/product-security.ttl.template` in the toolkit scaffold. Grant tables are
  resources several products' policies can link. That folder is the only place security is
  read from: never write security in `<domain>-gold-ext.ttl`
  (`security.policy-in-domain-extension`), and put waivers only in `kairos.yaml`.
- Security is checked on the tables the product holds after selection: leaving out the
  dimension a grant filters fails closed.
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
  another table, propose bringing it onto the target table in Gold (`kairos-design-gold`). A
  one-dimension table of its own is ANDed and no longer keeps that value with the others; say
  so when proposing it.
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

Design the data product as a Kimball star (DD-240). Start from the business process and its
grain, then the dimensions that describe it, and draw the bus matrix before any TTL: one row
per fact, one column per dimension. The tables themselves are domain Gold tables
(`kairos-design-gold`); the choices below are this product's. For the shape of the product,
confirm:

- **One business process per data product** (`semantic-model.product-is-one-process`): its
  facts share at least one conformed dimension besides the calendar.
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
  On a table with a row filter, apply the role with `TREATAS` over its relationship instead.
  For which pattern fits, and the anti-patterns (`TREATAS` between unrelated tables, lookup
  measures in place of a dimension, a bidirectional relationship for one measure's sake), see
  `docs/toolkit/how-to/choose-a-relationship-pattern.md`.
- **Every deactivated relationship is intended** (`semantic-model.ambiguous-path`). Only one
  filter path between two tables can be active. Keep the right one active with
  `kairos-ext:goldPrimaryRelationship`, add a `USERELATIONSHIP` measure, remove the redundant
  route with `kairos-ext:goldExcludeRelationship "Table.column -> Table.column"`, or record
  why. Excluding an edge leaves the Silver relationship and its column alone; it is a product
  decision, not a correction of Silver.
- **Many-to-many bridges are allocated or confirmed** (`semantic-model.bridge-allocation`,
  `semantic-model.bridge-weight-used`).
- **Measures live on facts** (`semantic-model.measures-live-on-facts`), and a balance over a
  periodic snapshot takes one date's value over time instead of a `SUM`
  (`semantic-model.semi-additive-snapshot-measure`).
- **A money measure stays in one currency** (`semantic-model.currency-safe-measure`). For each
  one ask: which currency is the amount in, and what should the total show when the selection
  holds several? Either show the figure for one currency only, `IF(HASONEVALUE(
  dim_currency[code]), SUM(fact_sale[amount]))`, or aggregate an amount in one reporting
  currency. The check reads the domain's `goldAmountCurrency` declarations;
  `semantic-model.amount-currency-declared` names a currency measure whose amount has none.
  - A blank currency is a value: rows without a currency pass `HASONEVALUE` on their own.
  - A ratio of two local amounts mixes currencies as a sum does; guard both parts.
  - A `SWITCH` on a reporting-currency selector does not guard its fallback: a fallback that
    sums the local amount is reported.
  - The format string must follow the currency shown (`measureFormatStringExpression`), or
    carry no symbol.
  - Record a `practiceException` for a row-by-row conversion with a rate column, for a base
    measure that only guarded measures read, and for a guard kept in another measure.

For each measure, confirm:

- **A display name** (`kairos-ext:measureDisplayName`): what report users read in the field
  list. `measureId` stays the stable key. Other measures reference it by this name.
- **A description** (`measureDefinition`, mandatory) and **a format string**
  (`measureFormatString`, mandatory past `intent`).
- **Qualified column references**: `SUM(fact_sale[amount])`, never `SUM([amount])`.
  Reference measures unqualified by their display name, `[Total Sales]`. Prefer `DIVIDE()` to
  `/` wherever the denominator can be zero.
- **One home table.** The dependencies decide which table a measure lives on. A measure whose
  dependencies span tables, such as `DIVIDE([Total Sales], [Customer Count])` over a fact
  measure and a dimension measure, fails `measure.ambiguous-home-table`. Name its table with
  `kairos-ext:measureHomeTable "fact_sale"` (DD-267), normally the fact. The value must be one
  of the competing tables, and the term is refused on a measure the dependencies already
  place (`measure.home-table-unused`). Columns a measure names only in `USERELATIONSHIP`,
  `CROSSFILTER`, or `TREATAS` over a model relationship are relationship endpoints and do not
  compete.

For each many-to-many bridge, decide **which way filters flow**. By default the bridge's edge
to its fact-side endpoint filters both ways, so a slicer on the far dimension reaches the
fact. When neither endpoint, or both, is on the fact side, the product report lists the bridge
under `undecided_bridge_filters` and it stays single-direction. Decide it with
`kairos-ext:goldRelationshipCrossFilter "bridge_x.a_sk -> dim_a.a_sk = both"`.

Per target:

- **Fabric (Direct Lake).** No calculated columns, and no calculated tables beyond report
  parameters (which read no model data, DD-262); model a value in Silver. A Delta source must
  be a table, not a SQL view: a view silently falls back to DirectQuery. Row counts are bounded
  by the capacity's Direct Lake guardrails. Fallback and guardrails are checked after deploy.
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

## Check and emit

Run `kairos-ontology compile --all --check` before emitting: a single-domain compile checks a
domain's Gold tables, not a product's model; the product stage does. Then
`kairos-ontology emit-gold <product> --confirm-emit`. Review the generated TMDL, DAX,
relationships and security role, then validate them in the target toolchain.

The data product's first semantic-model version and its stub report are packaged and
checksummed as part of the hub release. Target-workspace deployment, environment promotion, and
business acceptance of that report are downstream responsibilities — see `CICD.md`.

Never read `model/ontologies/*.ttl` (or `.rdf`/`.owl`) as text to learn what a term means; use
`explain-term`, `list-class-properties`, `show-class-inventory` or `resolve-ontology`.
