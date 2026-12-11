### Changed
- **`harvest-gold` proposes into the product file.** `<product>-proposal.ttl` and the review
  report now tell you to merge into `model/products/<product>.ttl` (DD-266), and the proposal
  is no longer grouped by owning domain: a product's measures and hidden columns are authored
  in its one file, whichever domain owns the table.
- **The `gold.model-asset-in-domain-extension` refusal names the guide at the path a hub
  receives it**, `docs/toolkit/how-to/migrate-semantic-model-assets-to-products.md`.
- **Practice and BPA exceptions are documented in the product file.** The practices catalogue
  (`docs/toolkit/practices/semantic-model.md`) and `BPA_PROFILE.md` say to record an exception
  on the product file's `owl:Ontology` resource.

### Documentation
- **New how-to: [Migrate semantic-model assets to products](docs/guide/how-to/migrate-semantic-model-assets-to-products.md).**
  What moves out of `<domain>-gold-ext.ttl` and what stays, the copy recipe (a shared domain's
  terms into every product that reads it; a reference a product skipped only into the products
  that hold its table), the before/after comparison of each `.SemanticModel` folder, what each
  refusal means, and how to narrow a product afterwards. Every hub with Gold measures follows
  it once when upgrading to this release.
- **New template `model/products/product.ttl.template`** in the scaffold, with every
  semantic-model term. `gold-ext.ttl.template` now carries the domain's Gold data only.
- The Gold how-to, the user guide, the row-level security how-to, `kairos.yaml.template`, the
  hub `AGENTS.md` and the `kairos-design-gold` and `kairos-help` skills describe the product
  file, selection, and that a single-domain compile no longer checks a product's model.
