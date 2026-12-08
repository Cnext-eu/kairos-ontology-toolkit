# Row-level security patterns (DD-263)

Reference for the "Row-level security" section of `SKILL.md`. The operator guide with the
full authoring example is `docs/toolkit/how-to/secure-a-gold-product.md`.

## The semantics the toolkit generates

| Rule | Effect |
|---|---|
| AND across entitlement tables | A user needs a grant in every entitlement table that targets a table. Granted a customer but no country: sees nothing. |
| OR across the columns of one target | `targetColumn "Job.local_client_code" , "Job.controlling_customer_code"`: either column matching shows the row. |
| Wildcard (`*` by default) | Grants every row of that dimension. An integer key has one only when its entitlement table declares an integer wildcard. |
| One role per product | Power BI unions a user's roles, so a second role would need every filter too and could never differ. Several groups go into the one role. |
| Entitlement tables are hidden **and** filtered | The role filters each entitlement table to the user's own rows. Hidden is not secured: Build permission or XMLA can query a hidden table. |
| Filters travel down chains; orphans follow the blank row | A target on `dim_country` reaches a fact through `dim_client`. A fact row with no parent hangs off the blank row, which survives only a filter keeping every real row: a user seeing every row sees orphans, a restricted user never does. |
| Lookups read a hidden copy | `security_lookup_<table>`, same Delta table, no relationships, so the lookup is never filtered by the security it computes. |

## Role-specific columns, not role bridges

A job has several parties in different roles (client, shipper, consignee). Two ways to model
access:

**Role bridge with security propagation** (`bridge_job_party_role`, filter `dim_party`,
`securityFilteringBehavior: bothDirections`). Rejected:

- A filter on `dim_party` reaches the job through *any* role, so the roles are ORed: a user with
  `*` on shipper sees every client's jobs, which is a leak.
- Two entitlement tables filtering the same `dim_party` AND on the same rows: the user sees
  only parties that are both their client and their shipper, which blocks almost everything.
- Bidirectional security filtering is evaluated per query over the bridge and is the slowest
  shape in Direct Lake.

**Role-specific columns** (`fact_job.local_client_code`, `fact_job.shipper_code`). Preferred:

- Each entitlement table filters its own column; AND and OR mean exactly what the business said.
- The filter is a plain column test on the fact, which the engine caches per user.
- It needs the Gold fact to carry the business key per role. Ask `kairos-design-domain` for
  distinct object properties (`hasClient`, `hasShipper`) and `kairos-design-mapping` to bind
  them, if they do not exist yet.

**Multi-valued roles** (several consignees per job) cannot be one column. Use a lookup:
target the fact's key, look the granted party up in the bridge, with a role condition:

```turtle
kairos-ext:entitlementTarget [
    kairos-ext:targetColumn "Job.job_key" ;
    kairos-ext:lookupTable "JobPartyRole" ;
    kairos-ext:lookupKeyColumn "party_code" ;
    kairos-ext:lookupReturnColumn "job_key" ;
    kairos-ext:lookupConditionColumn "role_code" ;
    kairos-ext:lookupConditionValue "CONSIGNEE" ] .
```

The same shape covers a one-hop link: customer → account manager in a link table.

A lookup can test several columns of the target table: list them all in `targetColumn`, and a
row is visible when any of them holds a returned value (an account manager who sees a job when
the customer they manage is its local client **or** its controlling customer). Every column
must have the return column's type.

## Entitlement tables

- One table per access dimension: `user_reference`, the granted key, nothing else. One row per
  user and key; `*` means all.
- Owned and loaded by the dataplatform (from an access-management system, an HR feed, a portal
  database), never authored in the hub. Their contents can be personal data: do not read them.
- They live in the same OneLake item as Gold (or behind a shortcut there), under a schema whose
  name is the same in every environment (deploy parameterisation rewrites the URL, not the
  schema).
- A missing entitlement table takes the whole Direct Lake model down at refresh, so they are
  loaded before the first deploy.
- Power BI compares text case-insensitively: keys that differ only by case are one key, so a
  grant for one shows the other. Ask whether that can happen in the client's keys; the
  `kairos_case_collision` warning in `dbt build` lists the values it happens to.
- Keys are **business keys** matching the Gold column's values and type
  (`entitlementKeyType "integer"` for numeric keys). A surrogate target is refused.

## Grant tables: several grants per user (DD-265)

Entitlement tables are ANDed per dimension, so they cannot express "road jobs of company BE,
and rail jobs of company US": per dimension that also shows rail jobs of BE and road jobs of
US. When the access application stores one row per **grant**, with one column per dimension,
propose a `GrantTable` linked from the policy with `grantTable`. The semantic model carries it
as a hidden table and the row filter tests the user's grants against each row. The authoring
example is in the how-to guide.

| Rule | Effect |
|---|---|
| OR across grants, AND inside a grant | A row is visible when any of the user's grants matches it on every dimension. |
| Only the wildcard means "any" | A blank or null dimension gives nothing, and `dbt build` warns. Never accept "empty means all" from the loader. |
| One target table, one row | Every condition of a grant is a column of the same Gold table. A lookup is allowed only in a grant table with one dimension (a list). For a value on another table: bring it onto the target table in Gold. A one-dimension table of its own is ANDed and no longer keeps the value together with the others. |
| ANDed with entitlement tables | A policy can link both; a user must pass all of them. |
| Live | A grant change works like an entitlement change; nothing is built in dbt. |

Ask before proposing one:

1. Is it a list of grants, or a cross product written out row by row (three companies, each
   with the same thirty countries)? A cross product is two entitlement tables, not a grant
   table.
2. How many grants does one user hold? A few is the case it is built for; hundreds on a
   table of millions of rows must be measured first.
3. What marks "any value"? If it is an empty value, the loader must write the wildcard.
4. Do grants carry a report or scope name? Load one scope per grant table: every report's
   grants together make a user who is open on one report open on all. Scope per report is
   not generated; record the need.

## Public facts

A fact with no link to an access dimension (exchange rates, public holidays, terminal
capacity) cannot be reached by the filter and blocks coverage. If no access rule is about its
rows, declare it on the policy: `kairos-ext:securityPublicTable "fact_exchange_rate: <reason>"`.
The reason is mandatory and is listed in the product report for review. Only facts and bridges
can be public; a table cannot be both targeted and public. Do not use it to silence a fact that
does hold customer data: add a target or a relationship instead.

## Questions to ask the business

1. Which dimensions decide what a user sees? (customer, country, company, cost centre)
2. Does a user need a grant on every dimension (AND), or is one enough? Can one user hold
   several grants that add up (road for company BE, rail for company US)? Then see "Grant
   tables".
3. Which columns does one grant cover? (local client *or* controlling customer)
4. Who sees everything, and how is that granted? (`*`)
5. What does a user with no grant see? (Nothing. Confirm it.)
6. How do users reach the reports: Power BI service as Viewers, or a portal embedding with an
   effective identity? (Decides `identityExpression`.)
7. Do some reports need a narrower scope than the model? (Not generated yet; record it.)
8. Which facts hold nothing any access rule is about? (Candidates for `securityPublicTable`,
   with the owner's reason.)
