# DD-263: Dynamic row-level security is generated from entitlement tables, in an optional module

**Status:** Accepted
**Date:** 2026-12-05
**Affects:** `scaffold/kairos-ext.ttl` and its SHACL shapes (`EntitlementTable`,
`EntitlementTarget`, `identityExpression`, `entitlementWildcard`, `entitlementTable`, the
`lookup*` and `entitlement*` terms), `core/projections/dbt/gold_security/` (new subpackage),
`policy_common.py`, `policy_rdf.py`, `gold_tmdl.py` (new leaf modules), `policy_bind.py`,
`policy_normalize.py`, `gold_shape.py`, `gold_render.py`, `core/compiler/kernel.py`. Amends
[DD-113](dd-113-governed-semantic-model-lifecycle.md); restates
[DD-224](dd-224-desktop-is-a-proposal-tool-edits-are-harvested-never-merged.md) for roles; revises the
security dispositions of
[DD-238](dd-238-kairos-owns-a-curated-bpa-profile-and-the-semantic-model-is-best-practice-by-design.md).
**Issue:** #1178 (refines #1177)

### Context

The Gold projection wrote every row-level security binding as `filterExpression: FALSE()`: a
role that hides everything, documented as a placeholder for real logic to be added by hand in
the workspace. The dataplatform deploys the semantic model with fabric-cicd, which replaces the
whole definition, so any role built by hand is wiped on the next deploy. Customers that need
row-level security (a portal where each customer sees only their own shipments, internal users
scoped to a country) had no way to keep it.

DD-113 kept "entitlement provisioning and runtime identity administration out of the toolkit".
That still holds for who is entitled to what. It does not have to hold for the filter
expression that reads those entitlements: the expression depends only on the model's tables and
on where the entitlements are stored, both of which the hub knows.

Row-level security applies to one projection only, the Power BI semantic model. Most hubs never
author it, and the other projections (Silver, dbt, MDM, reports) must not depend on it.

### Decision

**1. An optional module.** Security code lives in the subpackage
`core/projections/dbt/gold_security/` (`security_bind`, `security_normalize`, `security_shape`,
`security_render`). It imports only spec modules and three leaf modules (`policy_common`,
`policy_rdf`, `gold_tmdl`); only `policy_bind`, `policy_normalize`, `gold_shape`, `gold_render`,
`gold_assert`, `render` and `cli/compile.py` may import it
(`tests/test_gold_security_boundary.py`). A hub that authors no security produces
byte-identical output.

**2. Security lives in its own file, and only there.** A domain may carry
`model/extensions/<domain>-security-ext.ttl`. It is the only file security is read from: the
`securityPolicy` link, the `SecurityPolicy` and its entitlement tables, and the
`securityNotRequired` waiver. It is a provenance input (editing it changes `provenance_hash`),
and a `security.*` diagnostic points at it. Security terms in `<domain>-gold-ext.ttl` are not
read; they fail with `security.policy-in-gold-extension`, pointing at the Gold extension,
because a policy dropped silently would ship the product with no row filter. One file gives
security its own reviewers (CODEOWNERS) and one place to look.

**2a. The DD-113 placeholder is retired.** Before this decision a `SecurityPolicy` in the Gold
extension rendered static `securityBinding "Table.column=Role:RLS|OLS"` values: `RLS` a
deny-all `FALSE()` role, `OLS` a hidden column per role, plus the free-text
`entitlementSource`, `identityMapping` and `filterDirection`. No hub used it for access
control. Every policy now generates its row filters from entitlement tables: it needs at least
one `entitlementTable` (`security.entitlement-table-missing`) and an `identityExpression`. The
four placeholder terms are refused with `security.retired-term` and marked `owl:deprecated` in
the vocabulary. Object-level security goes with them; a column that must stay out of Power BI
is excluded from Gold (`goldExcludeColumn`, DD-217) or published in a separate product.

**3. Entitlement tables, declared as structured resources.** A `SecurityPolicy` names an
`identityExpression` (`upn`, `objectId`, `upnOrObjectId`), an optional `entitlementWildcard`
(default `"*"`) and one or more `EntitlementTable`s. Each table gives its schema, name, user
column, key column, key type (`string` or `integer`) and one or more `EntitlementTarget`s. A
target lists `Table.column` references on one Gold table, and may look the key up through
another Gold table (`lookupTable`, `lookupKeyColumn`, `lookupReturnColumn`, optional
`lookupConditionColumn`/`lookupConditionValue`), for a multi-valued role in a bridge or a
one-hop link. No string mini-language: every part fails closed with its own code.

