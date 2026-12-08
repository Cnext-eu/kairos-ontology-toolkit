### Added
- **Gold security: a grant dimension can be declared not applicable on one table
  (`grantNotApplicable`).** A grant table that filters a second table used to need every
  dimension on it, so a fact without some of them (a quote with no sales rep) could only be
  made public. A dimension now declares `grantNotApplicable "<table>: <reason>"`; on that table
  a grant is matched on the dimensions that apply, and a grant blank in the skipped dimension
  still grants nothing. This is open for the restriction it skips (a user limited to their own
  sales rep sees every quote of the company), so confirm it with the business. It is
  explicit only, allowed only on a table the grant table's other dimensions target, and at
  least one dimension must still apply (`security.invalid-grant-not-applicable`,
  `security.grant-nothing-applies`). The product report lists the skipped dimensions per table.
  Policies that do not use the term generate the same output as before (DD-265 amendment).
