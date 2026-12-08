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
- **The wildcard.** A key value of `*` (configurable) grants every row of that dimension. An
  integer key has none unless you give its entitlement table one, such as `-1`.
- **The identity.** `objectId` (`USEROBJECTID()`, recommended for a portal that embeds reports
  with an effective identity), `upn` (`USERPRINCIPALNAME()`) or `upnOrObjectId` (either matches).

Model the access-relevant relationships as distinct, role-specific columns in Gold
(`local_client_code`, `shipper_code`). Filtering a role bridge with bidirectional security
filtering ORs the roles together: a wildcard on shipper then shows every client's rows.

### How AND and OR combine

Four rules decide what a user sees. Each is shown below on the same five jobs.

| Rule | Where | Meaning |
|---|---|---|
| **OR** between a user's rows | one entitlement table | The user's rows are a list: any value in it matches. |
| **AND** between tables | entitlement tables and grant tables of one policy | A row must pass every table. No row in one of them: nothing. |
| **OR** between columns | the `targetColumn` values of one target or dimension | The value may match any of the columns. |
| **OR** between grants, **AND** inside a grant | one grant table | Any one grant must match, on every one of its columns. |

| Job | Company | Mode | Client | Controlling customer |
|---|---|---|---|---|
| J1 | BE | ROAD | C1 | C9 |
| J2 | BE | RAIL | C2 | C1 |
| J3 | US | ROAD | C1 | C3 |
| J4 | US | RAIL | C3 | C3 |
| J5 | FR | SEA | C2 | C2 |

**1. Several rows in one entitlement table: a list (OR).**

| CompanyPermissions | |
|---|---|
| anna | BE |
| anna | US |

Anna sees the jobs of BE **or** US: J1, J2, J3, J4.

**2. Two entitlement tables: both must grant (AND).**

| CompanyPermissions | | | ModePermissions | |
|---|---|---|---|---|
| anna | BE | | anna | ROAD |
| anna | US | | carl | RAIL |
| bob | BE | | | |
| carl | * | | | |

- Anna: company in {BE, US} **and** mode in {ROAD}: J1, J3.
- Bob: a company grant but no mode grant: **nothing**. A table with no row for the user
  closes everything; to leave a dimension open, give the wildcard.
- Carl: every company (`*`) **and** mode RAIL: J2, J4.

**3. Several columns in one target: either may match (OR).**

`CustomerPermissions` targets `Job.local_client_code` and `Job.controlling_customer_code`.
Dora is granted customer C1. She sees the jobs where C1 is the client **or** the controlling
customer: J1, J3 (client) and J2 (controlling customer). With a company grant for BE as well,
the two tables are ANDed: J1, J2.

**4. Where entitlement tables stop: combinations.**

Eve should see **road jobs of BE** and **rail jobs of US**: J1 and J4. Entitlement tables
can only hold the two lists:

| CompanyPermissions | | | ModePermissions | |
|---|---|---|---|---|
| eve | BE | | eve | ROAD |
| eve | US | | eve | RAIL |

Company in {BE, US} **and** mode in {ROAD, RAIL} is every combination of the two lists: J1,
J2, J3, J4. Rail jobs of BE (J2) and road jobs of US (J3) are shown although nobody granted
them. The tables have lost which company goes with which mode.

A grant table keeps them together, one row per grant:

| StaffGrants | grant | company | mode |
|---|---|---|---|
| eve | 1 | BE | ROAD |
| eve | 2 | US | RAIL |

Grant 1 (BE **and** ROAD) **or** grant 2 (US **and** RAIL): J1, J4.

**5. Grants that leave different columns open.**

Fay should see **everything of BE** and **every sea job**: J1, J2, J5.

| StaffGrants | grant | company | mode |
|---|---|---|---|
| fay | 1 | BE | * |
| fay | 2 | * | SEA |

Grant 1 matches J1 and J2; grant 2 matches J5. In entitlement tables the same access cannot be
written at all: with the wildcards it reads company in {BE, `*`} and mode in {`*`, SEA}, which
is every job; without them it reads company BE and mode SEA, which is no job here.

**6. A grant table and an entitlement table together: AND.**

Eve's two grants from example 4, plus `CustomerPermissions` granting her customer C1. She
must pass both: of J1 and J4, only J1 has C1. A policy can link several grant tables too;
each is one more condition.

