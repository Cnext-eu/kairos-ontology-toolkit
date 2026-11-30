### Fixed
- **`goldExcludeRelationship` no longer fails a product that holds only one end of the
  edge.** A domain's Gold extension is read by every product that includes it, so with
  `gold.shared_domains` an exclusion meant for the product that holds both tables (for
  example `fact_charge -> fact_consignment` in a combined operations-and-finance product)
  failed `gold.unknown-excluded-relationship` in the product without `fact_consignment`.
  At product level such a value now does not apply; a value between two tables of the
  product that names no relationship still fails closed. `compile --all --check` keeps the
  fail-closed guarantee across the hub: a value that applies in no product including its
  domain (for example a misspelled table name) is an error and fails the run (#1168).
