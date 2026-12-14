# DD-269: A domain computes days and buckets against the as-of date in Gold

**Status:** Accepted
**Date:** 2026-12-14
**Affects:** `scaffold/kairos-ext.ttl` and its SHACL shapes (`AsOfDays`, `AsOfBucket` and their
`asOf*` terms), `core/projections/dbt/policy_bind.py`, `policy_normalize.py`, `policy_specs.py`,
`gold_shape.py`, `gold_specs.py`, `gold_materialize.py`, `gold_render.py`. Amends section 4 of
[DD-268](dd-268-the-calendar-holds-what-is-true-everywhere-and-local-time-holidays-and-today-are-declared.md).
**Issue:** #1266 (also #1240)

### Context

DD-268 §4 puts columns relative to today in Gold, not in a model that feeds Silver: a Silver
record should not change without a source change. A hub had no way to follow it. A Gold table
only selects, hides or excludes the columns of its Silver model, and a measure cannot be a chart
axis, a slicer or a page filter, which are exactly what an ageing bucket or a due status is used
for. In Direct Lake a report cannot add a calculated column either.

So hubs compute these columns in an authored intermediate model with `kairos_as_of_date()` and
carry them through a binding into Silver. One production hub does this for invoice ageing
buckets, and for a shipment's days past its ideal billing date with a due status
(Overdue / Current / Unknown).

The general route, a date role plus `dim_date.day_offset`, does not cover these columns:
- the role is inactive on a fact with several date roles, so every visual needs a
  `USERELATIONSHIP` measure;
- a row with no date, or one that does not qualify, has no `dim_date` row, so there is no
  "Unknown" bucket;
- `day_offset` is negative for past days, the opposite sign of "days past";
- a role table of its own (#1240) is not decided.

### Decision

**1. A domain declares as-of columns on its Gold tables.** In its Gold extension, because the
domain builds the table dbt runs (DD-266). A product selects them like any other column. Two
closed forms, not free SQL, so the compiler can type, test and document them:

- `kairos-ext:AsOfDays`: the whole days between a date column of the table's Silver model and
  the as-of date. `since` counts the as-of date minus the date (positive once the date has
  passed), `until` the reverse. A timestamp counts by its stored day. An optional text
  condition column and values limit it to qualifying rows, such as a job in work. An Int64,
  empty when the date is empty or the row does not qualify.
- `kairos-ext:AsOfBucket`: labels over an `AsOfDays` column of the same table. Its ranges are one
  ordered Turtle list of `"<label>=<low>..<high>"`, both bounds included, either open. They
  must cover every whole number of days exactly once, so every row gets a label; an empty days
  value gets `asOfEmptyLabel`. The label sorts by a hidden `<name>_order` column in the list's
  order, the empty label last, and the dbt build tests that every row holds one of the labels.

```turtle
billing:InvoiceDaysPastDue a kairos-ext:AsOfDays ;
  kairos-ext:asOfTable "fact_invoice" ;
  kairos-ext:asOfColumnName "days_past_due" ;
  kairos-ext:asOfDirection "since" ;
  kairos-ext:asOfDateColumn "due_date" .

billing:InvoiceAgeing a kairos-ext:AsOfBucket ;
  kairos-ext:asOfTable "fact_invoice" ;
  kairos-ext:asOfColumnName "ageing_bucket" ;
  kairos-ext:asOfDaysColumn "days_past_due" ;
  kairos-ext:asOfBucket ( "Not Due=..0" "Overdue 1-30 Days=1..30" "Overdue 31+ Days=31.." ) ;
  kairos-ext:asOfEmptyLabel "Unknown" .
```

**2. The Gold SQL computes them against the build's as-of date.** The days are
`dbt.datediff` against `kairos_as_of_date('<calendar zone>')`, the same day `dim_date.day_offset`
counts from, so a report's "today" and these columns agree. A bucket repeats the days
expression in its `case`, because a select cannot refer to its own aliases. Nothing reads the
clock in an authored model, so `dbt-contract.clock-read` stays clean, and Silver no longer
changes every day.

**3. They read the Silver model, not the Gold table.** A column `goldExcludeColumn` keeps out of
Gold, such as a status code, can still be a date or a condition.

**4. The compile refuses what would give wrong values.**
- `gold.as-of-column-on-incremental-table`: a merge rewrites only changed rows, so every other
  row would keep the days of the day it was last written.
- `gold.as-of-column-needs-calendar`: the as-of date is taken in the calendar's zone.
- `gold.as-of-source-column`: the date column is not a date or timestamp of the Silver model,
  or the condition column is not text.
- `gold.as-of-buckets-incomplete`, `gold.invalid-as-of-bucket`, `gold.as-of-bucket-unordered`,
  `gold.as-of-bucket-without-days`: ranges that leave days without a label, overlap, cannot be
  read, lost their order, or read no days column.
- `gold.as-of-column-collision`, `gold.duplicate-as-of-column`, `gold.as-of-unknown-table`,
  `gold.invalid-as-of-column-name`, `gold.invalid-as-of-direction`,
  `gold.as-of-condition-incomplete`, `gold.as-of-slot-mismatch`.

**5. A product that selects a bucket label keeps its order column**, hidden, or the label's
`sortByColumn` would name a column the model does not have.

### Consequences

- A hub moves an ageing or due column from an authored model to the Gold extension, then drops
  it from the binding. Its Silver records stop changing every day; reports see the same column
  name if it keeps the name.
- A hub that authors none gets byte-identical output.
- An as-of column changes every build, like `dim_date.day_offset`. Its emitted SQL does not.

### Rejected

- **A free SQL expression.** It could not be typed, tested or checked for a clock read, and
  would make the Gold SQL an authoring surface. It can follow if the closed forms prove too
  narrow.
- **A measure.** It cannot be an axis, a slicer or a page filter.
- **Computing them in the product.** A product selects from tables the domain builds; it
  builds none (DD-266).
- **`day_offset` with an inverted sign on the role.** It still needs the role's relationship
  to be active, and has no row for an empty date.

### To verify

- The SQL on Fabric and Databricks. It was built on DuckDB only, through dbt's cross-database
  `datediff`.
