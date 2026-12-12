# Design a data product

**Skills:** `kairos-design-gold` (step 2), `kairos-design-data-product` (the rest)

A data product is one Power BI semantic model. It follows a business process, not an
ontology domain: facts from one domain joined to conformed dimensions from several others.
Domains stay the unit of modelling, of Silver compilation and of the Gold tables; the data
product is the unit of delivery.

Gold has two parts, designed by two skills:

| | Domain Gold tables | Data product |
|---|---|---|
| What it is | the star-schema tables one domain builds in the Gold layer | one Power BI semantic model a business process reads |
| Authored in | `model/extensions/<domain>-gold-ext.ttl` | `kairos.yaml` (`gold.products`), `model/products/<product>.ttl`, `model/security/<product>.ttl` |
| Emitted as | Gold dbt models, `dim_date` | TMDL, the product report, the insight brief |
| Skill | `kairos-design-gold` | `kairos-design-data-product` |

Gold is optional. A hub that never authors a Gold extension emits nothing here.

## 1. Decide the scope

Declare the product in `kairos.yaml`. Without this block, every Gold-configured domain is
its own product under its own name — which is what a single-domain hub wants.

```yaml
gold:
  products:
    - name: bookings-overview        # lower-case, digits, hyphens: used in file paths
      display_name: Bookings Overview # optional; names the item in the Fabric workspace
      domains: [booking, party, reference-data]
```

A domain belongs to at most one product, unless it is listed under `gold.shared_domains`
(DD-228): a conformed dimension such as `party`, or a fact domain two products present
differently. A shared domain's tables are built once and read by every product that lists
it.

## 2. Author each domain's Gold tables

Every participating domain authors its own `model/extensions/<domain>-gold-ext.ttl`,
declaring the Gold tables it owns: their roles, sources, grain, incremental policy and any
`goldExcludeColumn`. A table is materialized by the compile of the domain that binds it, so
this cannot be centralised.

Declare the calendar profile in **exactly one** participating domain: it defines `dim_date`,
which is built once. Its date roles belong to the product (step 3). Two calendar profiles
fail closed. Row-level security is authored per product in `model/security/<product>.ttl`;
see [Secure a data product](secure-a-data-product.md).

**A cross-domain relationship needs a DD-138 `externalReference`** in the child's
EntityBinding. Without one the compiler blocks the endpoint long before Gold sees it, with
`safety.relationship-endpoint`.

## 3. Author the product's semantic model

The semantic model is the product's, not a domain's (DD-266). Author it in one
self-contained file, `model/products/<product>.ttl`, which imports nothing and is never
imported: measures, date roles, hidden columns, relationship choices, perspectives,
parameters, calculation groups, practice exceptions and, optionally, a selection. The
template is `model/products/product.ttl.template` in the toolkit's scaffold.

```turtle
@prefix kairos-ext: <https://kairos.cnext.eu/ext#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix booking: <https://example.org/ontology/booking#> .

<https://example.org/products/bookings-overview> a owl:Ontology ;
  kairos-ext:measure booking:OnTimeRate ;
  kairos-ext:goldHideColumn "fact_departure.internal_note" ;
  kairos-ext:goldPrimaryRelationship "fact_departure.departed_on -> dim_date.full_date" .

booking:OperationsCalendar
  kairos-ext:rolePlayingDate "DepartureDate=fact_departure.departed_on" .

booking:OnTimeRate a kairos-ext:Measure ;
  kairos-ext:measureId "booking.on-time-rate" ;
  kairos-ext:measureDisplayName "On Time Rate" ;
  kairos-ext:measureDefinition "Share of departures that left within the agreed window." ;
  kairos-ext:measureExpression
    "DIVIDE(SUM(fact_departure[on_time_count]), SUM(fact_departure[departure_count]))" ;
  kairos-ext:measureLifecycleState "provisional" ;
  kairos-ext:measureDataType "decimal" ;
  kairos-ext:measureFormatString "0.0%" .
```

- **Everything the file names must be in the product.** A measure may read any table the
  product holds, whichever domain owns it. A value naming a table, column or measure the
  product does not hold fails with that term's refusal code. Nothing is deferred or skipped.
