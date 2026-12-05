### Added
- **Row-level security generated from entitlement tables (DD-263).** A `SecurityPolicy` can now
  declare `kairos-ext:EntitlementTable` resources, an `identityExpression` (`upn`, `objectId`,
  `upnOrObjectId`) and a wildcard, and `emit-gold` writes real row filters instead of the
  `FALSE()` placeholder: AND across entitlement tables, OR across the target columns of one,
  and an optional lookup through a bridge or link table for multi-valued roles. Each
  entitlement table ships as a hidden Direct Lake table that every role filters to the user's
  own rows. The policy may live in the new optional `model/extensions/<domain>-security-ext.ttl`
  overlay, which `security.*` diagnostics point at. Targets must be business keys; surrogate
  targets, unknown columns, type mismatches, unlinked policies and a table filtered twice fail
  closed. Hubs that author no entitlement tables emit exactly what they emitted before. Guide:
  `docs/toolkit/how-to/secure-a-gold-product.md`.
