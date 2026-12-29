---
name: kairos-design-gold
description: Design a domain's Gold tables — the star-schema facts, dimensions, bridges and calendar a domain builds in the Gold layer from the canonical v5 CompilePlan.
---

# Kairos Domain Gold Table Design

Two things are designed for Gold, by two skills:

| | Domain Gold tables | Data product |
|---|---|---|
| What it is | the star-schema tables one domain builds in the Gold layer | one Power BI semantic model a business process reads |
| Authored in | `model/extensions/<domain>-gold-ext.ttl` | `kairos.yaml` (`gold.products`), `model/products/<product>.ttl`, `model/security/<product>.ttl` |
| Emitted as | Gold dbt models, `dim_date` | TMDL, the product report, the insight brief |
| Skill | **this skill** | `kairos-design-data-product` |

This skill designs the **data**: which classes become Gold tables, as which role, at which
grain, loaded how. Everything a semantic model adds on top — measures, date roles, hidden
columns, relationship choices, perspectives, parameters, calculation groups, practice
exceptions, the selection and row-level security — belongs to a data product and to
`kairos-design-data-product` (DD-266). Those terms in a domain's Gold extension fail with
`gold.model-asset-in-domain-extension`.

Gold is an optional consumer of the immutable CompilePlan. It must not resolve source inputs,
rebuild Silver planning, or override EntityBinding grain, identity, load, field, or relationship
facts. The registered implemented profile is `dimensional-powerbi-v1`; unknown profiles fail.

## Design fleet mode (DD-088)

Default is interactive. A fleet override applies only to this skill invocation and is never
inherited. Record rationale, confidence, and references for every AI-approved choice. Stop for
ambiguous grain, PII, proprietary data, destructive choices, or low-confidence business
semantics.

## Authored Gold tables contract

- Declare the Gold profile and schema explicitly (`goldProductProfile`, `goldSchema`,
  `namingConvention`) on the domain's ontology resource in
  `model/extensions/<domain>-gold-ext.ttl`. Template: `model/extensions/gold-ext.ttl.template`
  in the toolkit scaffold. Name the schema by layer and domain, `gold_<domain>` with the
  domain's hyphens as underscores (`gold_reference_data`), never by data product: a product is
  a semantic model that reads tables and creates no schema (#1267). A hyphenated schema warns
  with `gold.schema-not-portable`.
- Design the tables from the business process: its grain first, then the dimensions that
  describe it (DD-240). Ask which data products will read them — a fact one product needs and
  a dimension several products share are both domain decisions, and the shape rules in
  `docs/toolkit/practices/semantic-model.md` judge the result per product.
- Declare each fact, dimension, or bridge role (`goldTableType`), emitted name
  (`goldTableName`), source entity (`goldSourceModel`, `goldSourceVersion`), and grain
  explicitly. A fact also declares its fact type, dimension-version binding and a complete
  incremental policy; a bridge its grain, endpoints, cardinality and allocation semantics.
- Keep history exposure consistent with the compiled entity's load contract.
- A domain listed under `gold.shared_domains` (DD-228) builds its tables once, into its own
  `goldSchema`, and every data product that lists it reads them. Declare a conformed dimension
  such as `party` shared rather than relying on it having no facts.
- A cross-domain relationship needs a DD-138 `externalReference` in the child's
  EntityBinding; without one the compile blocks on `safety.relationship-endpoint` before
  Gold sees it.
- `kairos-ext:goldExcludeColumn "Table.column"` (DD-217) removes a column from the Gold table
  itself, and so from every data product. It is fail-closed: a value naming no emitted column
  blocks the compile. To keep a column out of one product's model only, select it out in that
  product's file (`kairos-design-data-product`).
- **Declare the currency of each amount column** (DD-275), so `compile --check` can report a
  measure that sums across currencies: `kairos-ext:goldAmountCurrency
  "fact_invoice.amount=column:fact_invoice.currency_code"`, or `...=code:USD` when every row
  is in one currency. The column holds a code or the key to a currency dimension, and must be
  on the amount's own table. When the currency sits only on a parent (a company's local
  currency reached through the job), bring it onto the fact first; the compile refuses a
  column of another table.
- Surrogate keys, generated foreign keys, source-identity, entity-IRI, audit and SCD history
  columns are hidden automatically by their Silver role (DD-221); nothing is authored for that.
- **The calendar.** Author the calendar profile (`calendarProfile` and its `CalendarProfile`
  resource) in exactly one participating domain: it defines `dim_date`, which is built once;
  two declarations fail closed. Generate it only from explicit bounds, fiscal settings,
  locale, time zone, holidays and closure policy. Its date roles (`rolePlayingDate`) are each
  data product's, authored in the product file on this profile's IRI, so keep the IRI stable.
- **Timestamps.** Every business timestamp gets a hidden `<column>_date` key beside it, its
  stored day (DD-268); audit and history timestamps get none. Exclude the timestamp to drop
  the key. An incremental Gold fact needs one full refresh after upgrading to receive it
  (`docs/toolkit/how-to/handle-dates-and-time.md`).
- **Date checks.** Every business date and timestamp gets `kairos_date_in_engine_range`, which
  fails the dbt build on a value before 1899-12-30; map placeholder dates to null in the
  binding. Each product role also gets warnings for values outside the calendar and for more
  than 10% missing (`tests/gold/products/<product>/`).
- **Today.** `dim_date.day_offset` counts days from the build's as-of date in the calendar's
  zone (an IANA name). Put "last N days" filters here, not in a model that feeds Silver.
- **Ageing, days past, due status.** A column a report uses as an axis, slicer or filter is an
  as-of column in this domain's Gold extension (DD-269): `kairos-ext:AsOfDays` (days `since` or
  `until` a date column, optionally only on rows whose text column holds given values) and
  `kairos-ext:AsOfBucket` (ordered `"<label>=<low>..<high>"` ranges covering every day, plus an
  empty label). The Gold SQL computes them against the as-of date. Never compute them in an
  authored model or carry them through Silver; a hub that does should move them here. Not on an
  incremental table; the domain needs the calendar profile for its time zone.
- A `goldSourceVersion` pin goes stale when the domain's `owl:versionInfo` changes
  (`gold.source-version-drift`). Re-validate the Gold table against the new version before
  bumping the pin.
- Keep platform-specific behavior inside supported Fabric/Databricks capability contracts.
- When a data product needs a value its row-level security can match on one row, propose
  bringing it onto the target Gold table here.

## Check and emit

Run `kairos-ontology compile <domain> --check` for the domain's Gold tables, and
`kairos-ontology compile --all --check` to shape every data product that reads them. Gold
consumes the returned CompilePlan view through the registered projector; it never calls a
legacy Silver/dbt projection path. `compile <domain> --emit --confirm-emit` writes the domain's
Gold dbt models; review them, then hand the semantic model to `kairos-design-data-product`.

Never read `model/ontologies/*.ttl` (or `.rdf`/`.owl`) as text to learn what a term means; use
`explain-term`, `list-class-properties`, `show-class-inventory` or `resolve-ontology`.
