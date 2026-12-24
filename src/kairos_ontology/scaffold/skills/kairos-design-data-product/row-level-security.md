# Row-level security patterns (DD-263, DD-265)

Reference for the "Row-level security" section of `SKILL.md`. The operator guide with the
full authoring examples is `docs/toolkit/how-to/secure-a-data-product.md`. The design that
comes first (granularity, personas, which form, requirements on the access application,
limits, moving from a legacy model) is `docs/toolkit/how-to/design-row-level-security.md`:
walk the user through it before authoring a policy for a product with real users.

## The semantics the toolkit generates

A **grant table** has one row per grant and one column per dimension.

| Rule | Effect |
|---|---|
| AND inside a grant | Every column of the grant must match the row. "Company BE, mode ROAD" is road jobs of BE. |
| OR between a user's grants | Any one grant is enough: a user's grants add up. |
| Only the wildcard means "any" | `*` by default, per policy (`grantWildcard`) or per dimension. A blank or null gives nothing, and `dbt build` warns. Never accept "empty means all" from the loader. |
| OR across the columns of one dimension | `targetColumn "Job.local_client_code" , "Job.controlling_customer_code"`: either column matching is enough. |
| AND between grant tables | A row must pass every grant table of the policy. A grant in one table and none in another: sees nothing. |
| One column is a list | A grant table with one dimension is a list of values per user. It may have no wildcard, and may use a lookup. |
| One role per product | Power BI unions a user's roles, so a second role would need every filter too and could never differ. Several groups go into the one role. |
| Grant tables are hidden **and** filtered | The role filters each grant table to the user's own rows. Hidden is not secured: Build permission or XMLA can query a hidden table. |
| Filters travel down chains; orphans follow the blank row | A list on `dim_country` reaches a fact through `dim_client`. A fact row with no parent hangs off the blank row, which survives only a filter keeping every real row: a user seeing every row sees orphans, a restricted user never does. |
| Rows can name their data product | `grantConditionColumn` on the grant table, `grantConditionValue` on the policy (DD-274): only the rows holding one of the policy's values are read. One set of portal tables then serves several products. A row with another value, or a blank, grants nothing. |
| Live | A grant change works at the next model refresh of the table; nothing is built in dbt. |

## One grant table or several: what goes together

This is the decision that matters most.

- **Dimensions that go together** go in **one** grant table. "Road for company BE, rail for
  company US" as two lists (company in {BE, US}, mode in {ROAD, RAIL}) also shows rail for BE
  and road for US. As one table with two columns it shows exactly the two.
- **Grants that leave different columns open** ("everything of BE", "every sea job") can only
  be written in one grant table. As two lists with wildcards they are everything.
- **Independent dimensions** can each be a list: every user's countries apply to all of their
  customers.
- **Every combination of a few lists is lists.** Three companies, each with the same thirty
  countries, is two lists of 3 and 30 rows, not a grant table of 90. An access application
  that writes thousands of grants for one user has usually written out such a product.

## The one-row rule

A grant with several conditions is matched on **one row of one Gold table**. So:

