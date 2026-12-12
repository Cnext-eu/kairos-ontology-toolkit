### Added
- **`kairos-ontology migrate-product-files` moves a hub's semantic model into product files
  (DD-266).** A hub authored before DD-266 keeps measures, date roles, perspectives,
  relationship terms and other model terms in its domain Gold extensions, and `compile`
  refuses them there. The command copies each domain's terms into
  `model/products/<product>.ttl` of every product that reads it and removes them from the
  domain extensions. Run it without `--write` first to see what moves. It reads the product
  reports the previous toolkit emitted, and leaves a value out of a product that never applied
  it, so run it before you emit with the new toolkit. It writes with rdflib: a rewritten domain
  extension keeps its triples but not its comments. It never overwrites an existing product
  file. On a 17-domain hub it gave the same product files as a careful manual migration.

### Fixed
- **The migration guide no longer copies an unapplied exclusion into a product that fails on
  it.** Toolkits before DD-266 skipped a `goldExcludeRelationship` that named a table outside
  the product without listing it under `references_outside_product`, so following the guide's
  step 3.4 copied it into a product where it fails with `gold.unknown-excluded-relationship`.
  The guide now also checks the report's `excluded_relationships`.
- **A product that requires security and does not shape now reports the actual error.**
  `compile --all --check` used to report only `security.coverage-unchecked`, with the cause
  inside its message, so a stale relationship value read as a security problem. The shape
  error is now reported under its own code, at the product file, and
  `security.coverage-unchecked` is added beside it.
- **The `gold.model-asset-in-domain-extension` refusal names the command and reads correctly.**
  It ended with the guide's path followed by "at <domain IRI>", as if the guide were hosted
  there. It now names `migrate-product-files` and says the terms were found in the domain
  extension at that IRI.

### Decisions
- **DD-266 amended (#1230):** the toolkit now ships a migration command. The decision had
  rejected migration code because placing a skipped value looked like a judgement call; the
  previous toolkit's product reports already record it.
