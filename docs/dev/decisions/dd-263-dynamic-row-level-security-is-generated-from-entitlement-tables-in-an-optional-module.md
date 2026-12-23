# DD-263: Dynamic row-level security is generated from entitlement tables, in an optional module

**Status:** Accepted (§2a amended by [DD-266](dd-266-semantic-model-assets-are-authored-per-gold-product-not-per-domain.md))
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
`security_render`, `security_coverage`, `security_sources`, `security_declared`). It imports only
spec modules and three leaf modules (`policy_common`, `policy_rdf`, `gold_tmdl`); only the
modules `tests/test_gold_security_boundary.py` lists may import it
(`tests/test_gold_security_boundary.py`). A hub that authors no security produces
byte-identical output.

**2. Security belongs to the Gold product, and lives in `model/security/`.** Security applies
per product, and a domain may be read by several products (`gold.shared_domains`) that need
different rules, so a policy cannot hang off a domain. Every `.ttl` under the hub-level folder
`model/security/` is read as one graph; a `SecurityPolicy` names its product with
`kairos-ext:securesProduct`: a product declared in `kairos.yaml`, or a domain standing alone
as its own product. One policy per product (`security.duplicate-product-policy`); exactly one
product per policy (`security.policy-without-product`); a name the hub has no product for is
refused (`security.unknown-product`). `EntitlementTable`s are resources, so several products'
policies can link one. Waivers live only in `kairos.yaml`. The folder is read by the product
stage (`emit-gold`, and the product check of `compile --check` and `compile --emit`), not by a
domain's compile, and a `security.*` diagnostic names the policy file. Security in a domain
file is not read: any security term in `<domain>-gold-ext.ttl`, or a `<domain>-security-ext.ttl`
left in place, fails with `security.policy-in-domain-extension`, because a policy dropped
silently would ship the product with no row filter. One folder gives security its own
reviewers (CODEOWNERS) and one place to look.

