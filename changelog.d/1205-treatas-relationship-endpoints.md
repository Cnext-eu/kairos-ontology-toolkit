### Fixed
- **The `TREATAS` rewrite that `security.userelationship-conflict` asks for can now be
  authored.** On a fact with a row filter, Power BI refuses `USERELATIONSHIP`, and the
  diagnostic told you to use `TREATAS` instead. The rewrite then failed with
  `measure.ambiguous-home-table`, because only `USERELATIONSHIP` arguments counted as
  relationship endpoints (#1089). `TREATAS(VALUES(a[x]), b[y])` now counts the same way when
  `a[x] -> b[y]` is a relationship of the model, active or inactive. A measure that applies an
  inactive role this way also counts as using that role, so `gold.role-playing-dimension` and
  `gold.ambiguous-path` no longer report it. A `TREATAS` over a pair the model does not relate
  still counts as reading two tables. The conflict message now gives the exact measure to
  write, including `REMOVEFILTERS` on the dimension. (#1205)
- **A measure using `CROSSFILTER` can be authored.** `CROSSFILTER(a[x], b[y], <direction>)`
  names a relationship's endpoints, just like `USERELATIONSHIP`, but it failed
  `measure.ambiguous-home-table` the way `USERELATIONSHIP` did before #1089. (#1205)
- **A calculation item that activates a relationship to a table with a row filter is now
  refused.** `security.userelationship-conflict` read only measures. A calculation item with
  `USERELATIONSHIP`, such as a date-basis group switching date roles, rewrites every measure
  it applies to. It passed `compile --check`, then failed in Power BI when a query ran. It
  now fails at compile, and the message names the calculation item (or measure) that
  activates the relationship. Calculation items that apply an inactive role, with
  `USERELATIONSHIP` or with `TREATAS` over its relationship, also count as using the role.
  (#1205)
