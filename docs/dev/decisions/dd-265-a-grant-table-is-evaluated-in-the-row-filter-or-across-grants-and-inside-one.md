# DD-265: A grant table is evaluated in the row filter: OR across grants, AND inside one

**Status:** Accepted
**Date:** 2026-12-08
**Affects:** `scaffold/kairos-ext.ttl` and its SHACL shapes (`GrantTable`, `GrantDimension`,
`grantTable`, `grantSchema`, `grantTableName`, `grantUserColumn`, `grantIdColumn`,
`grantDimension`, `grantColumn`, `grantColumnType`, `grantWildcard`, `GrantTarget`,
`grantTarget`; `targetColumn` loses its
single-class domain), `core/projections/dbt/gold_security/`
(`security_bind`, `security_normalize`, `security_shape`, `security_render`,
`security_coverage`, `security_sources`), `policy_specs.py`, `gold_specs.py`,
`templates/dbt/macros/kairos_security_tests.sql`. Amends
[DD-263](dd-263-dynamic-row-level-security-is-generated-from-entitlement-tables-in-an-optional-module.md).
**Issue:** #1194

### Context

DD-263 gives a policy one entitlement table per dimension and shows a user the rows that
**every** table grants. That cannot express a user who holds several **grants**, one row of
conditions each, where a row is visible when *any* grant matches on *all* of its conditions.
"Road jobs of company A, and rail jobs of company B" becomes, per dimension, company in {A, B}
and mode in {road, rail}: rail jobs of A and road jobs of B are shown too. Grants that leave
different columns open ("everything of A", "every sea job") become everything. Access-management
applications commonly store grants this way: one row per grant, one column per dimension.

Measured on the grants of the hub that raised this: a user holds a median of 1 grant per
scope, 4 at the 90th percentile, about 40 at the 99th; the largest real set is about 300. One
set of several thousand rows was a plain cross product written out row by row, which loads
into per-dimension tables as a few dozen rows. The per-dimension policy is wider than granted
for about 1% of the user-and-scope sets. So exact parity needs the grant form, and a few
grants per user is the case to build for.

### Decision

