### Added
- **Row-level security generated from entitlement tables, per Gold product (DD-263).** A
  product's policy is a `kairos-ext:SecurityPolicy` in `model/security/<product>.ttl` that
  names its product with `kairos-ext:securesProduct`: a product declared in `kairos.yaml`, or a
  domain standing alone. It declares `kairos-ext:EntitlementTable` resources and an
  `identityExpression` (`upn`, `objectId`, `upnOrObjectId`). `emit-gold` then writes real row
  filters: AND across entitlement tables, OR across the target columns of one, a wildcard
  (`*` for text keys; an integer key's own integer wildcard such as `-1`), and an optional
  lookup through a bridge or link table for multi-valued roles. The product gets one role
  (`rolePolicy`, default `Reader`), and each entitlement table ships as a hidden Direct Lake
  table filtered to the user's own rows. Entitlement tables are shared by IRI, so two products
  reading the same domain can have different policies over the same grants. Targets must be
  business keys; surrogate targets, unknown columns, type mismatches, a policy without a
  product, two policies for one product and a policy for an unknown product fail closed. Hubs
  that author no security emit exactly what they emitted before. Guide:
  `docs/toolkit/how-to/secure-a-gold-product.md`; template:
  `model/security/product-security.ttl.template`.
- **Row-level security coverage is proven on the whole product (DD-263).** Every fact and
  bridge must be reached by every entitlement table through active one-to-many
  relationships (`security.uncovered-table`); `kairos-ext:securityProtectedTable` secures a
  dimension too. A measure activating a relationship to a filtered table with
  `USERELATIONSHIP` is refused. Every finding of a product is reported in one run, and an
  uncovered table names the nearest table the filter reaches and the relationship that breaks
  the path (inactive, or pointing the wrong way). The product report records each fact's reach
  path. `compile --check` and `compile --emit` fail on a `security.*` error found when the
  whole product is shaped; other shape findings stay advisory. The guide says how a filter
  travels down a chain of dimensions, and that a fact row with no parent is shown only to a
  user who sees every row of its dimension (verified in Fabric).
- **Secure by design, once enabled (DD-263).** `gold.security: required` in `kairos.yaml`, or
  any file in `model/security/`, enables the security module: every Gold product must then
  have a policy or a reasoned waiver in `kairos.yaml` (`security: {required: false, reason:
  ...}`), else `security.product-undeclared` fails `compile` and `emit-gold`. Hubs that do not
  enable it see no change.
- **Entitlement tables are a dbt source (DD-263).** `compile --emit` writes each passing
  product's `models/gold/security/_<product>_entitlements__sources.yml` (source
  `<product>_entitlements`) under its own manifest, with `not_null`, uniqueness and, per direct
  dimension target, a warn-level `relationships` test, logical only. A warn-level
  `kairos_case_collision` test (new macro `kairos_security_tests.sql`) lists the values of each
  filtered text column that differ only by case, which Power BI treats as one key (#1181).
  `validate-source-bindings` also reads Gold catalogs, so it fails until the dataplatform
  rebinds the source in `_sources.yml`. The dataplatform `CICD.md` gains an "Entitlement
  tables" section: its deploy builds dbt before the model, so a missing entitlement table
  fails the build, not the refresh.
- **Public facts (DD-263).** `kairos-ext:securityPublicTable "<table>: <reason>"` exempts a fact
  or bridge no access rule is about (exchange rates, public calendars) from the coverage
  proof; the reason is required and listed in the product report.
- **Hub status sees row-level security.** The `next` snapshot (schema version 12) reports
  `security_policy_files` and `security_required` for the hub, and proposes an optional
  `review-security`. The hub `AGENTS.md` and the upgrade how-to say where policies live; an
  upgrade never creates them.

### Changed
- **The placeholder security policy is retired (DD-263).** A security term in a domain's
  `<domain>-gold-ext.ttl` now fails with `security.policy-in-domain-extension` instead of being
  read. The DD-113 placeholder terms `entitlementSource`, `identityMapping`, `filterDirection`
  and `securityBinding` (static `RLS` deny-all and `OLS` hidden-column bindings), and the
  domain link `securityPolicy`, fail with `security.retired-term`. `positiveSecurityTest`,
  `negativeSecurityTest`, `securityTestEvidence` and `failClosed` are optional. To adopt: move
  the policy to `model/security/<product>.ttl` and declare its entitlement tables; keep a
  column out of Power BI with `goldExcludeColumn`. The product report's `security` block drops
  `entitlement_source`, `identity_mapping`, `filter_direction` and `bindings`, and the compile
  plan's `gold_status` no longer carries `security`.
- **BPA profile version 4.** `CHECK_IF_DYNAMIC_ROW_LEVEL_SECURITY_(RLS)_IS_NECESSARY` is
  `rejected:DD-263` (dynamic RLS is authored), and
  `AVOID_THE_USERELATIONSHIP_FUNCTION_AND_RLS_AGAINST_THE_SAME_TABLE` is enforced at compile
  time. The dataplatform's `KairosModelBpa` notebook refreshes on `update --upgrade`.
