# Secure a data product with row-level security

**Skill:** `kairos-design-data-product` (section "Row-level security")

Row-level security (RLS) decides which rows of a Power BI semantic model a user sees. The
toolkit generates it from **grant tables**: warehouse tables in which each row is one grant
for one user. The hub declares where those tables are and which Gold columns they are matched
with; the dataplatform loads them; the workspace admin assigns users to the role. Who is
granted what never lives in the hub (DD-263, DD-265).

Security secures a **data product**: it is a role in that product's semantic model, not a
property of a domain's Gold tables. Two products reading the same Gold tables can be secured
differently. Security is optional; a hub that authors none emits exactly what it emitted
before.

The decisions that come before a policy (personas, one list per dimension or a grant table,
what to ask of the access application, what cannot be offered) are in
[Design the row-level security of a data product](design-row-level-security.md).

## Why the hub, not the workspace

The dataplatform deploys the semantic model with fabric-cicd, which replaces the whole model
definition. A role built by hand in the workspace is gone after the next deploy. A role the hub
generates ships inside the model package and survives every deploy.

## 1. Decide the access rules with the business

### The model: grants

A **grant table** has one row per grant and one column per **dimension** (company, mode,
client). Three rules:

1. **Inside a row, every column must match (AND).** A grant "company BE, mode ROAD" is road
   jobs of BE.
2. **Between a user's rows, any row may match (OR).** A user's grants add up.
3. **`*` means any value. A blank means nothing.** A grant "company BE, mode `*`" is every
   job of BE. A grant with a blank column gives nothing at all.

A grant table with **one** column is a plain list of values per user: "Anna: BE, US". A policy
may link **several** grant tables; a row must pass every one of them (AND between tables).

Before writing anything, agree on:

- **The dimensions access depends on**, and **which of them go together**. Dimensions whose
  values belong together (this company with that mode) go in one grant table. Dimensions that
  are independent (every user's countries apply to all of their customers) can each be a list
  of their own.
- **Which columns one dimension covers.** A value may match several columns with OR: a
  customer can match the job's local client *or* its controlling customer.
- **The wildcard.** `*` unless you configure another. An integer dimension has none unless you
  give it one, such as `-1`.
- **The identity.** `objectId` (`USEROBJECTID()`, recommended for a portal that embeds reports
  with an effective identity, which needs the fixed-identity connection of step 5), `upn`
  (`USERPRINCIPALNAME()`) or `upnOrObjectId` (either matches). **Guest users:** Microsoft
  does not guarantee what `USERPRINCIPALNAME()` returns for them. It is usually their own
  address (`ann@partner.com`), and can be the `#EXT#` form
  (`ann_partner.com#EXT#@<tenant>.onmicrosoft.com`). Use `objectId` for guests, or let a real
  guest open a card that shows the value; "Test as role" shows your own.

Model the access-relevant relationships as distinct, role-specific columns in Gold
(`local_client_code`, `shipper_code`). Filtering a role bridge with bidirectional security
filtering ORs the roles together: a wildcard on shipper then shows every client's rows.

### How AND and OR combine

Each rule is shown below on the same five jobs.

| Rule | Where | Meaning |
|---|---|---|
| **AND** inside a grant | the columns of one row | Every column of the grant must match the row. |
| **OR** between grants | a user's rows in one grant table | Any one grant is enough. |
| **OR** between columns | the `targetColumn` values of one dimension | The value may match any of the columns. |
| **AND** between tables | the grant tables of one policy | A row must pass every table. No grant in one of them: nothing. |

| Job | Company | Mode | Client | Controlling customer |
|---|---|---|---|---|
| J1 | BE | ROAD | C1 | C9 |
| J2 | BE | RAIL | C2 | C1 |
| J3 | US | ROAD | C1 | C3 |
| J4 | US | RAIL | C3 | C3 |
| J5 | FR | SEA | C2 | C2 |

**1. A list: one column, several rows (OR).**

| CompanyList | company |
|---|---|
| anna | BE |
| anna | US |

Anna sees the jobs of BE **or** US: J1, J2, J3, J4.

**2. Two lists: both must grant (AND between tables).**

| CompanyList | company | | ModeList | mode |
|---|---|---|---|---|
| anna | BE | | anna | ROAD |
| anna | US | | carl | RAIL |
| bob | BE | | | |
| carl | * | | | |

- Anna: company in {BE, US} **and** mode in {ROAD}: J1, J3.
- Bob: a company but no mode: **nothing**. A table with no row for the user closes
  everything; to leave a dimension open, give the wildcard.
- Carl: every company (`*`) **and** mode RAIL: J2, J4.

**3. Several columns in one dimension: either may match (OR).**

`CustomerList` is matched with `Job.local_client_code` and `Job.controlling_customer_code`.
Dora is granted customer C1. She sees the jobs where C1 is the client **or** the controlling
customer: J1, J3 (client) and J2 (controlling customer). With a company list holding BE as
well, the two tables are ANDed: J1, J2.

**4. Where separate lists stop: combinations.**

Eve should see **road jobs of BE** and **rail jobs of US**: J1 and J4. Two lists can only
hold the values:

| CompanyList | company | | ModeList | mode |
|---|---|---|---|---|
| eve | BE | | eve | ROAD |
| eve | US | | eve | RAIL |

Company in {BE, US} **and** mode in {ROAD, RAIL} is every combination of the two lists: J1,
J2, J3, J4. Rail jobs of BE (J2) and road jobs of US (J3) are shown although nobody granted
them. Two lists have lost which company goes with which mode.

One grant table with both columns keeps them together:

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

Grant 1 matches J1 and J2; grant 2 matches J5. As two lists the same access cannot be written
at all: with the wildcards it reads company in {BE, `*`} and mode in {`*`, SEA}, which is
every job; without them it reads company BE and mode SEA, which is no job here.

**6. Two grant tables together: AND.**

Eve's two grants from example 4, plus a `CustomerList` granting her customer C1. She must
pass both: of J1 and J4, only J1 has C1.

**7. Every combination: lists are enough.**

Gus is granted (BE, ROAD), (BE, RAIL), (US, ROAD) and (US, RAIL). That is every combination
of two companies and two modes, so nothing is lost by writing it as two lists: company in {BE,
US} and mode in {ROAD, RAIL}, four rows instead of four grants, as in example 2. Put
dimensions in one grant table when the grants are **not** every combination. An access
application that writes thousands of grants for one user has usually written out such a
product: load it as lists.

**Blank is never "any".** A grant (BE, *blank*) gives nothing: only the wildcard opens a
column. In a list, a blank value is ignored. No row is no access.

Put together, a row is visible when:

```text
    every grant table grants it              (AND between tables)
        = at least one of the user's grants  (OR between grants)
          matches on all of its columns      (AND inside a grant)
            = the wildcard, or the value equals
              one of the dimension's columns (OR between columns)
```

| You need | Use |
|---|---|
| One dimension, or several that are independent of each other | one grant table per dimension, each a list |
| "Client or controlling customer" | several `targetColumn` values on one dimension |
| Combinations that go together (BE with road, US with rail) | one grant table with those dimensions |
| Grants that leave different columns open (all of BE, plus all sea) | one grant table with those dimensions |
| Every combination of a few lists | lists |

## 2. Author the policy

Security belongs to a **data product**, not to a domain: two products can read the same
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
    kairos-ext:grantTable sec:StaffGrants , sec:CountryList .

# Several dimensions: values that go together.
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
      [ kairos-ext:grantColumn "customer_reference" ;
        kairos-ext:targetColumn "Job.local_client_code" , "Job.controlling_customer_code" ] .

# One dimension: a list.
sec:CountryList a kairos-ext:GrantTable ;
    kairos-ext:grantSchema "permissions" ;
    kairos-ext:grantTableName "CountryPermissions" ;
    kairos-ext:grantUserColumn "user_reference" ;
    kairos-ext:grantDimension
      [ kairos-ext:grantColumn "country_reference" ;
        kairos-ext:targetColumn "Job.origin_country_code" ] .
```

| user_reference | grant_id | company_reference | branch_reference | customer_reference |
|---|---|---|---|---|
| anna | 1 | ACME BE | * | * |
| anna | 2 | ACME US | HOU | * |

Anna sees every job of ACME BE and the Houston jobs of ACME US, and nothing else of ACME US,
within the origin countries her `CountryPermissions` rows list.

- **One policy per product.** Two policies naming the same product fail with
  `security.duplicate-product-policy`; a name no product has fails with
  `security.unknown-product`.
- **Grant tables are shared.** A `GrantTable` is a resource: another product's policy can
  link `sec:CountryList` too, and each product resolves the columns against its own tables.
  Every product then reads the same rows, unless the rows name their product (see "One set
  of grant tables for several data products").
- **One role.** The policy generates one role, named by the optional `kairos-ext:rolePolicy`
  (default `Reader`). Power BI unions a user's roles, so a second role would have to carry
  every filter too and could never differ; assign several groups to the one role instead.
  More than one value fails with `security.several-roles`.
- **`grantIdColumn` is optional.** It is only used by the source test for duplicate grants;
  without it the whole row must be unique. A list has none.
- **Labels are optional.** `positiveSecurityTest`, `negativeSecurityTest` and
  `securityTestEvidence` are carried into the product report when you give them. A generated
  policy always fails closed; `failClosed`, when written, must be `true`.

A `targetColumn` names a Gold table by its class local name, its `goldTableName` or its
Silver source model, and a column of it. It must be a **business key**: grant tables hold
business references, so a surrogate key (`customer_sk`) is refused with
`security.surrogate-target`.

### The one-row rule: what a grant with several conditions can read

A grant with several conditions is checked against **one row of one Gold table**. Every
condition must therefore be a column of that row
(`security.grant-dimension-table-mismatch`).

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
   own, with that one dimension (see "A list with a lookup" below). Know what this costs.
   The two tables are **ANDed**, so the mode is no longer kept together with the other
   conditions: the leak of example 4, for that one dimension. Use this only for a dimension
   that is independent of the others, where every user's modes apply to all of their
   companies.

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

A grant table with several dimensions costs about the same whether a user holds one grant
or hundreds. Measured on a Direct Lake model with 2 million rows in the filtered table and
4 million in a table related to it, a user with 1, 4, 40 or 300 grants waited about 2 seconds
for the first query of a session and about 1 second for each query after it; without a role
the same queries took 0.2 to 0.4 seconds. So the filter adds roughly a second to a query on
a table of that size, and the number of grants does not change it. Tables much larger than
that, or grants in the thousands per user, were not measured.

### A list with a lookup: multi-valued roles

When a job can have several consignees, the consignee is not a column of the job. A list may
look its values up in the bridge that carries it:

```turtle
sec:ConsigneeList a kairos-ext:GrantTable ;
    kairos-ext:grantSchema "permissions" ;
    kairos-ext:grantTableName "ConsigneePermissions" ;
    kairos-ext:grantUserColumn "user_reference" ;
    kairos-ext:grantDimension
      [ kairos-ext:grantColumn "party_reference" ;
        kairos-ext:targetColumn "Job.job_key" ;
        kairos-ext:lookupTable "JobPartyRole" ;
        kairos-ext:lookupKeyColumn "party_code" ;       # matched against the granted value
        kairos-ext:lookupReturnColumn "job_key" ;       # matched against targetColumn
        kairos-ext:lookupConditionColumn "role_code" ;
        kairos-ext:lookupConditionValue "CONSIGNEE" ] .
```

The lookup reads a hidden copy of the bridge (`security_lookup_<table>`, same Delta table, no
relationships), so the security it computes never filters the lookup itself. The copy has a
row filter of its own: a user sees only the rows their own granted values look up, so
querying it directly shows nothing more. A user who holds the wildcard sees none of its rows
and still every row of the target, because the wildcard needs no lookup. The same shape
covers a one-hop link, such as customer → account manager.

A lookup can match several columns of one table: a row is visible when **any** of them holds a
value the lookup returns. For an account manager who should see the jobs of the customers
they manage, whether the customer is the job's local client or its controlling customer:

```turtle
[ kairos-ext:grantColumn "staff_reference" ;
  kairos-ext:targetColumn "Job.job_local_client_party_reference" ,
      "Job.job_controlling_customer_party_reference" ;
  kairos-ext:lookupTable "PartyStaffRole" ;
  kairos-ext:lookupKeyColumn "staff_reference" ;   # the granted value: the staff member
  kairos-ext:lookupReturnColumn "party_reference" ; # the customers they manage
  kairos-ext:lookupConditionColumn "staff_role_code" ;
  kairos-ext:lookupConditionValue "ACT" ]
```

Every target column must have the return column's type. Do not also protect a dimension that
filters this table: its filter is ANDed with the OR and hides the rows the OR grants
(`security.protected-dimension-conflict`).

### Integer dimensions

A text dimension gets the policy's wildcard (`*` unless `grantWildcard` on the policy says
otherwise). An integer dimension gets none, because `"*"` is not an integer: give it its own
integer wildcard.

```turtle
[ kairos-ext:grantColumn "company_id" ;
  kairos-ext:grantColumnType "integer" ;
  kairos-ext:grantWildcard "-1" ;      # -1 means every company
  kairos-ext:targetColumn "Job.company_id" ]
```

A list may do without a wildcard: it then has no "every value". In a grant table with several
dimensions every dimension needs one, or no grant could leave it open
(`security.grant-wildcard-missing`). A non-integer wildcard on an integer dimension fails
with `security.invalid-wildcard`.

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
target on the dimension or as `grantTarget` nodes, not both. A list can filter several tables
the same way, each with a lookup of its own if needed.

### A dimension a table does not have: `grantNotApplicable`

Sometimes the second table really has no value for one dimension: a quote records the
company, branch and department, but no sales rep, because the source system has none on a
quote. The business wants quotes filtered on what they have. Declare on the dimension that it
does not apply there, with the reason:

```turtle
      [ kairos-ext:grantColumn "sales_rep_reference" ;
        kairos-ext:targetColumn "Job.sales_rep_reference" ;
        kairos-ext:grantNotApplicable
            "Quote: the source system records no sales rep on a quote" ] ,
```

The other dimensions give a `grantTarget` on the job and on the quote, as above. On the quote
a grant is matched on the dimensions that apply. Read it as the grant table **without the
skipped columns**: the same grants, reduced to company, branch and department.

- **A blank still grants nothing.** A grant whose sales rep is blank is a loader mistake: it
  matches no job, and it matches no quote either.
- **It is open for the restriction it skips.** A user granted company A with sales rep X ("my
  own jobs") sees **every quote of company A**. A user whose only restriction is the mode
  (company `*`, mode road) sees **every quote**, within their other grant tables (a client
  list still filters quotes). Confirm this with the business for each dimension you skip,
  and above all for a personal restriction such as a sales rep. The other reading, where a
  restricted user sees no quotes, is not what this term does.
- **Explicit only.** A dimension with no column on the table and no declaration still fails
  `security.grant-dimension-table-mismatch`, so a missing mapping never opens a table.
- **Only on a table the grant table filters**: one its other dimensions have a target on,
  or one every dimension declares it on (next section). A table reached through a
  relationship has no filter of its own to skip a dimension in. The reason is required.

It is neither the wildcard nor a public table:

| | Wildcard `*` | Skipped dimension (`grantNotApplicable`) | Public table (`securityPublicTable`) |
|---|---|---|---|
| Where it lives | A value in a grant row (data) | The policy (config) | The policy (config) |
| Who decides | The access-management application, per grant | The hub author, per dimension and Gold table | The hub author, per Gold table |
| Applies to | One grant of one user, on **every** table | **Every** grant of every user, on **one** table | Every user, on one table |
| Other dimensions of the grant | Still tested | Still tested | Not tested |
| Other grant tables | Still ANDed | Still ANDed | Ignored |
| User with no grants | Sees nothing | Sees nothing | Sees every row |
| Blank value in that dimension | Grant matches nothing | Grant matches nothing | Not read |

If the business means "everyone sees every quote", declare `securityPublicTable`, not a
skipped dimension on each column. The product report lists, under each grant table,
`partial_tables`: every table some dimensions do not apply to, with those dimensions and
their reasons. A coverage path that starts on such a table is marked `partial`.

### Lists, and a fact none of their values is on

An access portal often writes one **list** per dimension: a grant table with one dimension
each, for the company, the branch, the client, the sales rep. The lists are ANDed, and each
filters the job, so every fact related to jobs follows. A fact that is **not** related to the
job, such as a quote, must then be filtered by every list on its own columns, or each list
fails `security.uncovered-table` there. When a list's value is not on the quote at all (the
department, the origin country, the sales rep), declare on its dimension that it does not
apply there (#1273):

```turtle
tms:SalesRepGrants a kairos-ext:GrantTable ;
    kairos-ext:grantSchema "permissions" ;
    kairos-ext:grantTableName "SalesRepGrants" ;
    kairos-ext:grantUserColumn "user_reference" ;
    kairos-ext:grantDimension
      [ kairos-ext:grantColumn "sales_rep_reference" ;
        kairos-ext:targetColumn "Job.sales_rep_reference" ;
        kairos-ext:grantNotApplicable
            "Quote: the source system records no sales rep on a quote" ] .
```

On the quote that list compares nothing. It only checks that the user **holds a usable
value** in it:

- **A user with no row in the list sees no quote**, as they see no job. A user whose values
  are all blank holds none either.
- **Any value opens every quote**, within the other lists. A user limited to their own sales
  rep sees every quote the company and branch lists allow. That is the same widening as a
  skipped dimension above, so confirm it with the business for each list.
- **The other lists still filter the quote** on the columns it has.
- **Only where the list does not reach anyway.** When a relationship from the job already
  carries the list to the table (a consignment of the job), the declaration would change
  nothing, and it is refused (`security.invalid-grant-not-applicable`).

A grant table with several dimensions may do the same when every one of its dimensions
declares the table: there a grant is usable when none of its values is blank.

### One set of grant tables for several data products

An access portal usually writes one permission table per dimension, for every data product
together. A user's access often differs per product: every company in `sales-360`, one
company in `finance`. Each grant row then names the product it is for, in a column of its
own:

| user_reference | data_product_code | company_reference |
|---|---|---|
| anna | sales-360 | * |
| anna | finance | BE |

Without more, both products read both rows, and Anna sees every company in `finance` too.
Declare the column on the grant table, and the value on each product's policy:

```turtle
sec:Sales360Security a kairos-ext:SecurityPolicy ;
    kairos-ext:securesProduct "sales-360" ;
    kairos-ext:identityExpression "objectId" ;
    kairos-ext:grantConditionValue "sales-360" ;
    kairos-ext:grantTable sec:CompanyList , sec:BranchList .

sec:FinanceSecurity a kairos-ext:SecurityPolicy ;
    kairos-ext:securesProduct "finance" ;
    kairos-ext:identityExpression "objectId" ;
    kairos-ext:grantConditionValue "finance" ;
    kairos-ext:grantTable sec:CompanyList .

sec:CompanyList a kairos-ext:GrantTable ;
    kairos-ext:grantSchema "permissions" ;
    kairos-ext:grantTableName "CompanyPermissions" ;
    kairos-ext:grantUserColumn "user_reference" ;
    kairos-ext:grantConditionColumn "data_product_code" ;
    kairos-ext:grantDimension
      [ kairos-ext:grantColumn "company_reference" ;
        kairos-ext:targetColumn "Job.company_code" ] .
```

The column is a fact about the table, so it is written once, on the `GrantTable` both
policies link. The value is a fact about the product, so each policy writes its own.

- **Only the product's rows are read.** A row with another value, or a blank, grants
  nothing in this product. The comparison ignores case, like every other grant value.
- **Use the product's name as the value.** `securesProduct "sales-360"` and
  `grantConditionValue "sales-360"`: one identifier per data product, and no separate list
  of codes to keep.
- **The value is always written.** It is not taken from the product's name: renaming the
  product would then close it for every user. A policy that links a grant table with a
  condition column and declares no value fails with `security.invalid-grant-condition`, and
  so does a value on a policy none of whose grant tables has the column.
- **Several values are allowed.** `kairos-ext:grantConditionValue "sales-360", "all-products"`
  reads the rows of either. That is how a product accepts grants written for every product.
  There is no wildcard in the condition column: a row applies in the products whose policies
  name its value, and in no other.
- **One value for all of a policy's grant tables.** Each table names its own column; they
  may differ.
- **A grant table without the column is read whole**, as before. When the policy declares a
  value, such a table gets the warning `security.grant-table-unscoped`, and the product
  report shows its `condition_column` as `null`. Leave it when the table is the same for
  every product, such as a list of countries; add the column when it was forgotten.
- **Works in every form**: a list, a list with a lookup, a grant table with several
  dimensions, and the filter on the hidden grant table itself, so a user with Build
  permission does not read their rows for other products.

**When to use it instead of separate tables.** Use it when one application writes the grants
of several products into the same tables. Use separate tables, or separate schemas, when the
products' grants are loaded apart anyway: nothing has to name its product then. Do not put a
warehouse view over the table per product: a Direct Lake table over a view falls back to
DirectQuery, or fails when fallback is off.

**Per data product, not per report.** A data product is one semantic model, and a user has
one scope inside it, whichever report they open. If grants carry a **report name**, load one
report's grants into a grant table: every report's grants together give a user who is open
on one report everything on all. Scope per report is not generated.

### Secure by design: turn on the requirement

Once one product is secured, the others should not ship open by accident. A hub enables the
security module with `gold.security: required` in `kairos.yaml`, and the first file in
`model/security/` enables it too. From then on every data product must either have a policy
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

`emit-gold` writes, in `roles/security.tmdl`, one role with one `tablePermission` per filtered
table: the AND of one test per grant table that filters it. The form of the test follows from
the grant table; you do not choose it.

- **A list (one dimension):** the user's values are read once and the columns are tested with
  `IN`. A blank value is dropped from the list.

  ```dax
  VAR __allowed_1 =
      CALCULATETABLE (
          VALUES ( 'grant_CountryPermissions'[country_reference] ),
          'grant_CountryPermissions'[user_reference] = USEROBJECTID (),
          TRIM ( 'grant_CountryPermissions'[country_reference] ) <> ""
      )
  RETURN
      ( "*" IN __allowed_1
          || 'dim_job'[origin_country_code] IN __allowed_1 )
  ```

- **Several dimensions:** the user's grants are read once and each is tested against the row.

  ```dax
  VAR __grants_1 =
      CALCULATETABLE (
          'grant_StaffGrants',
          'grant_StaffGrants'[user_reference] = USEROBJECTID ()
      )
  RETURN
      NOT ISEMPTY (
          FILTER (
              __grants_1,
              ( 'grant_StaffGrants'[company_reference] == "*"
                  || ( TRIM ( 'grant_StaffGrants'[company_reference] ) <> ""
                      && ( 'grant_StaffGrants'[company_reference] == 'dim_job'[company_code] ) ) )
              && ...
          )
      )
  ```

  The comparisons are strict (`==`) and guarded by a not-blank test. With `=`, a blank equals
  zero and the empty string, so a grant for branch `0` would show rows with no branch.

- **A grant table read by data product** adds one line wherever the user's rows are read, in
  either form: `'grant_CompanyPermissions'[data_product_code] IN { "sales-360" }`.

- a filter on each grant table to the user's own rows (for this product, when the table has
  a condition column), and on each lookup copy to the rows the user's values look up. The tables are hidden, but hidden is not secured: a user with
  Build permission, or any XMLA client, can query a hidden table.

Each grant table becomes a hidden Direct Lake table `grant_<name>` with no relationships,
carrying the user column, the condition column when it has one, and the dimension columns. A grant change is live: nothing is built
in dbt. The product report (`<product>-gold-product.json`) carries a `security` block for
review: the role, the policy file, the grant tables with their dimensions, wildcards and
filter form (`list` or `grants`), the filtered tables and lookup copies, the public tables, and under `coverage`
the path each grant table's filter takes to every fact and bridge.

### Coverage: every fact must be reached

A filter on a table reaches other tables only through active relationships, from the one
side to the many side. When the whole product is shaped (`emit-gold`, or `compile --check` and
`compile --emit` with every domain of the product), the toolkit proves:

- every **fact and bridge** is reached by **every** grant table, since a user's rows are the
  AND of them. A fact no filter reaches would show all its rows to every user
  (`security.uncovered-table`);
- an inactive relationship does not count, and neither a measure nor a calculation item may
  activate one to a filtered table with `USERELATIONSHIP` (`security.userelationship-conflict`).
  A calculation item counts because it rewrites every measure it applies to. Apply the role with
  `TREATAS` over the same relationship instead:
  `CALCULATE([Total Revenue], REMOVEFILTERS('dim_date'), TREATAS(VALUES('dim_date'[full_date]), 'fact_charge'[job_reporting_period_date]))`.
  Declare both columns as `measureColumnDependency`. They count as the relationship's
  endpoints, not as values the measure reads, so the measure stays on the fact;
- a fact with two relationships to one filtered dimension (a job's shipper and its consignee)
  follows the active one only, so a user does not see the jobs granted through the other role
  alone. This is a warning, `security.inactive-role-unfiltered`, because it can be what you
  want. If both roles give access, put each role's business key on the fact and target them
  together: `kairos-ext:targetColumn "Job.shipper_code", "Job.consignee_code"`;
- dimensions are public by default. List a dimension that must be secured too in
  `kairos-ext:securityProtectedTable "dim_customer"`; at least one grant table must then
  reach it. A protected dimension may not filter a table on which a dimension ORs several
  columns, because the two would be ANDed (`security.protected-dimension-conflict`).

Every finding of a product is reported in one run, not only the first. For an unreached fact
the message names the nearest table the filter does reach, the path to it, and the
relationship that breaks it: inactive, or pointing the wrong way (the filter only flows from
the one side to the many side). A domain's own compile does not read the policy; the
whole-product check fails the run on any `security.*` error.

A filter travels down as many relationships as the chain has: a list on `dim_country`
reaches `fact_invoice` through `dim_client` when `dim_client` points at `dim_country` and the
fact at `dim_client`. A fact row whose key matches no dimension row (an orphan, loaded with
`missingParent: "null"`) hangs off Power BI's blank row. The blank row survives only a filter
that keeps every real row of its table, so a user who sees every row of the dimension (the
wildcard in every grant table) also sees the orphans, and any user restricted in any way does
not. Verified in Fabric. If a restricted user must see such rows, give them a parent upstream
(`missingParent: unknown-member`, or fix the source) and grant it.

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
  and a table a grant table filters cannot be public: it is filtered or public, not both.
- It exempts the table from the coverage proof; it does not remove a filter. If a secured table
  still reaches it through an active relationship, Power BI filters it anyway.
- Every exemption is listed under `security.public_tables` in `<product>-gold-product.json`, so
  review it there.

## 4. Deliver the grant tables

The grant tables must sit **in the same OneLake item as Gold** (the warehouse or lakehouse
the model's Direct Lake expression points at), or behind a shortcut there, under the schema you
declared. The schema name must be **the same in every environment**: deploy parameterisation
rewrites the OneLake URL, not the schema.

Keep each table to the user column, an optional grant id, an optional condition column (the
data product a row is for), the dimension columns and nothing else. Write the wildcard for "any value", never an empty value. Power BI compares text
**case-insensitively**: a grant for `be` also shows `BE` rows, and two business keys that
differ only by case are one key to the filter. The source carries a warn-level
`kairos_case_collision` test for every column a filter compares (a target column, or a
lookup's key column): `dbt build` lists each value spelled more than one way. If those
spellings are different things, make them unique ignoring case before they reach Gold. On a
warehouse with a case-insensitive collation the test cannot see them, and neither can a join
there.

A missing table fails the refresh of the whole Direct Lake model. The dataplatform's deploy
catches it earlier: it runs the target environment's `dbt build`, which tests the source
below, before it deploys the model, so a missing table fails the build and nothing is
deployed. Load the tables before the first deploy all the same.

`compile --emit` declares each product's grant tables as a dbt source,
`models/gold/security/_<product>_grants__sources.yml` (source `<product>_grants`). The file
follows the product: it is written only when the product's check passes, and removed when the
product loses its policy. The dataplatform binds it to the real schema and `dbt build` tests
the rows:

| Test | On | Severity | Catches |
|---|---|---|---|
| `not_null` | user column, grant id | error | a grant with no user |
| `kairos_user_identity_format` | user column | warn | a value that is not the kind `identityExpression` compares, such as a display name: that user sees no rows. It checks the shape only, so an e-mail alias passes |
| `not_null`, `kairos_not_blank` | every dimension column | warn | a blank dimension: that grant gives nothing |
| `kairos_not_padded` | user column, every text dimension | warn | a space before or after the value (`" BE"`): it may match nothing |
| `dbt_utils.unique_combination_of_columns` | user + grant id, or the whole row without one | warn | the same grant loaded twice |
| `relationships` to the dimension, the wildcard excluded | a dimension column | warn | a value the dimension does not have: a typo, or a deleted customer |
| `not_null`, `kairos_not_blank`, `kairos_not_padded` | the condition column | warn | a row that names no data product: it grants nothing in any |
| `kairos_condition_value_present` | the condition column | warn | no row at all holds a value the policy reads: usually the value is misspelled in the policy, and no user sees a row |

On a grant table with a condition column, every test above the last two is run on this
product's rows only (a `where` on the condition column, compared ignoring case as the model
does). Another product's blank or unknown value is that product's to report.

A blank dimension only warns: it is a loader mistake, but the filter ignores that grant, so
one bad row does not stop the build and the deploy with it. The `relationships` test is
written only for a direct, single-column target on a dimension table. A target on a fact or
bridge, or through a lookup, gets none: a customer with no jobs yet is a valid grant.

## 5. Give users access, assign members and test

**The model's connection decides whether the filters protect anything.** A deployed Direct
Lake model reads OneLake with each viewer's own identity (single sign-on) until you bind it to
another connection. Under single sign-on a filtered user needs read access to the warehouse
itself, and with that access reads every row there, past the filters. A user without it
cannot open the model at all. So, before any filtered user is given access:

1. **Bind the model to a connection with a fixed identity**, with single sign-on off (the
   model's settings, "Gateway and cloud connections"). The model then reads the data as that
   identity, and a user needs the model only.
2. **Give filtered users the report, the app or the model, and nothing else.** No workspace
   role: a workspace Viewer can query the Gold tables and the grant tables over the
   warehouse's SQL endpoint, where no filter applies. No permission on the warehouse either.
   Contributors, Members and Admins see every row in the model as well. Give Build permission
   only to users who need it: with Build they can query the model directly, which is why the
   grant tables are filtered as well as hidden.
3. **Add users or groups to the role in the service.** Roles ship without members, and
   members written into the deployed model are ignored. A member added in the service is
   still there after the next deploy.

Checked on a dev workspace on 2026-12-08, with a user who had no admin rights (#1200):

| The user has | Opens the model | Reads every row directly |
|---|---|---|
| single sign-on; the model shared, in the role, no workspace role | no: the connection fails | no |
| single sign-on; workspace Viewer | no: the connection fails | **yes**, over the SQL endpoint |
| fixed identity; the model shared, in the role, no workspace role | yes, and sees only the rows of its grants | no |

With the fixed identity the user saw its own row of the grant table only; `CROSSFILTER`, `ALL`
and `REMOVEFILTERS` in a query did not widen what it saw; and an embed token with an effective
identity was accepted, which single sign-on refuses ("not supported for this datasource"). A
portal that embeds reports therefore needs the fixed identity too.

Two things that run did not settle. The fixed identity was a person's sign-in; a workspace
identity bound the same way could not read the warehouse tables, and a production model
should not depend on a person, so test the identity you choose. And a role removed from a
user can keep working on the SQL endpoint for a while: check again later before you trust a
removal.

Test each persona before go-live, signed in as a user with no workspace role, never as a
workspace admin impersonating the role: an admin tests the filter logic, not the access. Test a
global user (`*` everywhere), a user with no rows, a user with grants in one table only (sees
nothing under AND), a user with two grants that must not mix (example 4), and a portal user
through the embed token. Then try the warehouse's SQL endpoint as one of them: it must refuse.

## Fixing a failure

Every `security.*` finding blocks `compile --check`, `compile --emit` and `emit-gold`, and names
the file that declares the policy.
The full list is in the
[quality policies](https://github.com/Cnext-eu/kairos-ontology-toolkit/blob/main/docs/dev/quality-policies.md#44-row-level-security--dd-263).
The common ones:

| Code | Fix |
|---|---|
| `security.unknown-target-column` | the target names a table or column the product does not emit; check `goldTableName` and the column name |
| `security.surrogate-target` | target the business-key column, not `<x>_sk` |
| `security.key-type-mismatch` | set `grantColumnType "integer"` or target a text column |
| `security.policy-in-domain-extension` | move the policy to `model/security/<product>.ttl` with `securesProduct`; move a waiver to `kairos.yaml` (see below) |
| `security.retired-term` | rewrite entitlement tables as grant tables, or remove the placeholder terms (see below) |
| `security.policy-without-product` | add `kairos-ext:securesProduct "<product>"`, one value |
| `security.unknown-product` | name a product declared in `kairos.yaml`, or a domain standing alone |
| `security.duplicate-product-policy` | keep one policy per product; share grant tables instead |
| `security.several-roles` | keep one `rolePolicy` value; assign several groups to the role |
| `security.invalid-wildcard` | one wildcard per policy or dimension; an integer dimension's must be an integer |
| `security.grant-table-missing` | a policy needs at least one `grantTable`; with none, record a waiver instead |
| `security.invalid-grant-table`, `security.grant-dimension-missing` | a grant table needs `grantSchema`, `grantTableName`, `grantUserColumn` and at least one `grantDimension`; a dimension needs its own `grantColumn`, used once |
| `security.duplicate-grant-table` | declare a warehouse table once; link the one `GrantTable` where it is needed |
| `security.invalid-grant-condition` | `grantConditionColumn` on a grant table and `grantConditionValue` on the policy go together: add the value to every policy that links the table, or remove a value no grant table has a column for |
| `security.grant-table-unscoped` (warning) | the policy reads its grant tables by data product and this one has no `grantConditionColumn`: declare it, or leave it when the table is the same for every product |
| `security.grant-wildcard-missing` | give the integer dimension an integer `grantWildcard` such as `"-1"` |
| `security.grant-dimension-table-mismatch` | make every dimension a column of the same Gold table, or of each table the grant table filters; bring a value held elsewhere onto it, or, when the table has no such value, declare `grantNotApplicable` on that dimension (see "A dimension a table does not have") |
| `security.invalid-grant-not-applicable` | write `"<table>: <reason>"`, name each table once, name a table the grant table's other dimensions target (or declare it on every dimension), do not also target it from that dimension, and drop a declaration on a table a relationship already carries the grant table to |
| `security.grant-lookup-with-other-dimensions` | a lookup is only for a grant table with one dimension; bring the value onto the target table in Gold, or give it a one-dimension grant table of its own (see "The one-row rule") |
| `security.uncovered-table` | fix the relationship the message names, or give the grant table's dimensions a `grantTarget` on that fact; if no access rule is about its rows, declare it `securityPublicTable` with a reason |
| `security.coverage-unchecked` | the product does not shape, or the shape pass failed, so coverage could not be proven; fix the error the message carries (run `emit-gold <product>` to see it in full), or report a toolkit bug if it is an internal error |
| `security.invalid-public-table` | write `"<table>: <reason>"`, name a fact or bridge, and do not also filter it |
| `security.product-undeclared` | add a policy, or a reasoned waiver (see "Secure by design") |

## Retired: entitlement tables

Release 5.36 generated security from **entitlement tables**: one table per dimension, each a
list of keys per user, all ANDed. A grant table with one dimension is exactly that, so the
form was replaced, not removed. A policy that still uses the entitlement terms fails with
`security.retired-term`. Rewrite it:

| Was | Is |
|---|---|
| `kairos-ext:entitlementTable sec:X` on the policy | `kairos-ext:grantTable sec:X` |
| `sec:X a kairos-ext:EntitlementTable` | `sec:X a kairos-ext:GrantTable` |
| `entitlementSchema`, `entitlementTableName`, `entitlementUserColumn` | `grantSchema`, `grantTableName`, `grantUserColumn` |
| `entitlementKeyColumn "k"` on the table | `grantDimension [ grantColumn "k" ; ... ]` |
| `entitlementKeyType`, `entitlementWildcard` on the table | `grantColumnType`, `grantWildcard` on the dimension |
| one `entitlementTarget [ targetColumn ... ]` | `targetColumn` (and lookup) on the dimension |
| several `entitlementTarget` nodes | one `grantTarget` per Gold table on the dimension |
| `entitlementWildcard` on the policy | `grantWildcard` on the policy |

```turtle
# Was                                              # Is
sec:CountryPermissions a kairos-ext:EntitlementTable ;      sec:CountryPermissions a kairos-ext:GrantTable ;
    kairos-ext:entitlementSchema "permissions" ;                kairos-ext:grantSchema "permissions" ;
    kairos-ext:entitlementTableName "CountryPermissions" ;      kairos-ext:grantTableName "CountryPermissions" ;
    kairos-ext:entitlementUserColumn "user_reference" ;         kairos-ext:grantUserColumn "user_reference" ;
    kairos-ext:entitlementKeyColumn "country_reference" ;       kairos-ext:grantDimension [
    kairos-ext:entitlementTarget [                                  kairos-ext:grantColumn "country_reference" ;
        kairos-ext:targetColumn "Country.country_code" ] .          kairos-ext:targetColumn "Country.country_code" ] .
```

While rewriting, ask which dimensions go together: those belong in **one** grant table, which
is what entitlement tables could not express. Three things change for the dataplatform:

- the dbt source is `<product>_grants` in `_<product>_grants__sources.yml`; rebind it;
- the hidden model tables are named `grant_<name>`;
- a blank value in a list is ignored. It used to match rows whose column is blank.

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
| `entitlementSource`, `identityMapping`, `filterDirection`, `securityBinding` | `security.retired-term` | delete them; declare grant tables and an `identityExpression` |
| a policy with no grant table | `security.grant-table-missing` | declare one, or record a waiver |

There is no object-level security any more. To keep a column out of the semantic model, exclude
it from Gold with `kairos-ext:goldExcludeColumn "Table.column"`; to give one audience columns
another must not see, select them out of that audience's product with
`kairos-ext:goldSelectColumn` in `model/products/<product>.ttl` (DD-266). A selection only
narrows the semantic model: the Gold table keeps the column, and a workspace Viewer can read it
over the SQL endpoint.

## Where it lives in a hub (after `kairos-ontology update --upgrade`)

An upgrade never creates security files. To adopt row-level security in an existing hub:

| What | Where |
|---|---|
| The policy, grant tables, dimensions, public facts | `model/security/<product>.ttl`, one policy per product |
| Turn on "every product must declare" | `kairos.yaml`: `gold.security: required` (the first file in `model/security/` turns it on too) |
| A product's waiver | `kairos.yaml`: `gold.products[].security: {required: false, reason: ...}` |
| The grant table sources for dbt | written by `compile --emit` to `models/gold/security/` |
| Reviewers | `CODEOWNERS`: `model/security/` |

`kairos-ontology next` (and the `kairos-diagnose-status` skill) lists the files in
`model/security/` (`security_policy_files`) and whether the hub requires security
(`security_required`), and proposes `review-security` when a policy exists.