**7. When it is not a grant table: every combination.**

Gus is granted (BE, ROAD), (BE, RAIL), (US, ROAD) and (US, RAIL). That is every combination
of two companies and two modes, so nothing is lost by writing it as two lists: company in {BE,
US} and mode in {ROAD, RAIL}, four rows in two entitlement tables, as in example 2. Use a
grant table only when the grants are **not** every combination. An access application that
writes thousands of grants for one user has usually written out such a product.

**Blank is never "any".** A grant (BE, *blank*) gives nothing: only the wildcard opens a
column. The same holds for an entitlement table: no row is no access.

Put together, a row is visible when:

```text
    every entitlement table grants it        (AND between tables)
        = one of the user's keys, or the wildcard, matches
          one of the target's columns        (OR between rows, OR between columns)
AND every grant table grants it              (AND between tables)
        = at least one of the user's grants  (OR between grants)
          matches on all of its columns      (AND inside a grant)
```

| You need | Use |
|---|---|
| One dimension, or several that every user needs together | one entitlement table per dimension |
| "Client or controlling customer" | several `targetColumn` values on one target |
| Combinations that go together (BE with road, US with rail) | a grant table |
| Grants that leave different columns open (all of BE, plus all sea) | a grant table |
| Every combination of a few lists | entitlement tables, not a grant table |

## 2. Author the policy

Security belongs to a **Gold product**, not to a domain: two products can read the same
domain and need different rules. Each product's policy is a file in the hub-level folder
`model/security/`, conventionally `model/security/<product>.ttl`, and names its product with
`kairos-ext:securesProduct`. The product is one declared in `kairos.yaml` (`gold.products`),
or a domain standing alone under its own name. Every `.ttl` in the folder is read as one
graph, and security is read from nowhere else: a security term in a domain's
`<domain>-gold-ext.ttl` fails with `security.policy-in-domain-extension`. The separate folder
lets you give security its own reviewers in `CODEOWNERS`:

```text
model/security/  @your-org/data-security
```

```turtle
@prefix sec: <https://example.test/security#> .
@prefix kairos-ext: <https://kairos.cnext.eu/ext#> .

sec:OperationsSecurity a kairos-ext:SecurityPolicy ;
    kairos-ext:securesProduct "operations" ;
    kairos-ext:identityExpression "objectId" ;
    kairos-ext:entitlementTable sec:CustomerPermissions , sec:CountryPermissions .

sec:CustomerPermissions a kairos-ext:EntitlementTable ;
    kairos-ext:entitlementSchema "permissions" ;
    kairos-ext:entitlementTableName "CustomerPermissions" ;
    kairos-ext:entitlementUserColumn "user_reference" ;
    kairos-ext:entitlementKeyColumn "customer_reference" ;
    kairos-ext:entitlementTarget [
        kairos-ext:targetColumn "Job.local_client_code" , "Job.controlling_customer_code" ] .

sec:CountryPermissions a kairos-ext:EntitlementTable ;
    kairos-ext:entitlementSchema "permissions" ;
    kairos-ext:entitlementTableName "CountryPermissions" ;
    kairos-ext:entitlementUserColumn "user_reference" ;
    kairos-ext:entitlementKeyColumn "country_reference" ;
    kairos-ext:entitlementTarget [ kairos-ext:targetColumn "Job.origin_country_code" ] .
```

- **One policy per product.** Two policies naming the same product fail with
  `security.duplicate-product-policy`; a name no product has fails with
  `security.unknown-product`.
- **Entitlement tables are shared.** An `EntitlementTable` is a resource: another product's
  policy can link `sec:CustomerPermissions` too, and each product resolves the targets
  against its own tables.
- **One role.** The policy generates one role, named by the optional `kairos-ext:rolePolicy`
  (default `Reader`). Power BI unions a user's roles, so a second role would have to carry
  every filter too and could never differ; assign several groups to the one role instead.
  More than one value fails with `security.several-roles`.
- **Labels are optional.** `positiveSecurityTest`, `negativeSecurityTest` and
  `securityTestEvidence` are carried into the product report when you give them. A generated
  policy always fails closed; `failClosed`, when written, must be `true`.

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

