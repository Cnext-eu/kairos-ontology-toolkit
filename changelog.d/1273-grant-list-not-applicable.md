### Added
- **A list can be declared not applicable on a fact it does not reach (#1273).** An access
  portal that writes one grant table per dimension (company, branch, sales rep, …) secures
  jobs with lists that are ANDed. A quote that is not related to the job had to be filtered
  by every list on its own columns, and a list whose value is not on the quote had no way
  to say so: `grantNotApplicable` on it failed `security.grant-nothing-applies`, and leaving
  it out failed `security.uncovered-table`. Now a table every dimension of a grant table
  declares `grantNotApplicable` on is filtered by that grant table on one condition only:
  the user holds a usable (non-blank) grant in it. A user with no row in the list still sees
  no quote, and the other lists still filter the quote. Like a skipped dimension, this opens
  the table for the restriction it skips, so confirm it with the business per list. The
  declaration is refused (`security.invalid-grant-not-applicable`) on a table the grant
  table's filter already reaches through a relationship, where it would change nothing.
  `security.grant-nothing-applies` is withdrawn (DD-265 amended). Policies that compiled
  before generate exactly what they did.