- **A measure that reads two tables names its home.** `DIVIDE([Total Invoice Amount],
  [Customer Count])` combines a measure on `fact_invoice` and one on `dim_customer`, so the
  toolkit cannot tell which table it belongs on (`measure.ambiguous-home-table`). Add
  `kairos-ext:measureHomeTable "fact_invoice"` to the measure (DD-267). Only a table it reads
  is accepted, and only when its dependencies do not already decide.
- **A shared domain's measures are copied** into the file of each product that reads it, and
  approved per product: a measure's result depends on the model it runs in.
- **A product with no file** has every table and column of its domains, and no measures and
  no date roles.
- **Selecting.** `kairos-ext:goldSelectTable "dim_customer"` and
  `kairos-ext:goldSelectColumn "fact_invoice.amount"` make the model an allow-list: only the
  named tables, and in a table with named columns only those, plus the keys of the
  relationships kept, hidden. Use it for an external product that must not show cost or
  margin. Selection is discoverability, not security: the Gold table still holds every
  column, and a workspace Viewer can read it over the SQL endpoint.
- These terms in a domain's Gold extension fail with `gold.model-asset-in-domain-extension`.
  A hub authored before DD-266 follows
  [Migrate semantic-model assets to data products](migrate-semantic-model-assets-to-products.md).

**A cross-domain relationship needs a DD-138 `externalReference`** in the child's
EntityBinding. Without one the compiler blocks the endpoint long before Gold sees it, with
`safety.relationship-endpoint`.

## 4. Write down what people need to know

Before authoring measures, record who needs what. If the client has a legacy Power BI
estate, import it first — `import-tmdl` writes a usage summary that ranks measures by how
often a report actually places them on a visual, which is the demand signal a model
inventory cannot give.

```bash
kairos-ontology import-tmdl ../client-export.pbip
```

Then author `integration/discovery/bi/insights.yaml`:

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
    comparison: prior week
    product: bookings-overview
    measures: [On Time Rate]
    dimensions: [dim_terminal.terminal_name, dim_date.full_date]
    status: confirmed
```

Only `confirmed` insights are checked. Keep a proposal at `draft` until someone has agreed
to it.

## 5. Emit

```bash
kairos-ontology emit-gold bookings-overview --confirm-emit
```

This compiles every participating domain, shapes them into one model with the product
file, and writes the PBIP project under `ontology-hub-publish/powerbi/<product>/`.
`compile --all --check` checks every product file the same way, without writing. Read two
things in the output:

- **Unresolved relationships.** A foreign key whose join column is emitted but whose target
  table is not in the product. The column is dead until the owning domain joins the product
  or the target is authored as a Gold table.
- **Insight coverage.** Which confirmed insights the product cannot answer yet, and what is
  missing. A warning, not a failure: this is a backlog.

Both, and every model-shape finding, are also in the run log the command names as its
last line; `kairos-ontology logs show --group-by code` lists them with counts.

`<product>-insight-brief.md` lands beside the model, grouped by persona.

## 6. Hand off

Give the BI engineer the insight brief and the design guide that ships with the
`kairos-design-data-product` skill. They build the report as a **separate Fabric item with its own
name**, bound to the deployed model. The brief is the report deliverable. The generated
`<Product>.Report` is intentionally blank (DD-236) and is republished on every hub release,
so edits to it are lost.

## 7. Harvest what they build

When the engineer has hidden columns or added measures in Desktop:

```bash
kairos-ontology harvest-gold bookings-overview --from ../edited/BookingsOverview.SemanticModel
```

This writes a diff and a ready-to-paste Turtle snippet under
`model/planning/gold-harvest/`. It applies nothing. Review it, merge what you agree with
into `model/products/<product>.ttl`, and re-emit — the edits are then governed, and the next
harvest reports no differences.

A Direct Lake model cannot be saved as a PBIP from Desktop. Export it through Fabric git
integration instead.

## Related

- [Compile and emit](compile-and-emit.md) — the Silver artifacts Gold consumes
- [Migrate semantic-model assets to data products](migrate-semantic-model-assets-to-products.md) — upgrading a hub authored before DD-266
- [Consume from a dataplatform](consume-from-a-dataplatform.md) — deploying the result