A lookup target can list several columns of one table, like a direct target: a row is visible
when **any** of them holds a value the lookup returns. For an account manager who should see
the jobs of the customers they manage, whether the customer is the job's local client or its
controlling customer:

```turtle
kairos-ext:entitlementTarget [
    kairos-ext:targetColumn "Job.job_local_client_party_reference" ,
        "Job.job_controlling_customer_party_reference" ;
    kairos-ext:lookupTable "PartyStaffRole" ;
    kairos-ext:lookupKeyColumn "staff_reference" ;   # the granted key: the staff member
    kairos-ext:lookupReturnColumn "party_reference" ; # the customers they manage
    kairos-ext:lookupConditionColumn "staff_role_code" ;
    kairos-ext:lookupConditionValue "ACT" ] .
```

Every target column must have the return column's type. Do not also protect a dimension that
filters this table: its filter is ANDed with the OR and hides the rows the OR grants
(`security.protected-dimension-conflict`).

### Integer keys

A text key gets the policy's wildcard (`*` unless `entitlementWildcard` says otherwise). An
integer key gets none, because `"*"` is not an integer: give its entitlement table its own
integer wildcard when the business wants one.

```turtle
sec:CompanyPermissions a kairos-ext:EntitlementTable ;
    kairos-ext:entitlementKeyType "integer" ;
    kairos-ext:entitlementWildcard "-1" ;      # -1 grants every company
    # ... schema, table, columns, target as above
    .
```

A non-integer wildcard on an integer key fails with `security.invalid-wildcard`.

### Several grants per user: a grant table

Entitlement tables are ANDed, one per dimension. That cannot say "road jobs of company BE,
**and** rail jobs of company US": per dimension it becomes company in {BE, US} and mode in
{ROAD, RAIL}, which also shows rail jobs of BE and road jobs of US. Grants that leave different
columns open ("everything of BE", "every SEA job") become everything. When the access
application stores **grants**, one row per grant with one column per dimension, declare that
table as a `GrantTable`:

```turtle
sec:SalesSecurity a kairos-ext:SecurityPolicy ;
    kairos-ext:securesProduct "sales" ;
    kairos-ext:identityExpression "objectId" ;
    kairos-ext:grantTable sec:StaffGrants .

sec:StaffGrants a kairos-ext:GrantTable ;
    kairos-ext:grantSchema "permissions" ;
    kairos-ext:grantTableName "StaffGrants" ;
    kairos-ext:grantUserColumn "user_reference" ;
    kairos-ext:grantIdColumn "grant_id" ;
    kairos-ext:grantDimension
      [ kairos-ext:grantColumn "company_reference" ;
        kairos-ext:targetColumn "Job.company_code" ] ,
      [ kairos-ext:grantColumn "branch_reference" ;
        kairos-ext:targetColumn "Job.branch_code" ] ,
      [ kairos-ext:grantColumn "party_reference" ;
        kairos-ext:targetColumn "Job.local_client_code" , "Job.controlling_customer_code" ] .
```

| user | grant_id | company_reference | branch_reference | party_reference |
|---|---|---|---|---|
| anna | 1 | ACME BE | * | * |
| anna | 2 | ACME US | HOU | * |

Anna sees every job of ACME BE and the Houston jobs of ACME US, and nothing else of ACME US.
The rules:

- A row is visible when **any** of the user's grants matches it on **every** dimension.
- **Only the wildcard means "any value"** (`*`, or the dimension's own `grantWildcard`;
  an integer dimension must declare an integer one). **A blank or null is not "any"**: that
  grant gives nothing, and `dbt build` warns about it. Never load "no restriction" as an
  empty value.
- A grant with the wildcard in every dimension sees everything. No grant sees nothing.
- **Every dimension is a column of the same Gold table** (here `Job`), because a grant is
  matched on one row. Facts and bridges follow through relationships, as for any target.
  See "The one-row rule" below for a value that lives on another table.
- A policy can link grant tables and entitlement tables together; they are ANDed.
- A grant change is live, like an entitlement table: nothing is built in dbt.
- `grantIdColumn` is optional. It is only used by the source test for duplicate grants;
  without it the whole row must be unique.
- **A grant table with one dimension is a plain list of values per user**, which is what an
  entitlement table is. It gets the same set-based filter, and a blank value in the list
  is ignored.

