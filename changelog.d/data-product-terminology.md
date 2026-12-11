### Changed
- **Gold now names its two parts: domain Gold tables and data products.** A domain builds its
  **Gold tables** (facts, dimensions, bridges, calendar) from
  `model/extensions/<domain>-gold-ext.ttl`. A **data product** is one Power BI semantic model
  over them, declared in `kairos.yaml` (`gold.products`) and authored in
  `model/products/<product>.ttl` and `model/security/<product>.ttl`. Docs, skills, templates
  and compiler messages say "data product" where they said "Gold product"; the `kairos.yaml`
  key `gold.products`, the vocabulary terms and the emitted artifacts are unchanged.
- **New skill `kairos-design-data-product`** designs a data product: scope, the product file,
  selection, insights and measures, report parameters and calculation groups, the model-shape
  practices, harvesting Desktop edits, and row-level security. **`kairos-design-gold` now
  designs a domain's Gold tables only.** `report-design-inspiration.md` and
  `row-level-security.md` moved to the new skill. `next` routes a security review to it.
- **Renamed how-tos:** *Design a Gold product* is now
  [Design a data product](docs/guide/how-to/design-a-data-product.md)
  (`design-a-data-product.md`), and *Secure a Gold product* is now
  [Secure a data product](docs/guide/how-to/secure-a-data-product.md)
  (`secure-a-data-product.md`). `update` removes the old managed copies from a hub, and the
  moved skill files from `.claude/skills/kairos-design-gold/`; a file at those paths without
  the managed marker is kept.
