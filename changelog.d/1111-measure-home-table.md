### Added
- **`kairos-ext:measureHomeTable` names the table a measure lives on when its dependencies
  span several (DD-267).** A ratio of a fact measure and a dimension measure, such as
  `DIVIDE([Total Invoice Amount], [Customer Count])`, failed `measure.ambiguous-home-table`
  with no way to resolve it. Both placements are correct, and the DAX does not say which table
  the ratio belongs on. Declare `kairos-ext:measureHomeTable "fact_invoice"` on the measure in
  the product file. The value must be one of the competing tables
  (`measure.home-table-not-read`). The term is refused on a measure whose dependencies
  already decide its home (`measure.home-table-unused`), so it cannot quietly outlive its
  reason. `measure.ambiguous-home-table` now names the term. This closes the remaining part of
  #1111. (#1111)
