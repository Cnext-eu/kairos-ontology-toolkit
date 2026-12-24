# DD-273: A measure applies a calculation item by declaring its group

**Status:** Accepted
**Date:** 2026-12-24
**Affects:** `scaffold/kairos-ext.ttl` (`measureCalculationGroupDependency`),
`core/projections/dbt/policy_bind.py`, `policy_normalize.py`, `policy_specs.py`,
`gold_shape.py`, `gold_specs.py`, `gold_render.py`, `time_intelligence.py`. Extends
[DD-262](dd-262-report-parameters-and-calculation-groups-are-authored-in-the-hub.md).
**Issue:** #1303

### Context

A calculation group holds a rule once and applies it to every measure. A visual picks an item
by filtering the group. Some places take a measure and nothing else, conditional formatting
above all: a matrix that shows a volume and colours it by the year-on-year difference needs that
difference as a measure.

DAX has the answer: a measure applies the item itself, with
`CALCULATE([Volume], 'Time Intelligence'[Time Calculation] = "YoY Δ")`. The compiler refused it.
A measure's DAX may name only emitted tables, `dim_date` and the parameters it declares, and a
calculation group is none of these. So hubs wrote the comparison out by hand, once per measure,
and the copies drifted.

### Decision

**1. `kairos-ext:measureCalculationGroupDependency` names the group.** Its value is a
`calculationGroupId` of the product, or `time-intelligence` for the built-in group. It may
repeat. Declaring it admits the group's table and its item column into the measure's DAX, as
`measureParameterDependency` does for a parameter. DAX that names an undeclared group still
fails, and the message names the term.

**2. An item named as text must exist.** `= "X"`, `IN { "X" }` and `TREATAS({ "X" }, ...)` are
checked against the group's items, without case, as DAX compares text. A wrong name is a filter
that matches no item, so nothing in the model would report it. A name computed at query time is
not judged. The code is `measure.unknown-calculation-item`.

**3. The group is not what the measure measures.** It never decides the home table, and it does
not count as the dependency every governed measure needs. The measure also declares the measure
or column it reads.

**4. The built-in group's names live in one module,** `time_intelligence.py`, read by the shaper
and the renderer. The emitted group does not change.

### Consequences

- A comparison is defined once, in a group. A measure exists only where a visual needs one, and
  cannot drift from the rule.
- The measure keeps its own format string, so one that applies a percentage item declares a
  percentage format.
- **An applying measure does not follow a second group that replaces the calendar filter,** such
  as a date-basis slicer. The engine applies the slicer's item to the applying measure first,
  which removes the calendar filter, and only then runs the item inside. Precedence does not
  help: it orders items applied to the same measure reference. The item on a visual does combine
  with such a slicer. A measure that needs both names both items in its `CALCULATE`, and stays
  off pages where the slicer is set.
- A product without the term emits the same bytes.

### Rejected

- **Generating a set of comparison measures per base measure** (the first proposal of #1303).
  Seven per base measure, for one hub's need, and each is still a copy of the rule.
- **Admitting every group without a declaration.** The dependencies are how the compiler, the
  report and a reviewer know what a measure reads.
- **Reusing `measureParameterDependency`.** A parameter is a value the measure reads and can be
  its home; a group is neither.

### Verified on Fabric (2026-12-24)

A Direct Lake model on synthetic invoices, compared with values computed in Python, for 20
selections and axes at four as-of dates:

- A measure applying an item of an authored group returned the same number as the item on a
  visual in all 5,860 comparisons without a second group. Time Intelligence's `PY` was checked
  on one year and agreed.
- A filter on an item name that does not exist returned the plain measure without an error,
  which is why decision 2 refuses it.
- With a date-basis item active, the item on a visual was right in all 5,860 comparisons and the
  applying measure was mostly wrong. Skipping it with `ISSELECTEDMEASURE` made it ignore the
  slicer, and passing the slicer's choice on inside the measure did not work either.