Two things to check before choosing a grant table:

- **Is it really a list of grants, or a cross product?** Three companies, each with the same
  thirty countries, written as ninety rows, is one entitlement table for company and one for
  country. A grant table is for sets that are *not* every combination. Keep it to a few
  grants per user; a user with hundreds on a table of millions of rows should be measured.
- **Do the grants carry a report or scope name?** Load one scope's grants into a grant table.
  Every report's grants together give a user who is open on one report everything on all.

### The one-row rule: what a grant with several conditions can read

A grant with several conditions is checked against **one row of one Gold table**. Every
condition must therefore be a column of that row.

| Grant table has | A dimension may be | How it is checked |
|---|---|---|
| one dimension (a list) | a column, **or a lookup** through another table | as a set: the user's values are read once |
| several dimensions | **a column of the target table only** | row by row: each of the user's grants against each row |

A lookup beside another dimension is refused with
`security.grant-lookup-with-other-dimensions`. This is a deliberate limit, not a missing
detail: see "Why" below.

**What to do when a value lives on another table.** Take a job whose transport mode sits on
its consignments, and a grant "company BE, mode ROAD".

1. **Bring the value onto the target table in Gold.** If a job has one mode, add
   `mode_code` to the job table and use it as a direct column. This is the recommended
   route: the grant stays exact, and the filter stays simple and fast.

   ```turtle
   [ kairos-ext:grantColumn "mode_reference" ;
     kairos-ext:targetColumn "Job.mode_code" ]
   ```

2. **If the value is several-per-row and must stay a lookup**, give it a grant table of its
   own, with that one dimension:

   ```turtle
   sec:ModeList a kairos-ext:GrantTable ;
       kairos-ext:grantSchema "permissions" ;
       kairos-ext:grantTableName "ModePermissions" ;
       kairos-ext:grantUserColumn "user_reference" ;
       kairos-ext:grantDimension
         [ kairos-ext:grantColumn "mode_reference" ;
           kairos-ext:targetColumn "Job.job_key" ;
           kairos-ext:lookupTable "Consignment" ;
           kairos-ext:lookupKeyColumn "transport_mode_code" ;
           kairos-ext:lookupReturnColumn "job_key" ] .
   ```

   Know what this costs. The two tables are **ANDed**, so the mode is no longer kept
   together with the other conditions. A user granted "BE with ROAD" and "US with RAIL"
   gets company in {BE, US} from one table and mode in {ROAD, RAIL} from the other, and
   sees BE with RAIL too: the leak of example 4 in "How AND and OR combine", for that one
   dimension. Use this only for a dimension that is independent of the others, where every
   user's modes apply to all of their companies.

**Why a lookup is not allowed inside a multi-condition grant.** Two reasons:

- **Cost.** A list is looked up once, as a set, however long it is. Inside a grant with
  several conditions, the lookup would have to run for every row of the target table and for
  every one of the user's grants. On a table of two million jobs and a user with fifty
  grants that is a hundred million lookups the first time the user touches the table, where
  a direct column costs a comparison.
- **Correctness.** Two looked-up conditions through the same table must hold on the *same*
  lookup row: "mode AIR and origin BE" means one consignment that is both, not an AIR
  consignment and another one from BE. That rule is easy to get subtly wrong, and wrong
  here means showing rows nobody granted.

**Possible later.** Lookups inside a multi-condition grant can be added if a hub has
several-per-row values that must stay combined with other conditions and cannot be modelled
as columns. It would come with that performance cost, and would first have to be measured
on a real model with realistic grant counts. Until then, model the value as a column.

### One grant table, several filtered tables

Facts follow their dimension through relationships, so a grant table usually filters one
table. Sometimes a second table carries the same columns and is not related to the first: a
claim that repeats the job's company and branch. Give every dimension one `grantTarget` per
table, instead of a `targetColumn` of its own:

```turtle
sec:StaffGrants a kairos-ext:GrantTable ;
    kairos-ext:grantSchema "permissions" ;
    kairos-ext:grantTableName "StaffGrants" ;
    kairos-ext:grantUserColumn "user_reference" ;
    kairos-ext:grantDimension
      [ kairos-ext:grantColumn "company_reference" ;
        kairos-ext:grantTarget [ kairos-ext:targetColumn "Job.company_code" ] ,
                               [ kairos-ext:targetColumn "Claim.job_company_code" ] ] ,
      [ kairos-ext:grantColumn "branch_reference" ;
        kairos-ext:grantTarget [ kairos-ext:targetColumn "Job.branch_code" ] ,
                               [ kairos-ext:targetColumn "Claim.job_branch_code" ] ] .
```

Each table gets the same rule on its own columns: a claim is visible when any of the user's
grants matches the claim's company and branch. The one-row rule applies per table, so
**every dimension must be on every table** (`security.grant-dimension-table-mismatch`): a
grant that names a client cannot filter a claim table that has no client column. Write the
target on the dimension or as `grantTarget` nodes, not both.

### Secure by design: turn on the requirement

Once one product is secured, the others should not ship open by accident. A hub enables the
security module with `gold.security: required` in `kairos.yaml`, and the first file in
`model/security/` enables it too. From then on every Gold product must either have a policy
or record why every user may see all of its rows:

```yaml
gold:
  security: required
  products:
    - name: reference-catalogue
      domains: [reference-data]
      security: {required: false, reason: "public reference lists, approved by the data owner"}
```

A waiver lives only in `kairos.yaml`. To waive a domain that stands alone as its own
product, declare it as a product there (`name` and `domains: [<domain>]`) with the reason. A
product with a policy and a waiver fails with `security.conflicting-declaration`; one with
neither fails with `security.product-undeclared`. A hub that never enables the module is never
asked.

## 3. What the toolkit generates

`emit-gold` writes, in `roles/security.tmdl`, one role with:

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
for review: the role, the policy file, the entitlement tables with their targets and
wildcards, the filtered tables, the public tables, and under `coverage` the path each
entitlement filter takes to every fact and bridge.

### Coverage: every fact must be reached

A filter on a table reaches other tables only through active relationships, from the one
side to the many side. When the whole product is shaped (`emit-gold`, or `compile --check` and
`compile --emit` with every domain of the product), the toolkit proves:

- every **fact and bridge** is reached by **every** entitlement table, since a user's rows are
  the AND of them. A fact no filter reaches would show all its rows to every user
  (`security.uncovered-table`);
- an inactive relationship does not count, and a measure may not activate one to a filtered
  table with `USERELATIONSHIP` (`security.userelationship-conflict`);
- dimensions are public by default. List a dimension that must be secured too in
  `kairos-ext:securityProtectedTable "dim_customer"`; at least one entitlement table must then
  reach it. A protected dimension may not filter a table whose target ORs several columns,
  because the two would be ANDed (`security.protected-dimension-conflict`).

Every finding of a product is reported in one run, not only the first. For an unreached fact
the message names the nearest table the filter does reach, the path to it, and the
relationship that breaks it: inactive, or pointing the wrong way (the filter only flows from
the one side to the many side). A domain's own compile does not read the policy; the
whole-product check fails the run on any `security.*` error.

A filter travels down as many relationships as the chain has: a target on `dim_country`
reaches `fact_invoice` through `dim_client` when `dim_client` points at `dim_country` and the
fact at `dim_client`. A fact row whose key matches no dimension row (an orphan, loaded with
`missingParent: "null"`) hangs off Power BI's blank row. The blank row survives only a filter
that keeps every real row of its table, so a user who sees every row of the dimension (the
wildcard on every entitlement table) also sees the orphans, and any user restricted in any
way does not. Verified in Fabric. If a restricted user must see such rows, give them a parent
upstream (`missingParent: unknown-member`, or fix the source) and grant it.

### A fact nobody's access depends on: `securityPublicTable`

Some facts carry no data any access rule is about: daily exchange rates, a calendar of public
holidays, a capacity plan per terminal. The customer filter can never reach them, because they
have no customer, and the coverage proof would block the product. Declare them public, with the
reason, on the policy:

```turtle
job:JobSecurity
    kairos-ext:securityPublicTable "fact_exchange_rate: published daily rates, no customer data" ,
        "fact_terminal_capacity: capacity per terminal, approved for all readers by the data owner" .
```

- The value is `"<table>: <reason>"`; the table is a Gold table name, class local name or Silver
  source model, and the reason is required (`security.invalid-public-table`). Write who decided
  and why: the reason is what a reviewer reads.
