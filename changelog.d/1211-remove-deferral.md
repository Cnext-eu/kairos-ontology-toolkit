### Removed (BREAKING)
- **Nothing is deferred or skipped in a Gold product any more (DD-266 §6).** Model assets are
  authored per product, so each one names only tables its product holds, and a value naming
  any other table fails when the product is shaped. A `goldPrimaryRelationship`,
  `goldExcludeRelationship`, `goldRelationshipCrossFilter`, date role, parameter item or
  `bpaIgnoreRule` that used to be deferred to another domain, or skipped in a product that did
  not hold its table, now fails with that term's existing refusal code. Removed with it: the
  `deferred_references` and `references_outside_product` keys of `*-gold-product.json`, the
  `deferred_references` key of `compile --json`, the deferred-reference notes `compile`
  printed, and the hub-wide `compile --all --check` pass that failed a shared domain's value
  no product applied (#1168, #1193). The deferral of a bridge's endpoint to another domain
  (#763) stays.
