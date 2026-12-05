# Secure a Gold product with row-level security

**Skill:** `kairos-design-gold` (section "Row-level security")

Row-level security (RLS) decides which rows of a Power BI semantic model a user sees. The
toolkit generates it from **entitlement tables**: warehouse tables that list, per user, the
business keys that user may see. The hub declares where those tables are and which Gold
columns they filter; the dataplatform loads them; the workspace admin assigns users to roles.
Who is entitled to what never lives in the hub (DD-263).

Security is optional and applies only to the semantic model. A hub that authors none emits
exactly what it emitted before.

## Why the hub, not the workspace

The dataplatform deploys the semantic model with fabric-cicd, which replaces the whole model
definition. A role built by hand in the workspace is gone after the next deploy. A role the hub
generates ships inside the model package and survives every deploy.

## 1. Decide the access rules with the business

Before writing anything, agree on:

- **The dimensions access depends on**: customer, country, company. Each becomes one entitlement
  table.
- **How dimensions combine.** Two entitlement tables are combined with AND: a user granted
  country `BE` and customer `C042` sees only C042's Belgian rows. A user with a grant on one
  table and nothing on the other sees nothing.
- **Which columns one grant covers.** One grant may cover several columns with OR: a customer
  grant can match the job's local client *or* its controlling customer.
- **The wildcard.** A key value of `*` (configurable) grants every row of that dimension.
- **The identity.** `objectId` (`USEROBJECTID()`, recommended for a portal that embeds reports
  with an effective identity), `upn` (`USERPRINCIPALNAME()`) or `upnOrObjectId` (either matches).

Model the access-relevant relationships as distinct, role-specific columns in Gold
(`local_client_code`, `shipper_code`). Filtering a role bridge with bidirectional security
filtering ORs the roles together: a wildcard on shipper then shows every client's rows.

## 2. Author the policy

Create `model/extensions/<domain>-security-ext.ttl` in **one** domain of the product. It is
read with the domain's Gold extension, so a policy already in `<domain>-gold-ext.ttl` keeps
working; a separate file lets you give security its own reviewers in `CODEOWNERS`:

```text
model/extensions/*-security-ext.ttl  @your-org/data-security
```

```turtle
@prefix job: <https://example.test/ontology/job#> .
@prefix kairos-ext: <https://kairos.cnext.eu/ext#> .

<https://example.test/ontology/job> kairos-ext:securityPolicy job:JobSecurity .

job:JobSecurity a kairos-ext:SecurityPolicy ;
    kairos-ext:rolePolicy "CustomerReader" ;
    kairos-ext:identityExpression "objectId" ;
    kairos-ext:entitlementTable job:CustomerPermissions , job:CountryPermissions ;
    kairos-ext:positiveSecurityTest "customer-reader-sees-own-jobs" ;
    kairos-ext:negativeSecurityTest "customer-reader-sees-no-other-customer" ;
    kairos-ext:securityTestEvidence "security-run:job-access-v1" ;
    kairos-ext:failClosed true .

job:CustomerPermissions a kairos-ext:EntitlementTable ;
    kairos-ext:entitlementSchema "permissions" ;
    kairos-ext:entitlementTableName "CustomerPermissions" ;
    kairos-ext:entitlementUserColumn "user_reference" ;
    kairos-ext:entitlementKeyColumn "customer_reference" ;
    kairos-ext:entitlementTarget [
        kairos-ext:targetColumn "Job.local_client_code" , "Job.controlling_customer_code" ] .

job:CountryPermissions a kairos-ext:EntitlementTable ;
    kairos-ext:entitlementSchema "permissions" ;
    kairos-ext:entitlementTableName "CountryPermissions" ;
    kairos-ext:entitlementUserColumn "user_reference" ;
    kairos-ext:entitlementKeyColumn "country_reference" ;
    kairos-ext:entitlementTarget [ kairos-ext:targetColumn "Job.origin_country_code" ] .
```

The ontology must link the policy with `kairos-ext:securityPolicy`; a policy with entitlement
tables that nothing links fails with `security.unlinked-policy`.

A target names a Gold table by its class local name, its `goldTableName` or its Silver source
model, and a column of it. It must be a **business key**: entitlement tables hold business references, so a surrogate
key (`customer_sk`) is refused with `security.surrogate-target`. If the fact only carries the
surrogate, target the dimension's business key, or use a lookup.

### Multi-valued roles: a lookup

When a job can have several consignees, the consignee is not a column of the job. Look the key
up in the bridge that carries it:

```turtle
job:ConsigneePermissions a kairos-ext:EntitlementTable ;
    kairos-ext:entitlementSchema "permissions" ;
    kairos-ext:entitlementTableName "ConsigneePermissions" ;
    kairos-ext:entitlementUserColumn "user_reference" ;
    kairos-ext:entitlementKeyColumn "party_reference" ;
    kairos-ext:entitlementTarget [
        kairos-ext:targetColumn "Job.job_key" ;
        kairos-ext:lookupTable "JobPartyRole" ;
        kairos-ext:lookupKeyColumn "party_code" ;       # matched against the granted key
        kairos-ext:lookupReturnColumn "job_key" ;       # matched against targetColumn
        kairos-ext:lookupConditionColumn "role_code" ;
        kairos-ext:lookupConditionValue "CONSIGNEE" ] .
```

