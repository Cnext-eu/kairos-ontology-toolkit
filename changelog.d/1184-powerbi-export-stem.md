### Fixed
- **`validate` no longer reports imported Fabric-layout Power BI exports as `[unimported]`.**
  An export staged in the Fabric git-integration layout
  (`<Model>.SemanticModel/definition/model.tmdl`) was matched against its engineering pack
  by the name `definition`, while `import-tmdl` names the pack `<Model>`. Every such export
  therefore stayed `[unimported]` however often it was imported, and a lone `.pbip` pointer
  failed the same way. The audit now names an export with the function `import-tmdl` uses
  to name its pack, so the two cannot drift apart (#1184).
