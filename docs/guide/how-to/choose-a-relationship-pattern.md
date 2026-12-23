# Choose a relationship pattern

**Skill:** `kairos-design-data-product`

A filter reaches a fact through relationships. Most of a semantic model needs nothing more
than the active relationships the toolkit emits. This guide is for the cases where it doesn't:
- a dimension the fact uses in several roles;
- a fact with a row filter;
- a measure that needs a filter path the model does not have.

For each pattern it says when to use it, when it is an anti-pattern, and what the toolkit
checks. The rules it refers to are in
[the semantic-model practices](../practices/semantic-model.md).

**Start from the model, not the measure.** A relationship that many measures need belongs
in the model, not repeated in every measure's DAX. Reach for a measure-level pattern only
for a role or a direction that one measure, or a few, need.

## The patterns

| Pattern | Use when | Anti-pattern when | Under row-level security | Toolkit term | Check |
|---|---|---|---|---|---|
| **Active relationship** | The default: the fact references the dimension in one role | Never; it is what every other pattern falls back to | Works | emitted from Silver; `goldPrimaryRelationship` picks which edge stays active | `gold.ambiguous-path` |
| **Inactive role + `USERELATIONSHIP`** | A second role (due date, ship-to customer) a few measures need | Users filter or slice by the role all the time: give it its own table instead | **Refused** on a relationship whose table has a row filter | `rolePlayingDate` for dates; any deactivated edge | `gold.role-playing-dimension`, `security.userelationship-conflict` |
| **Inactive role + `TREATAS`** | The same role, on a fact or dimension with a row filter | The two columns have no relationship in the model: that is a missing relationship or dimension, not a virtual one | Works: the RLS-safe form | the measure's DAX | the columns count as relationship endpoints only over a relationship of the model; otherwise `measure.ambiguous-home-table` |
| **A separate table per role** | Users slice by the role, or filter by two roles at once (departure month *and* reporting period) | A role one measure needs | Works: every role is an active relationship | not available for `dim_date` yet (#1240) | — |
| **`CROSSFILTER` in a measure** | One measure needs a relationship to filter the other way, or not at all (`NONE`) | The direction is right for every measure: decide it on the model | Works | the measure's DAX | the columns count as relationship endpoints |
| **Both directions on the model** | A many-to-many bridge, where the far dimension must reach the fact | Any other relationship: it multiplies filter paths and makes routes ambiguous | Check the security coverage | `goldRelationshipCrossFilter` (bridges, DD-238) | `semantic-model.bridge-allocation` |
| **Calculation group over date roles** | Many measures × several date roles ("by order / ship / reporting date") | One or two measures: write them | Its items must use `TREATAS`, not `USERELATIONSHIP`; write `TREATAS(VALUES('dim_date'[full_date]), fact[role_date])`, not a filter between the minimum and maximum selected date, which is wrong for a selection with gaps. Time Intelligence is applied before it (DD-268) | `kairos-ext:CalculationGroup` (DD-262) | `gold.calculation-group-precedence-collision`; its items are read by `security.userelationship-conflict` |

## Writing the measure-level patterns

**Inactive role with `USERELATIONSHIP`.** Declare both columns as `measureColumnDependency`.
They name the relationship's endpoints, so the measure stays on the fact (#1089):

```dax
CALCULATE([Total Revenue],
    USERELATIONSHIP('fact_charge'[job_reporting_period_date], 'dim_date'[full_date]))
```

**The same role under row-level security, with `TREATAS`.** `REMOVEFILTERS` clears the
filter the active date role would apply. `TREATAS` then applies the selected dates to the
role's column. The diagnostic `security.userelationship-conflict` prints this measure for
the relationship it found:

```dax
CALCULATE([Total Revenue],
    REMOVEFILTERS('dim_date'),
    TREATAS(VALUES('dim_date'[full_date]), 'fact_charge'[job_reporting_period_date]))
```

Declare both columns. They count as endpoints **only** when the pair is a relationship of
the model, active or inactive. A `TREATAS` that invents a path, for example from one fact's
key to another fact's key, reads two tables and is refused
(`semantic-model.virtual-relationship-over-a-modelled-edge`).

**A different direction with `CROSSFILTER`:**

```dax
CALCULATE(DISTINCTCOUNT('dim_customer'[customer_id]),
    CROSSFILTER('fact_invoice'[customer_sk], 'dim_customer'[customer_sk], BOTH))
```

## A measure that reads two tables

A ratio of a measure on a fact and a measure on a dimension has no single obvious home, so it
fails `measure.ambiguous-home-table`. Name the table it lives on with
`kairos-ext:measureHomeTable` (DD-267), normally the fact. The value must be one of the
competing tables, and the term is refused on a measure whose dependencies already place it
(`measure.home-table-unused`). It chooses a home; it does not make a measure valid that reads
tables it should not.

## A dimension from the attributes of a fact

A check fact must show the carrier, ports and vessel of the shipment it checks, and the
shipment is itself a fact. Both facts then need a **shipment dimension**. A class has one Gold
role, so `Shipment` cannot be both a fact and a dimension (`policy.contradictory-values`). Give
the attributes a class of their own:

1. **Ontology:** add `ShipmentProfile` with the descriptive properties and the shipment's
   business key. Add an object property to it from `Shipment` and one from `ShipmentCheck`.
2. **Bindings:** bind `ShipmentProfile` to the **same source relation** as `Shipment`, at the
   same grain and with the same key. Add the relationship to it in the bindings of `Shipment`
   and `ShipmentCheck`, joined on that key.
3. **Gold:** `goldTableType "dimension"` and `goldTableName "dim_shipment"` on
   `ShipmentProfile`; `Shipment` and `ShipmentCheck` stay facts.

Both facts get an active relationship to `dim_shipment`, and no fact relates to another. Bind
the descriptive attributes on `ShipmentProfile` only, so that a report author finds each one in
one place, and leave the amounts, quantities and dates that are measured or filtered by on the
fact.

The dimension has as many rows as the fact, which is the price of slicing by its attributes.
For a line-level fact, such as a shipment leg, relate the legs to `dim_shipment` too. Add a leg
dimension only when reports show attributes of a single leg beside another fact.

## Anti-patterns

- **A relationship from one fact to another** (`semantic-model.fact-to-fact`). Totals change
  with the grain of the table in between, and it opens a second path to every dimension the
  two facts share. Share the dimension instead, or model the header as a dimension of the
  line.
- **Lookup measures copying another table's attributes**
  (`semantic-model.attributes-are-dimensions-not-lookup-measures`). Twenty measures of the
  form `CALCULATE(MAX('fact_shipment'[carrier_name]), …)` beside a check fact are a shipment
  dimension written as DAX. They cannot be sliced or filtered on, and every report copies
  them. [Model the dimension](#a-dimension-from-the-attributes-of-a-fact). A single card showing one attribute of the selected row
  is fine.
- **`TREATAS` between tables the model does not relate.** It is a missing relationship or
  dimension, and the toolkit refuses it as a Gold measure.
- **Making a model relationship bidirectional for one measure.** Every measure and every
  visual then filters both ways. Use `CROSSFILTER` in that measure.
- **`USERELATIONSHIP` against a table with a row filter,** in a measure or in a calculation
  item. Power BI refuses the query, and the toolkit refuses both at compile
  (`security.userelationship-conflict`). Use `TREATAS`, or give the role its own table.
