### Added
- **The dates guide has a Year in View calculation group to copy (#1303).** Time Intelligence
  compares correctly only when one complete period is in context. On a page with no year
  selected, a range of years or the current year, its year-on-year figures mislead. The group
  compares the highest year in view, up to the as-of date, with the same period a year earlier.
  It was checked on Fabric. The data product skill and the product template point to it and
  show how a measure applies an item. To use it, copy the group into the product file; no
  generated output changes.
