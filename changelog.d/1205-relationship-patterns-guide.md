### Documentation
- **New how-to: Choose a relationship pattern** (`docs/toolkit/how-to/choose-a-relationship-pattern.md`).
  For each way a filter can reach a fact, it says when to use it, when it is an
  anti-pattern, how it behaves under row-level security, and which toolkit term and check
  apply. It covers active and inactive relationships, `USERELATIONSHIP`, `TREATAS` over a
  modelled relationship, a separate table per role, `CROSSFILTER` in a measure, both
  directions on the model, and calculation groups over date roles. It also covers
  `kairos-ext:measureHomeTable` for a measure that reads two tables. It names the
  anti-patterns: fact-to-fact relationships, lookup measures that stand in for a dimension,
  `TREATAS` between unrelated tables, a bidirectional relationship for one measure's sake,
  and `USERELATIONSHIP` against a table with a row filter. (#1205)
- **Two new semantic-model practices** (design guidance):
  `semantic-model.virtual-relationship-over-a-modelled-edge` and
  `semantic-model.attributes-are-dimensions-not-lookup-measures`.
  `semantic-model.role-playing-dimension` now covers a table with a row filter (`TREATAS`)
  and a role filtered together with another (a separate table). The `kairos-design-data-product`
  skill points to the guide. (#1205)

### Known issues
- **The row-level security check does not read calculation items.** A calculation item that
  uses `USERELATIONSHIP` on a relationship whose table has a row filter passes
  `compile --check` and fails when a query runs. Write such items with `TREATAS`.