- every dimension of a grant table is a column of the same Gold table
  (`security.grant-dimension-table-mismatch`). On a second table the grant table filters, a
  dimension that table has no value for may declare `grantNotApplicable "<table>: <reason>"`
  (#1197): there a grant is matched on the other dimensions, and a blank value still grants
  nothing. A list (one dimension) may declare it on a fact its target does not reach and
  that has none of its values (#1273): there the user only needs a usable value in the list.
  It is not the wildcard (a value of one grant, on every table) and not
  `securityPublicTable` (the table stays filtered by every other dimension and grant table).
  It opens the table for the restriction it skips, so it needs the business's confirmation;
- a lookup is allowed only in a grant table with one dimension. Beside another dimension it
  is refused (`security.grant-lookup-with-other-dimensions`).

For a value that lives on another table (a job's transport mode on its consignments):

1. **Bring it onto the target table in Gold** when a row has one value. Recommended: the grant
   stays exact and the filter stays fast.
2. **Give it a one-dimension grant table of its own** only when it is several-per-row *and*
   independent of the other dimensions. The tables are ANDed, so the value is no longer kept
   together with the others. Say this to the user before proposing it.

Why the limit: a list is looked up once, as a set. Inside a grant with several conditions the
lookup would run for every row and every grant, and two looked-up conditions would have to
hold on the same lookup row, which is easy to get wrong. It may be added later, with that
performance cost, after measuring.

A multi-dimension grant table costs about the same for 1 grant as for 300: measured on a
Direct Lake model with 2 million rows in the filtered table, about 2 seconds for the first
query of a session and about 1 second per query after it, against 0.2 to 0.4 seconds without
a role. Larger tables and thousands of grants per user were not measured.

## Role-specific columns, not role bridges

A job has several parties in different roles (client, shipper, consignee). Two ways to model
access:

**Role bridge with security propagation** (`bridge_job_party_role`, filter `dim_party`,
`securityFilteringBehavior: bothDirections`). Rejected:

- A filter on `dim_party` reaches the job through *any* role, so the roles are ORed: a user with
  `*` on shipper sees every client's jobs, which is a leak.
- Two grant tables filtering the same `dim_party` AND on the same rows: the user sees only
  parties that are both their client and their shipper, which blocks almost everything.
- Bidirectional security filtering is evaluated per query over the bridge and is the slowest
  shape in Direct Lake.

**Role-specific columns** (`fact_job.local_client_code`, `fact_job.shipper_code`). Preferred:

- Each dimension is matched with its own column; AND and OR mean exactly what the business said.
- The filter is a plain column test, which the engine caches per user.
- It needs the Gold table to carry the business key per role. Ask `kairos-design-domain` for
  distinct object properties (`hasClient`, `hasShipper`) and `kairos-design-mapping` to bind
  them, if they do not exist yet.

`security.inactive-role-unfiltered` warns when a fact relies on a relationship while it has a
second, inactive one to the same filtered dimension: grants follow the active role only. Ask the
user whether the other role gives access too, and if so target both role columns on the fact.

**Multi-valued roles** (several consignees per job) cannot be one column. Use a list with a
lookup: match the job's key, look the granted party up in the bridge, with a role condition:

```turtle
sec:ConsigneeList a kairos-ext:GrantTable ;
    kairos-ext:grantSchema "permissions" ;
    kairos-ext:grantTableName "ConsigneePermissions" ;
    kairos-ext:grantUserColumn "user_reference" ;
    kairos-ext:grantDimension [
        kairos-ext:grantColumn "party_reference" ;
        kairos-ext:targetColumn "Job.job_key" ;
        kairos-ext:lookupTable "JobPartyRole" ;
        kairos-ext:lookupKeyColumn "party_code" ;
        kairos-ext:lookupReturnColumn "job_key" ;
        kairos-ext:lookupConditionColumn "role_code" ;
        kairos-ext:lookupConditionValue "CONSIGNEE" ] .
```

The lookup reads a hidden copy (`security_lookup_<table>`, same Delta table, no relationships),
so it is never filtered by the security it computes. The copy shows a user only the rows their
own granted values look up; it is not a way around the filters. The same shape covers a one-hop link:
customer → account manager in a link table. A lookup can match several columns of the target
table: list them all in `targetColumn`, and a row is visible when any of them holds a returned
value. Every column must have the return column's type.

## Grant tables in the warehouse

- One row per grant: the user, an optional grant id, one column per dimension, nothing else.
  The wildcard for "any value", never an empty value.
- Owned and loaded by the dataplatform (from an access-management system, an HR feed, a portal
  database), never authored in the hub. Their contents can be personal data: do not read them.
- They live in the same OneLake item as Gold (or behind a shortcut there), under a schema whose
  name is the same in every environment (deploy parameterisation rewrites the URL, not the
  schema).
- A missing grant table takes the whole Direct Lake model down at refresh, so they are loaded
  before the first deploy.
- Power BI compares text case-insensitively: values that differ only by case are one value, so
  a grant for one shows the other. Ask whether that can happen in the client's keys; the
  `kairos_case_collision` warning in `dbt build` lists the values it happens to.
- Values are **business keys** matching the Gold column's values and type
  (`grantColumnType "integer"` for numeric ones). A surrogate target is refused.
- **One set of tables for several data products** (DD-274): when each row names the product
  it is for, declare that column once on the `GrantTable`
  (`kairos-ext:grantConditionColumn "data_product_code"`) and the value on each product's
  policy (`kairos-ext:grantConditionValue "sales-360"`). The policies share the `GrantTable`
  resource. By convention the value is the product's name (the `securesProduct` value), so
  a product has one identifier; it is still written out, never taken from the name. Several values
  are allowed, for a product that also reads rows written for every product; there is no
  wildcard in the column. A policy that links such a table without a value fails
  (`security.invalid-grant-condition`). A grant table of the policy without the column is
  read whole and warned about (`security.grant-table-unscoped`): ask whether it is the same
  for every product, or the column was forgotten. Never propose a warehouse view per
  product: Direct Lake over a view falls back to DirectQuery.
- This is scope **per data product** (one semantic model), not per report. If grants carry a
  report name, one report's grants go into a grant table: every report's grants together
  make a user who is open on one report open on all. Scope per report is not generated;
  record the need.

## Public facts

A fact with no link to an access dimension (exchange rates, public holidays, terminal
capacity) cannot be reached by the filter and blocks coverage. If no access rule is about its
rows, declare it on the policy: `kairos-ext:securityPublicTable "fact_exchange_rate: <reason>"`.
The reason is mandatory and is listed in the product report for review. Only facts and bridges
can be public; a table cannot be both filtered and public. Do not use it to silence a fact that
does hold customer data: add a relationship or a `grantTarget` instead.

## Questions to ask the business

1. Which dimensions decide what a user sees? (customer, country, company, cost centre)
2. Which of them go together? Can one user hold grants that must not mix (road for company
   BE, rail for company US), or that leave different columns open (all of BE, plus all sea)?
   Those dimensions go in one grant table.
3. Is a long list of grants really a list of grants, or every combination of a few lists?
4. How many grants does one user hold? A few is the case it is built for.
5. Which columns does one dimension cover? (local client *or* controlling customer)
6. Who sees everything, and how is that granted? (`*` in every column)
7. What marks "any value" in the source? If it is an empty value, the loader must write the
   wildcard.
8. What does a user with no grant see? (Nothing. Confirm it.)
9. How do users reach the reports: the Power BI service (the report, app or model shared with
   them, never a workspace role), or a portal embedding with an effective identity? (Decides
   `identityExpression`. Either way the model needs a fixed-identity connection: under single
   sign-on a filtered user needs read access to the warehouse and then reads every row there.)
10. Does one application write the grants of several data products into the same tables,
    and which column names the product? (`grantConditionColumn` and `grantConditionValue`.)
    Do grants carry a report name? (One report per grant table; per-report scope is not
    generated, record the need.)
11. Which facts hold nothing any access rule is about? (Candidates for `securityPublicTable`,
    with the owner's reason.)
