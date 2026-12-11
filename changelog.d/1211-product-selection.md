### Added
- **A product file can select what its semantic model holds (DD-266 §4).** In
  `model/products/<product>.ttl`, `kairos-ext:goldSelectTable "fact_invoice"` and
  `kairos-ext:goldSelectColumn "fact_invoice.amount"` form an allow-list. Without either term
  a product takes every table and column of its domains, as before. With them it takes only
  the named tables, `dim_date` when it is named or a date role is authored, and in a table
  with `goldSelectColumn` values only those columns plus the table's key and the key columns
  of every relationship the model keeps, which come along hidden. A key to a table left out
  is not reported as an unresolved relationship. Selection changes the semantic model only:
  the Gold tables are built for every product, and a workspace Viewer still reads them over
  the SQL endpoint, so it is discoverability, not security. Two products reading one domain
  need the domain in `gold.shared_domains`. New refusals: `gold.unknown-selected-table`,
  `gold.unknown-selected-column`, and `gold.product-domain-unused` for a listed domain that
  contributes no table (a domain contributing only its calendar counts as used).

### Changed
- **The product DDL names a shared table's role.** A shared fact is commented "Shared fact
  owned by domain ..."; a shared dimension keeps "Conformed dimension owned by domain ...".
