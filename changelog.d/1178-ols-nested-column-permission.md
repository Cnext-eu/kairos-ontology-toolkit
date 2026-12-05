### Fixed
- **Object-level security deployed.** An OLS `securityBinding` was written as a
  `columnPermission` at role level, which the Tabular Object Model refuses, so a model with OLS
  failed to deploy. It is now nested under its table's `tablePermission`. Models with OLS
  bindings see a one-time change in `roles/security.tmdl`.