**1. A grant table is its own resource, linked from the policy.** `kairos-ext:grantTable`
names a `GrantTable`: `grantSchema`, `grantTableName`, `grantUserColumn`, an optional
`grantIdColumn` and one `grantDimension` per dimension column. A dimension names its grant
column (`grantColumn`, optional `grantColumnType` and `grantWildcard`) and the Gold columns
its value is matched with (`targetColumn`; several on one table are ORed). It is not a mode of
`EntitlementTable`: DD-263 refuses two targets of one entitlement table on the same Gold
table, and the grant form requires exactly that, so one predicate would carry opposite rules.
The terms are its own (`grant*`), not the `entitlement*` ones: the grant table is meant to
become the only form, with the entitlement table as its one-dimension case (#1194), and
nothing is deployed on either yet. The grant id is optional because a plain list has none; it
is used only by the source test for duplicates.

**1a. One dimension is a list, and keeps the set-based filter.** A grant table with a single
dimension is a list of values per user. It gets the filter DD-263 generates for an entitlement
table: the user's values are read once and the target's columns are tested with `IN`. That is
the form already verified on a real engine, and it stays cheap for a long list. The one
difference is that blank values are dropped from the list (`TRIM ( … ) <> ""`, or
`NOT ISBLANK` for a number), so "a blank grants nothing" holds for every grant table. The
generator chooses the form; the author does not.

**2. The row filter evaluates the user's grants.** The semantic model carries the grant table
as a hidden Direct Lake table with no relationships, filtered by the role to the user's own
rows, like an entitlement table. The filter of the target table reads the user's grants once
and keeps a row when at least one of them matches it on every dimension:

```dax
VAR __grants_1 =
    CALCULATETABLE ( 'grant_StaffGrants',
        'grant_StaffGrants'[user_reference] = USEROBJECTID () )
RETURN
    NOT ISEMPTY (
        FILTER ( __grants_1,
            ( 'grant_StaffGrants'[company_reference] == "*"
                || ( TRIM ( 'grant_StaffGrants'[company_reference] ) <> ""
                    && ( 'grant_StaffGrants'[company_reference] == 'dim_job'[company_code] ) ) )
            && ... ) )
```

A grant change is live, as for an entitlement table: nothing is built in dbt.

**3. The semantics**, stated independently of the DAX in `tests/rls_synthetic/grant_oracle.py`:

- A row is visible when **any** of the user's grants matches it on **every** dimension.
- **Only a dimension's wildcard means "any value".** A text dimension takes the policy's
  wildcard or its own; an integer dimension must declare an integer one
  (`security.grant-wildcard-missing`). **A null or blank value is not "any"**: that grant
  matches nothing.
- A grant with the wildcard in every dimension shows every row. No grant shows none.
- Text is compared as the engine compares it, case-insensitively, like an entitlement key.
- A grant table is ANDed with the policy's entitlement tables and with other grant tables.

**4. Comparisons are strict and guarded.** DAX `=` treats a blank as equal to zero and to the
empty string. The filter therefore compares with `==`, and tests that the grant's value is not
blank before comparing it with a column. Without the first, a grant for branch `0` shows rows
with no branch, and a wildcard of `0` would make a blank grant a wildcard; without the second,
a blank grant value matches every row whose column is blank. The test interpreter models both
operators, and two tests show each omission leaking.

**5. One row; a lookup only in a list.** A grant is matched on one row, so every dimension
must be on the same Gold table (`security.grant-dimension-table-mismatch`). A grant table may
filter several tables that carry the same columns and are not related to each other (a job
table and a claim table that repeats the job's company): every dimension then has one
`grantTarget` per table instead of a `targetColumn` of its own, each table gets the same rule
on its own columns, and every dimension must be on every table. Facts and
bridges are reached from that table through relationships, and the coverage proof of DD-263
treats a grant table like an entitlement table that targets it. Dimensions obey the rules of
any target (`security.surrogate-target`, `security.key-type-mismatch`,
`security.lookup-column-unknown`).

A lookup (DD-263: `lookupTable`, `lookupKeyColumn`, `lookupReturnColumn`, optional condition)
is allowed on the one dimension of a list, where it is the set-based lookup of DD-263. Beside
another dimension it is refused (`security.grant-lookup-with-other-dimensions`): a grant with
several conditions reads each of them from the row. A value that lives on another table is
brought onto the target table in Gold. If it must stay a lookup, it gets a one-dimension
grant table of its own, which is ANDed and so no longer keeps that value together with the
others; that is acceptable only for a dimension independent of the rest.

**6. A blank grant warns.** The grant table is declared in the product's entitlement source:
`not_null` on the user column and the grant id (error); `not_null` and `kairos_not_blank` on
every dimension (warn); uniqueness of user and grant id (warn); a `relationships` test per
single-column dimension on a dimension table (warn, wildcard excluded); and
`kairos_case_collision` on every compared text column. A blank dimension is a loader mistake,
but the filter already ignores that grant, so stopping the build, and with it the deploy,
would punish every user for one row that grants nothing.

**7. `security.protected-dimension-conflict` covers grant dimensions.** A dimension over
several columns is an OR; a protected dimension related to the target table through one of
them is ANDed with it and hides rows the OR grants.

### Consequences

- The model carries one more hidden table per grant table: the user column and the dimension
  columns. The grant id stays in the warehouse. Hidden is not secured, so the role filters it
  to the user's own rows, as for entitlement tables.
- The filter tests each of the user's grants against each row of the target table, once per
  session. With a handful of grants that is small. A user with hundreds of grants on a table
  of millions of rows is the case to measure on the dev Fabric run
  (`tests/rls_synthetic/fabric/grants_run.py`) before a hub relies on it.
- A cross product of values is not a grant-table case: load it per dimension, in entitlement
  tables. A loader that writes thousands of grants for one user should be read as that.
- CI proves the logic: the generated filter is interpreted over synthetic rows and compared
  with the oracle for every persona and for random grants. It cannot prove the engine; the dev
  Fabric run does.
- **A lookup inside a grant with several conditions is deliberately not generated.** Two
  reasons. Cost: a list is looked up once, as a set; inside a multi-condition grant the lookup
  would run for every row of the target table and every grant of the user, on first touch in
  each session. Correctness: conditions through the same lookup table must hold on the same
  lookup row (a job with consignments AIR from US and SEA from BE must not match a grant AIR
  from BE), which is easy to get subtly wrong, and wrong means showing rows nobody granted. In
  the hub that raised this, the values concerned (mode, origin, destination) can be modelled
  as columns of the target table when a job has one of each. It can be added later for
  several-per-row values that must stay combined, after measuring it on a real model with
  realistic grant counts.
- **Per-report scope is not part of this.** Grant models often carry a report name on each
  grant. Load the grants of one scope into a grant table: loading every report's grants makes
  a user who is open on one report open everywhere. In the hub that raised this, scope affects
  more users than the problem above, and needs its own decision.
- **Rejected:** resolving the grants in dbt into a table of user and key that the model
  filters with `IN`. It was built and dropped: it was chosen for a grant count per user that
  turned out to be the cross product above, and at real sizes it only adds cost: a grant
  change, a revocation included, waits for the next build; a bad grant can stop that build;
  and the product gets a generated dbt model and an extra table. Per-dimension tables only,
  with a combined key for fixed combinations: cannot express grants that leave different
  columns open. Scope by `CUSTOMDATA()`: the value is supplied by the client, and it is
  unproven that a user with Build or XMLA access cannot set it. Treating a blank as "any": a
  fail-open default in a security filter.
