# DD-267: A measure whose dependencies span several tables names its home table

**Status:** Accepted
**Date:** 2026-12-12
**Affects:** `scaffold/kairos-ext.ttl` and its SHACL shapes (`measureHomeTable`),
`core/projections/dbt/policy_bind.py`, `policy_normalize.py`, `policy_specs.py`,
`gold_shape.py`. Amends the home-table rule of
[DD-113](dd-113-governed-semantic-model-lifecycle.md).
**Issue:** #1111 (also #1205)

### Context

Every measure in a semantic model lives on one table, its home table. DD-113 derives the home
table from the measure's dependencies:
- the tables of its column dependencies;
- the home tables of the measures it depends on;
- since #1113, the table of a parameter it reads.

A measure whose dependencies land on several tables fails with
`measure.ambiguous-home-table`. Two kinds of dependency are not counted, because they name a
relationship rather than a value the measure reads:
- `USERELATIONSHIP` arguments (#1089);
- `CROSSFILTER` arguments, and `TREATAS` over a relationship of the model (#1205).

DD-266 let a measure read every table of its product. That made a common measure
legitimate and still refused: a ratio of a fact measure and a dimension measure, such as
`DIVIDE([Total Invoice Amount], [Customer Count])`. The first measure lives on
`fact_invoice`, the second on `dim_customer`. Both placements are correct, and nothing in the
DAX says which table the ratio belongs on. That is the part of #1111 DD-266 left open.

### Decision

`kairos-ext:measureHomeTable "<gold table>"` is an optional, single-valued property of a
measure in the product file. It chooses the home table among the candidates the
dependencies produce. It never overrides them:

- **Only when the home is ambiguous.** On a measure whose dependencies give one home, or
  none, it fails with `measure.home-table-unused`. This is fail-closed, like
  `goldExcludeRelationship`: a choice with nothing to choose between would outlive its
  reason, and would hide that the dependencies already decide.
- **Only among the candidates.** A table that is not one of the competing homes fails with
  `measure.home-table-not-read`. The message lists the candidates. A table the measure names
  only as a relationship endpoint is not a candidate.
- **One value.** Two values fail with `policy.contradictory-values`, and SHACL holds
  `sh:maxCount 1`.

`measure.ambiguous-home-table` now names the term, so the refusal says how to resolve it.

### Consequences

- The ratio case of #1111 can be authored. The other half of #1111, cross-domain resolution,
  was already closed by DD-266.
- The home table the author chooses is the one the model checks judge. If the author homes a
  ratio on a dimension, `semantic-model.measures-live-on-facts` reports it, which is the
  advice it exists to give.
- A product file without the term is unaffected, and so are the emitted bytes for every
  measure the dependencies already place.

### Rejected

- **A deterministic rule,** such as "home a mixed measure on the fact it reads". It picks a
  table the author never chose, and it fails on a ratio of two facts or two dimensions.
- **An unconstrained override** that moves any measure to any table. The home table also
  feeds the snapshot and measure-on-dimension checks and BPA attribution, so an override
  that is not limited to the competing homes could steer them.
- **Treating a key-equality filter (`'t'[k] = <var>`) as a relationship endpoint,** proposed
  in #1205. A regex scan cannot tell where the variable came from, and a rule loose enough to
  accept it would exempt every filter.
