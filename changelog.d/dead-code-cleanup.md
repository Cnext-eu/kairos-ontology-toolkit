### Removed
- **Unused internal helpers.** 16 functions and methods and one class that nothing in the
  toolkit, its tests, its scripts or its scaffold called are gone, with the two imports only
  they used. None was part of the public API (`kairos_ontology/__init__.py`) and no behaviour
  changes.

### Fixed
- **The `gold.model-asset-in-domain-extension` refusal says "data product".** It still said
  "one file per Gold product".