The semantics:

- A target table's filter is the **AND** of every entitlement table that targets it. Within one
  entitlement table, the target's columns are **OR**ed, and the wildcard grants every row
  (string keys only).
- Every role in the policy carries every entitlement filter: roles are unioned, so a role
  without the filter would grant all rows to whoever holds it.
- Each entitlement table is emitted as a hidden Direct Lake table with no relationships, and
  every role filters it to the user's own rows. Hidden is not secured: a user with Build
  permission or an XMLA client can query a hidden table.
- A lookup reads a hidden copy of its Gold table (`security_lookup_<table>`, same Delta entity,
  no relationships), so the lookup is never filtered by the security it computes.
- Role-specific columns (`local_client_code`, `shipper_code`) are the recommended shape. The
  emitter never writes `securityFilteringBehavior: bothDirections`: propagating security through
  a role bridge ORs the roles, which leaks under the wildcard and is slow.

**4. Strict only when enabled.** A hub enables the module by having any `*-security-ext.ttl` or
by setting `gold.security: required` in `kairos.yaml`. Then every Gold product must declare a
policy or "not required" with a reason (`security.product-undeclared`).

**5. Security findings block.** Unlike the advisory model-shape practices, `security.*`
findings fail `emit-gold` always, and fail `compile` on a whole product when all its domains are
compiled in that run. A single-domain compile defers targets outside its shaping, as #1003 does
for calendars, and the render refuses a target that is still deferred.

Compile checks (blocking): `security.identity-expression-missing`,
`security.identity-expression-unknown`, `security.entitlement-table-missing`,
`security.invalid-entitlement-table`, `security.entitlement-target-missing`,
`security.invalid-target`, `security.invalid-lookup`, `security.duplicate-entitlement-table`,
`security.invalid-wildcard`, `security.unlinked-policy`, `security.unknown-target-column`,
`security.surrogate-target`, `security.key-type-mismatch`, `security.lookup-column-unknown`,
`security.entitlement-name-collision`, `security.policy-in-gold-extension`,
`security.retired-term`; and, with coverage, `security.uncovered-table`,
`security.protected-dimension-conflict`, `security.userelationship-conflict`,
`security.product-undeclared`.

A fact or bridge no access rule is about (exchange rates, public calendars) is declared
`securityPublicTable "<table>: <reason>"`: it is exempt from the coverage proof, the reason is
required, and every exemption is listed in the product report. Only an explicit, reviewed
exemption relaxes the proof; nothing is exempt by default except dimensions.

A target must be a business key. A surrogate or generated join key (`{target}_sk`) is rejected
(`security.surrogate-target`): permissions hold business references, so matching them against a
surrogate would compile and silently show nothing.

### Consequences

- The semantic model ships with its security, and a deploy no longer wipes it. Who is entitled
  to what stays outside the toolkit: the dataplatform loads the entitlement tables, and role
  membership is assigned in the workspace (DD-224 still does not harvest roles or members).
- The entitlement tables must live in the same OneLake item as Gold, or behind a shortcut, and
  their schema name must be identical in every environment: `parameter.yml` rewrites the OneLake
  URL, not `schemaName`.
- A hub with security in its Gold extension, or with a placeholder policy, fails `compile`
  until it moves the policy to `<domain>-security-ext.ttl` and declares entitlement tables.
  The diagnostics say which file and which terms. A hub with no security emits what it emitted
  before. The product report's `security` block loses `entitlement_source`,
  `identity_mapping`, `filter_direction` and `bindings`; roles lose the matching annotations.
- Compile checks prove the policy is declared consistently; they cannot prove the engine filters
  as intended. A synthetic dataset with an independent oracle and a dev Fabric run per persona
  and identity path is the evidence for that.
- The emitted entitlement dbt source tests each grant: `not_null` on user and key, uniqueness
  (warn), and a `relationships` test to the dimension a direct single-column target filters
  (warn, wildcard excluded), which finds grants for keys that do not exist.
- **Rejected:** filtering role bridges with bidirectional security filtering (#1177's first
  proposal), for the leak and performance reasons above. A string mini-language for targets.
  Reading a policy from either file, or keeping the placeholder beside the new policy: two
  places and two shapes for one concern, and a placeholder that hid everything was never
  real access control. Keeping OLS: per-role column hiding breaks every visual that uses the
  column for the roles that cannot see it, and nobody asked for it; it can return as its own
  term in the security extension when a hub needs it. Putting the per-table filter summary in
  `ExplainReport`, which would add a key to every hub: it goes into
  `<product>-gold-product.json` only.
