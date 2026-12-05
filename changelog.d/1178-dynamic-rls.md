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
- **Row-level security coverage is proven on the whole product (DD-263).** Every fact and
  bridge must be reached by every entitlement table through active one-to-many
  relationships (`security.uncovered-table`); `kairos-ext:securityProtectedTable` secures a
  dimension too. A measure activating a relationship to a filtered table with
  `USERELATIONSHIP` is refused, and several roles with OLS warn. `compile --check` now fails
  on a `security.*` error found when the whole product is shaped; other shape findings stay
  advisory.
- **Secure by design, once enabled (DD-263).** `gold.security: required` in `kairos.yaml`, or
  any `*-security-ext.ttl`, enables the security module: every Gold product must then declare
  a policy or a reasoned waiver (`security: {required: false, reason: ...}` on a product, or
  `kairos-ext:securityNotRequired` on a domain), else `security.product-undeclared` fails
  `compile --check` and `emit-gold`. Hubs that do not enable it see no change. The compile
  plan's `gold_status.security` gains `dynamic` and `waived`.
- **Entitlement tables are a dbt source (DD-263).** `compile --emit` writes
  `models/gold/<product>/_<product>_entitlements__sources.yml` (source `<product>_entitlements`)
  with `not_null` and uniqueness tests, logical only. `validate-source-bindings` now also reads
  Gold catalogs, so it fails until the dataplatform rebinds the source in `_sources.yml`. The
  dataplatform `CICD.md` gains an "Entitlement tables" section.
- **Public facts and grant checks (DD-263).** `kairos-ext:securityPublicTable "<table>: <reason>"`
  exempts a fact or bridge no access rule is about (exchange rates, public calendars) from the
  coverage proof; the reason is required and listed in the product report. The emitted
  entitlement source adds a warn-level `relationships` test from each granted key to the
  dimension it filters, wildcard excluded.
- **Hub status sees row-level security.** The `next` snapshot (schema version 11) reports
  `security_policy` per domain and `security_required` for the hub, and proposes an optional
  `review-security`. The hub `AGENTS.md` and the upgrade how-to say where the security overlay
  lives; an upgrade never creates it.

### Changed
- **BPA profile version 4.** `CHECK_IF_DYNAMIC_ROW_LEVEL_SECURITY_(RLS)_IS_NECESSARY` is
  `rejected:DD-263` (dynamic RLS is authored), and
  `AVOID_THE_USERELATIONSHIP_FUNCTION_AND_RLS_AGAINST_THE_SAME_TABLE` is enforced at compile
  time. The dataplatform's `KairosModelBpa` notebook refreshes on `update --upgrade`.