The lookup reads a hidden copy of the bridge (`security_lookup_<table>`, same Delta table, no
relationships), so the security it computes never filters the lookup itself. The same shape
covers a one-hop link, such as customer → account manager.

### Secure by design: turn on the requirement

Once one product is secured, the others should not ship open by accident. A hub enables the
security module with `gold.security: required` in `kairos.yaml`, and the first
`*-security-ext.ttl` enables it too. From then on every Gold product must either have a
policy or record why every user may see all of its rows:

```yaml
gold:
  security: required
  products:
    - name: reference-catalogue
      domains: [reference-data]
      security: {required: false, reason: "public reference lists, approved by the data owner"}
```

For a product you did not declare in `kairos.yaml` (one domain on its own), put the reason on
that domain's ontology, in its Gold or security extension:

```turtle
<https://example.test/ontology/reference> kairos-ext:securityNotRequired
    "public reference lists, approved by the data owner" .
```

A product with neither fails `compile --check` and `emit-gold` with
`security.product-undeclared`. A hub that never enables the module is never asked.

## 3. What the toolkit generates

`emit-gold` writes, in `roles/security.tmdl`, for every role of the policy:

- one `tablePermission` per target table, the AND of every entitlement table that targets it:

  ```dax
  VAR __allowed_1 =
      CALCULATETABLE (
          VALUES ( 'entitlement_CustomerPermissions'[customer_reference] ),
          'entitlement_CustomerPermissions'[user_reference] = USEROBJECTID ()
      )
  RETURN
      ( "*" IN __allowed_1
          || 'fact_job'[local_client_code] IN __allowed_1
          || 'fact_job'[controlling_customer_code] IN __allowed_1 )
  ```

- a filter on each entitlement table to the user's own rows. The tables are hidden, but hidden is
  not secured: a user with Build permission, or any XMLA client, can query a hidden table.

Each entitlement table becomes a hidden Direct Lake table `entitlement_<name>` with no
relationships. The product report (`<product>-gold-product.json`) carries a `security` block
listing the entitlement tables, their targets and the filtered tables, for review.

Every role carries every entitlement filter. Power BI unions a user's roles, so a role without
the filter would show all rows to whoever holds it.

### Coverage: every fact must be reached

A filter on a table reaches other tables only through active relationships, from the one
side to the many side. When the whole product is shaped (`emit-gold`, or `compile --check`
with every domain of the product), the toolkit proves:

- every **fact and bridge** is reached by **every** entitlement table, since a user's rows are
  the AND of them. A fact no filter reaches would show all its rows to every user
  (`security.uncovered-table`);
- an inactive relationship does not count, and a measure may not activate one to a filtered
  table with `USERELATIONSHIP` (`security.userelationship-conflict`);
- dimensions are public by default. List a dimension that must be secured too in
  `kairos-ext:securityProtectedTable "dim_customer"`; at least one entitlement table must then
  reach it. A protected dimension may not filter a table whose target ORs several columns,
  because the two would be ANDed (`security.protected-dimension-conflict`).

A single-domain compile cannot see the rest of the product, so it defers what it cannot
check and lists it; the whole-product check then fails the compile on any `security.*` error.

## 4. Deliver the entitlement tables

The entitlement tables must sit **in the same OneLake item as Gold** (the warehouse or lakehouse
the model's Direct Lake expression points at), or behind a shortcut there, under the schema you
declared. The schema name must be **the same in every environment**: deploy parameterisation
rewrites the OneLake URL, not the schema.

Keep each table to the user column, the key column and nothing else; one row per user and key;
`*` for "all". Power BI compares text **case-insensitively**: a grant for `be` also shows `BE`
rows, and two business keys that differ only by case are one key to the filter. If your keys
can collide that way, make them unique ignoring case before they reach Gold. If a table is missing, the whole Direct Lake model fails to refresh, so load
them before the first deploy.

## 5. Assign members and test

Roles ship without members. After the first deploy, the workspace admin adds users or groups to
each role. RLS applies only to workspace **Viewers** (and to people the model or app is shared
with); Contributors, Members and Admins see every row. Give filtered users no Build permission
unless they need it: with Build they can query the model directly, which is why the entitlement
tables are filtered as well as hidden.

Test each persona before go-live: a global user (`*`), a user with no rows, a user granted one
dimension only (sees nothing under AND), and a portal user through the embed token.

## Fixing a failure

Every `security.*` finding blocks `emit-gold` and points at the file that declares the policy.
The full list is in the
[quality policies](https://github.com/Cnext-eu/kairos-ontology-toolkit/blob/main/docs/dev/quality-policies.md#44-security-rlsols--dd-113).
The common ones:

| Code | Fix |
|---|---|
| `security.unknown-target-column` | the target names a table or column the product does not emit; check `goldTableName` and the column name |
| `security.surrogate-target` | target the business-key column, not `<x>_sk` |
| `security.key-type-mismatch` | set `entitlementKeyType "integer"` or target a text column |
| `security.double-rls` | a table has both a placeholder `securityBinding ... :RLS` and an entitlement filter; remove the binding |
| `security.unlinked-policy` | add `<ontology IRI> kairos-ext:securityPolicy <policy>` |
| `security.uncovered-table` | target the fact, or a dimension related to it by an active relationship, in the entitlement table the message names |