- Only a fact or a bridge can be public. A dimension is public already unless it is protected,
  and a table that is also an entitlement target cannot be public: it is filtered or public,
  not both.
- It exempts the table from the coverage proof; it does not remove a filter. If a secured table
  still reaches it through an active relationship, Power BI filters it anyway.
- Every exemption is listed under `security.public_tables` in `<product>-gold-product.json`, so
  review it there.

## 4. Deliver the entitlement tables

The entitlement tables must sit **in the same OneLake item as Gold** (the warehouse or lakehouse
the model's Direct Lake expression points at), or behind a shortcut there, under the schema you
declared. The schema name must be **the same in every environment**: deploy parameterisation
rewrites the OneLake URL, not the schema.

Keep each table to the user column, the key column and nothing else; one row per user and key;
`*` for "all". Power BI compares text **case-insensitively**: a grant for `be` also shows `BE`
rows, and two business keys that differ only by case are one key to the filter. The
entitlement source carries a warn-level `kairos_case_collision` test for every column a filter
compares (a target column, or a lookup's key column): `dbt build` lists each value spelled more
than one way. If those spellings are different things, make them unique ignoring case before
they reach Gold. On a warehouse with a case-insensitive collation the test cannot see them, and
neither can a join there.

A missing table fails the refresh of the whole Direct Lake model. The dataplatform's deploy
catches it earlier: it runs the target environment's `dbt build`, which tests the entitlement
source below, before it deploys the model, so a missing table fails the build and nothing is
deployed. Load the tables before the first deploy all the same.

`compile --emit` declares each product's entitlement tables as a dbt source,
`models/gold/security/_<product>_entitlements__sources.yml` (source
`<product>_entitlements`). The file follows the product: it is written only when the product's
check passes, and removed when the product loses its policy. The dataplatform binds it to the
real schema and `dbt build` tests the rows:

| Test | On | Severity | Catches |
|---|---|---|---|
| `not_null` | user column, key column | error | a grant with no user or no key |
| `dbt_utils.unique_combination_of_columns` | user + key | warn | the same grant loaded twice |
| `relationships` to the dimension, the table's wildcard excluded | key column | warn | a grant for a key the dimension does not have: a typo, or a deleted customer |

The `relationships` test is written only for a direct, single-column target on a dimension. A
target on a fact or bridge, or through a lookup, gets none: a customer with no jobs yet is a
valid grant.

A grant table is declared in the same source and loaded the same way, with its user column,
its grant id and one column per dimension. Its user column and grant id are tested with
`not_null` (error). Every dimension column gets `not_null` and, for text, `kairos_not_blank`,
both at **warn**: a blank dimension is a loader mistake, but that grant gives nothing, so the
build reports the rows and goes on.

## 5. Assign members and test

Roles ship without members. After the first deploy, the workspace admin adds users or groups to
the role. RLS applies only to workspace **Viewers** (and to people the model or app is shared
with); Contributors, Members and Admins see every row. Give filtered users no Build permission
unless they need it: with Build they can query the model directly, which is why the entitlement
tables are filtered as well as hidden.

Test each persona before go-live: a global user (`*`), a user with no rows, a user granted one
dimension only (sees nothing under AND), and a portal user through the embed token.

## Fixing a failure

Every `security.*` finding blocks `compile --check`, `compile --emit` and `emit-gold`, and names
the file that declares the policy.
The full list is in the
[quality policies](https://github.com/Cnext-eu/kairos-ontology-toolkit/blob/main/docs/dev/quality-policies.md#44-security-rlsols--dd-113).
The common ones:

| Code | Fix |
|---|---|
| `security.unknown-target-column` | the target names a table or column the product does not emit; check `goldTableName` and the column name |
| `security.surrogate-target` | target the business-key column, not `<x>_sk` |
| `security.key-type-mismatch` | set `entitlementKeyType "integer"` or target a text column |
| `security.policy-in-domain-extension` | move the policy to `model/security/<product>.ttl` with `securesProduct`; move a waiver to `kairos.yaml` (see below) |
| `security.retired-term` | remove `entitlementSource`, `identityMapping`, `filterDirection`, `securityBinding`, `securityPolicy` and `securityNotRequired` (see below) |
| `security.policy-without-product` | add `kairos-ext:securesProduct "<product>"`, one value |
| `security.unknown-product` | name a product declared in `kairos.yaml`, or a domain standing alone |
| `security.duplicate-product-policy` | keep one policy per product; share entitlement tables instead |
| `security.several-roles` | keep one `rolePolicy` value; assign several groups to the role |
| `security.invalid-wildcard` | one wildcard per policy or table; an integer key's must be an integer |
| `security.entitlement-table-missing` | a policy needs at least one `entitlementTable` or `grantTable`; with none, record a waiver instead |
| `security.uncovered-table` | fix the relationship the message names, or target the fact (or a dimension related to it by an active relationship) in the entitlement table it names; if no access rule is about its rows, declare it `securityPublicTable` with a reason |
| `security.coverage-unchecked` | the product does not shape, or the shape pass failed, so coverage could not be proven; fix the error the message carries (run `emit-gold <product>` to see it in full), or report a toolkit bug if it is an internal error |
| `security.invalid-public-table` | write `"<table>: <reason>"`, name a fact or bridge, and do not also target it |
| `security.product-undeclared` | add a policy, or a reasoned waiver (see "Secure by design") |
| `security.invalid-grant-table`, `security.grant-dimension-missing` | a grant table needs schema, table, user column and at least one `grantDimension`; a dimension needs its own `grantColumn`, used once |
| `security.grant-wildcard-missing` | give the integer dimension an integer `entitlementWildcard` such as `"-1"` |
| `security.grant-dimension-table-mismatch` | make every dimension a column of the same Gold table, or of each table the grant table filters; bring a value held elsewhere onto it |
| `security.grant-lookup-with-other-dimensions` | a lookup is only for a grant table with one dimension; bring the value onto the target table in Gold, or give it a one-dimension grant table of its own (see "The one-row rule") |

## Retired: security in a domain file

Before DD-263 a `SecurityPolicy` could sit in `<domain>-gold-ext.ttl` and render static
placeholders: `securityBinding "Table.column=Role:RLS"` gave a role that sees nothing
(`FALSE()`), `":OLS"` hid a column from a role, and `entitlementSource`, `identityMapping` and
`filterDirection` were free text. That form is **deprecated and no longer read**. Neither is a
policy linked to a domain with `securityPolicy`, nor a waiver written as
`securityNotRequired`: security is per product. `compile` and `emit-gold` refuse these rather
than drop them, so a product never ships without the filter you meant it to have:

| Found | Code | Do |
|---|---|---|
| any security term in `<domain>-gold-ext.ttl`, or a `<domain>-security-ext.ttl` | `security.policy-in-domain-extension` | move the policy to `model/security/<product>.ttl` with `securesProduct`; a waiver to `kairos.yaml` |
| `securityPolicy`, `securityNotRequired` in `model/security/` | `security.retired-term` | delete them; the policy names its product, waivers live in `kairos.yaml` |
| `entitlementSource`, `identityMapping`, `filterDirection`, `securityBinding` | `security.retired-term` | delete them; declare entitlement tables and an `identityExpression` |
| a policy with no entitlement table | `security.entitlement-table-missing` | declare one, or record a waiver |

There is no object-level security any more. To keep a column out of the semantic model, exclude
it from Gold with `kairos-ext:goldExcludeColumn "Table.column"`; to give one audience columns
another must not see, publish a separate Gold product.

## Where it lives in a hub (after `kairos-ontology update --upgrade`)

An upgrade never creates security files. To adopt row-level security in an existing hub:

| What | Where |
|---|---|
| The policy, entitlement tables, targets, public facts | `model/security/<product>.ttl`, one policy per product |
| Turn on "every product must declare" | `kairos.yaml`: `gold.security: required` (the first file in `model/security/` turns it on too) |
| A product's waiver | `kairos.yaml`: `gold.products[].security: {required: false, reason: ...}` |
| The entitlement sources for dbt | written by `compile --emit` to `models/gold/security/` |
| Reviewers | `CODEOWNERS`: `model/security/` |

`kairos-ontology next` (and the `kairos-diagnose-status` skill) lists the files in
`model/security/` (`security_policy_files`) and whether the hub requires security
(`security_required`), and proposes `review-security` when a policy exists.
