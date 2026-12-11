### Changed (BREAKING)
- **A Gold product's semantic model is authored in `model/products/<product>.ttl`, not in the
  domain Gold extension (DD-266).** Measures, calendar date roles (`rolePlayingDate`),
  `goldHideColumn`, `goldPrimaryRelationship`, `goldExcludeRelationship`,
  `goldRelationshipCrossFilter`, `perspective`, parameters, calculation groups,
  `bpaIgnoreRule` and `practiceException` now live in one file per product. A domain standing
  alone as its own product uses `model/products/<domain>.ttl`. The domain extension keeps the
  data: tables, schema, profile, `goldExcludeColumn` and the calendar profile itself. A domain
  extension that still carries one of the moved terms fails `compile` and `emit-gold` with
  `gold.model-asset-in-domain-extension`; there is no transition mode.

  To migrate, create `model/products/<product>.ttl` for every product, with an
  `owl:Ontology` resource of its own. Copy the moved terms of every domain the product reads
  into it verbatim, product-level values onto that resource, `perspective` on the class and
  `rolePlayingDate` on the domain's calendar profile, and delete them from the domain
  extensions. A shared domain's terms are copied into each product that reads it. A term
  that a product report listed under `references_outside_product` goes only into the files
  of the products that hold its table. Emit every product before and after: the
  `.SemanticModel` folders must be identical.

  What changes for authors:
  - A measure may read the tables of every domain its product holds; one domain's compile
    refused that before.
  - Model assets are checked by the product stage (`compile --all --check`, `emit-gold`), not
    by a single-domain `compile <domain> --check`. A product with a product file fails
    `compile` when it does not shape, instead of being noted as a warning.
  - Nothing is deferred or skipped any more: a reference to a table the product does not
    hold fails with the term's code.
  - New refusals: `gold.unknown-product-file` (a product file that names no product of the
    hub), `gold.data-term-in-product-file`, `gold.security-in-product-file`,
    `gold.product-file-ontology-missing`, `gold.product-file-unparseable`,
    `gold.product-calendar-unknown` (a date role on a calendar no domain of the product
    declares) and `gold.perspective-unknown-table`.