*Amended 2026-12-06 (#1178 review).* The first version read a `<domain>-security-ext.ttl` in
one domain of the product, linked with `securityPolicy`, with a `securityNotRequired` waiver.
A hub with three products sharing most domains could not author a policy all of them accept.
Both terms are retired (`owl:deprecated`, `security.retired-term`); the release that first
ships DD-263 ships this form, so no hub has the old one.

**2a. The DD-113 placeholder is retired.** Before this decision a `SecurityPolicy` in the Gold
extension rendered static `securityBinding "Table.column=Role:RLS|OLS"` values: `RLS` a
deny-all `FALSE()` role, `OLS` a hidden column per role, plus the free-text
`entitlementSource`, `identityMapping` and `filterDirection`. No hub used it for access
control. Every policy now generates its row filters from entitlement tables: it needs at least
one `entitlementTable` (`security.entitlement-table-missing`) and an `identityExpression`. The
four placeholder terms are refused with `security.retired-term` and marked `owl:deprecated` in
the vocabulary. Object-level security goes with them; a column that must stay out of Power BI
is excluded from Gold (`goldExcludeColumn`, DD-217) or published in a separate product.

*Amended 2026-12-11 (#1211, DD-266).* "Published in a separate product" is now also possible on a shared domain: a product selects what its semantic model holds in its product file. Selection keeps a column out of the model, not out of the Gold table, which a workspace Viewer still reads over the SQL endpoint until the model reads through a fixed-identity connection (#1200 part C).

*Superseded 2026-12-08 (#1194).* Point 3 and the semantics below describe **entitlement
tables**, which
[DD-265](dd-265-row-level-security-is-generated-from-grant-tables-or-across-grants-and-inside-one.md)
replaced with **grant tables**: one row per grant, OR across a user's grants and AND inside
one. An entitlement table is a grant table with one dimension and keeps its set-based filter
and its lookups; the vocabulary, the dbt source name, the hidden table names and the
`entitlement-*` diagnostic codes changed, and a blank key no longer matches a blank column.
The rest of this decision (the optional module, one policy per product in `model/security/`,
one role, hidden and filtered tables, the coverage proof, public tables) stands, reading
"grant table" for "entitlement table".

**3. Entitlement tables, declared as structured resources.** A `SecurityPolicy` names an
`identityExpression` (`upn`, `objectId`, `upnOrObjectId`), an optional `entitlementWildcard`
(default `"*"`), one or more `EntitlementTable`s, and optionally its one role (`rolePolicy`,
default `Reader`) and test labels and evidence, which only reach the product report. Each table gives its schema, name, user
column, key column, key type (`string` or `integer`) and one or more `EntitlementTarget`s. A
target lists `Table.column` references on one Gold table, and may look the key up through
another Gold table (`lookupTable`, `lookupKeyColumn`, `lookupReturnColumn`, optional
`lookupConditionColumn`/`lookupConditionValue`), for a multi-valued role in a bridge or a
one-hop link. No string mini-language: every part fails closed with its own code.

*Amended 2026-12-06 (#1189).* A lookup target may list several target columns, all on one
table, like a direct target. The lookup's returned values are computed once and each column
is tested against them; the tests are ORed. Every target column must have the return column's
type (`security.key-type-mismatch`). The first version allowed one column, so an OR over a
looked-up key (a staff member who is a job's local client **or** its controlling customer)
needed an extra dbt model and Gold bridge that pre-joined the two.

The semantics:

- A target table's filter is the **AND** of every entitlement table that targets it. Within one
  entitlement table, the target's columns are **OR**ed, and the wildcard grants every row. A
  text key takes the policy's wildcard; an `EntitlementTable` may declare its own, and an
  integer key has one only when its table declares an integer literal (`-1`).
- A policy generates **one role**. Roles are unioned, so every role would have to carry every
  filter and a second role could never differ; several groups are assigned to the one role
  (`security.several-roles`). `failClosed` is optional and can only be `true`.
- Each entitlement table is emitted as a hidden Direct Lake table with no relationships, and
  the role filters it to the user's own rows. Hidden is not secured: a user with Build
  permission or an XMLA client can query a hidden table.
- A lookup reads a hidden copy of its Gold table (`security_lookup_<table>`, same Delta entity,
  no relationships), so the lookup is never filtered by the security it computes.
- Role-specific columns (`local_client_code`, `shipper_code`) are the recommended shape. The
  emitter never writes `securityFilteringBehavior: bothDirections`: propagating security through
  a role bridge ORs the roles, which leaks under the wildcard and is slow.

**4. Strict only when enabled.** A hub enables the module by having any `model/security/*.ttl`
or by setting `gold.security: required` in `kairos.yaml`. Then every Gold product must have a
policy or a reasoned waiver in `kairos.yaml` (`security.product-undeclared`), not both
(`security.conflicting-declaration`).

**5. Security findings block, all of them at once.** Unlike the advisory model-shape practices,
`security.*` findings fail `emit-gold` always, and fail `compile --check` and `compile --emit`
on a whole product when all its domains are compiled in that run. Shaping, coverage and policy
normalization check every item and report every finding together. An uncovered fact names the
nearest table the filter reaches and the relationship that breaks the path (inactive, or
pointing the wrong way), and the product report records each fact's reach path.

**6. The entitlement source is the product's.** `compile --emit` writes each passing product's
dbt source to `models/gold/security/_<product>_entitlements__sources.yml` under its own
manifest (`.kairos-compile-manifest.gold-security.json`), so it is named after the product,
never a domain, and goes when the product loses its policy.

Compile checks (blocking): `security.identity-expression-missing`,
`security.identity-expression-unknown`, `security.entitlement-table-missing`,
`security.invalid-entitlement-table`, `security.entitlement-target-missing`,
`security.invalid-target`, `security.invalid-lookup`, `security.duplicate-entitlement-table`,
`security.invalid-wildcard`, `security.unknown-target-column`, `security.surrogate-target`,
`security.key-type-mismatch`, `security.lookup-column-unknown`,
`security.entitlement-name-collision`, `security.policy-in-domain-extension`,
`security.retired-term`, `security.policy-without-product`, `security.unknown-product`,
`security.duplicate-product-policy`, `security.several-roles`, `security.invalid-role`,
`security.not-fail-closed`; and, with coverage, `security.uncovered-table`,
`security.protected-dimension-conflict`, `security.userelationship-conflict`,
`security.product-undeclared`, `security.conflicting-declaration`.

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
- A hub with security in a domain file, or with a placeholder policy, fails `compile` until it
  moves the policy to `model/security/<product>.ttl` and declares entitlement tables.
  The diagnostics say which file and which terms. A hub with no security emits what it emitted
  before. The product report's `security` block loses `entitlement_source`,
  `identity_mapping`, `filter_direction` and `bindings`; roles lose the matching annotations.
- Compile checks prove the policy is declared consistently; they cannot prove the engine filters
  as intended. A synthetic dataset with an independent oracle and a dev Fabric run per persona
  and identity path is the evidence for that.
- The emitted entitlement dbt source tests each grant: `not_null` on user and key, uniqueness
  (warn), and a `relationships` test to the dimension a direct single-column target filters
  (warn, wildcard excluded), which finds grants for keys that do not exist. The dataplatform's
  deploy runs the environment's `dbt build` before it deploys the model, so a missing
  entitlement table fails the build rather than the Direct Lake refresh.
- Power BI compares text case-insensitively, so keys differing only by case are one key to the
  filter. A uniqueness test on `lower(column)` would be wrong for a non-key target (a country
  is not unique in a client dimension). Instead the entitlement source carries a warn-level
  `kairos_case_collision` test (#1181) on every compared column of a text key: a direct
  target's columns and a lookup's key column, each once per product. It returns each value
  spelled more than one way. The macro ships in the package's macro pack.
- **Rejected:** filtering role bridges with bidirectional security filtering (#1177's first
  proposal), for the leak and performance reasons above. A string mini-language for targets.
  Reading a policy from either file, or keeping the placeholder beside the new policy: two
  places and two shapes for one concern, and a placeholder that hid everything was never
  real access control. Keeping OLS: per-role column hiding breaks every visual that uses the
  column for the roles that cannot see it, and nobody asked for it; it can return as its own
  term in a security policy when a hub needs it. Defaults for identity, schema and user column
  in `kairos.yaml` (#1178 review): two sources of truth for one table, and the identity is per
  product already. Several roles per policy: they could never differ. Putting the per-table
  filter summary in
  `ExplainReport`, which would add a key to every hub: it goes into
  `<product>-gold-product.json` only.

## Amendment (#1200): the access model

The decision generated the filters and said nothing about how a user reaches the model. A run
with a user without admin rights (2026-12-08) showed that this is where the security is
decided. A Direct Lake model as deployed reads OneLake with the viewer's identity. A filtered
user then cannot open the model without read access to the warehouse, and with that access (a
workspace Viewer has it on the SQL endpoint) reads every row and every grant, past the
filters. Row-level security therefore requires a connection with a fixed identity, single
sign-on off, and users who hold the model, report or app and nothing else. With that, the same
user saw exactly the rows of its grants, and an embed token with an effective identity, which
single sign-on refuses, was accepted.

The how-to (step 5) and the dataplatform's `CICD.md` state this as a requirement. The toolkit
does not yet declare or deploy the connection; that, and which identity it should be (a
workspace identity could not read the warehouse in the run), is open in #1200. The figures are
in `tests/rls_synthetic/fabric/README.md`.

## Amendment (#1200): lookup copies are filtered too

The role filtered each grant table because hidden is not secured, but not the
`security_lookup_*` copies: a user with Build permission could read the key, return and
condition columns of every row, usually of a bridge that is itself secured.

Each copy now has a row filter: its key is one of the user's usable granted values and the
lookup's condition holds, ORed over every list that reads the copy. These are exactly the rows
the lookups read, so no filter on a Gold table changes, whether or not the engine applies the
copy's filter while it evaluates another table's.

The issue proposed to show the whole copy to a user who holds the wildcard. Rejected: the
wildcard passes the target's test before any lookup, so those rows are never needed, and with
several grant tables such a user can still be restricted by another one. The product report
lists the copies under `filtered_lookups`.
