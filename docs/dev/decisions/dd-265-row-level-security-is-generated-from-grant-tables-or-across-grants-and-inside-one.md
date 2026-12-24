# DD-265: Row-level security is generated from grant tables: OR across grants, AND inside one

**Status:** Accepted
**Date:** 2026-12-08
**Affects:** `scaffold/kairos-ext.ttl` and its SHACL shapes (`GrantTable`, `GrantDimension`,
`GrantTarget`, `grantTable`, `grantSchema`, `grantTableName`, `grantUserColumn`,
`grantIdColumn`, `grantDimension`, `grantTarget`, `grantColumn`, `grantColumnType`,
`grantWildcard`, `grantNotApplicable` (amendment, #1197); the `EntitlementTable` vocabulary is
deprecated),
`core/projections/dbt/gold_security/` (`security_bind`, `security_normalize`,
`security_shape`, `security_render`, `security_coverage`, `security_sources`),
`policy_specs.py`, `gold_specs.py`, `cli/compile.py`,
`templates/dbt/macros/kairos_security_tests.sql`. Replaces the entitlement-table parts of
[DD-263](dd-263-dynamic-row-level-security-is-generated-from-entitlement-tables-in-an-optional-module.md);
everything else in DD-263 stands.
**Issue:** #1194

### Context

DD-263 gave a policy one entitlement table per dimension, each a list of keys per user, and
showed a user the rows that **every** table grants. That loses which values go together.
"Road jobs of company A, and rail jobs of company B" becomes company in {A, B} and mode in
{road, rail}: rail jobs of A and road jobs of B are shown too. Grants that leave different
columns open ("everything of A", "every sea job") become everything. Access-management
applications commonly store grants the other way: one row per grant, one column per
dimension, and a legacy model built on that cannot be reproduced with lists.

A first version added grant tables beside entitlement tables. It worked, but left two
concepts and a trap: combinations are kept only inside the grant table, so one dimension left
in an entitlement table is ANDed again. Entitlement tables shipped in 5.36 and no hub had
deployed them.

Measured on the grants of the hub that raised this: a user holds a median of 1 grant per
scope, 4 at the 90th percentile, about 40 at the 99th; the largest real set is about 300. One
set of several thousand rows was a plain cross product written out row by row, which is a few
dozen rows as lists. A few grants per user is the case to build for.

### Decision

**1. One concept: the grant table.** A `kairos-ext:GrantTable` is a warehouse table with one
row per grant and one column per dimension. A policy links its grant tables with `grantTable`.

- Inside a row every column must match (**AND**).
- Between a user's rows any row may match (**OR**).
- Several grant tables of one policy are **AND**ed.
- **Only the wildcard means "any value"**: the policy's `grantWildcard` (default `*`) or the
  dimension's own. **A null or blank is not "any"**: that grant matches nothing.

An entitlement table is the case of one dimension. The author decides which dimensions share
a table: those whose values go together. Independent dimensions can each be a list.

**2. Authoring.** A grant table gives `grantSchema`, `grantTableName`, `grantUserColumn`, an
optional `grantIdColumn` (used only by the source test for duplicates) and one
`grantDimension` per dimension column. A dimension names its `grantColumn`, an optional
`grantColumnType` (`string`, `integer`) and `grantWildcard`, and what it is matched with:
`targetColumn` values on one Gold table (ORed), optionally through a lookup with the DD-263
terms. The vocabulary is its own (`grant*`); the `entitlement*` terms and classes are
deprecated and refused with `security.retired-term`, with a message that shows the rewrite.

**3. Two filter forms; the generator chooses.** Each grant table is a hidden Direct Lake table
with no relationships, filtered by the role to the user's own rows (DD-263).

- **A list (one dimension)** gets the set-based filter DD-263 generated for an entitlement
  table: the user's values are read once and the target's columns are tested with `IN`,
  directly or through a lookup. The one difference is that blank values are dropped from the
  list. This is the form verified on a real engine, and it stays cheap for a long list.
- **Several dimensions**: the user's grants are read once and each is tested against the row:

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

A grant change is live: nothing is built in dbt.

**4. Comparisons are strict and guarded.** DAX `=` treats a blank as equal to zero and to the
empty string. The filter compares with `==` and tests that the grant's value is not blank
before comparing it with a column. Without the first, a grant for branch `0` shows rows with
no branch; without the second, a blank grant value matches every row whose column is blank.
The test interpreter models both operators, and tests show each omission leaking.

**5. The one-row rule.** A grant with several conditions is matched on one row of one Gold
table, so every dimension must be a column of that table
(`security.grant-dimension-table-mismatch`). A grant table may filter several tables that
carry the same columns and are not related (a job table and a claim table repeating the job's
company): every dimension then has one `grantTarget` per table, each table gets the same rule
on its own columns, and every dimension must be on every table. Dimensions obey the rules of
any target (`security.surrogate-target`, `security.key-type-mismatch`,
`security.lookup-column-unknown`), and the coverage proof of DD-263 applies per grant table.

**6. A lookup only in a list.** A lookup is allowed on the one dimension of a list, where it
is evaluated as a set. Beside another dimension it is refused
(`security.grant-lookup-with-other-dimensions`). A value that lives on another table is
brought onto the target table in Gold. If it must stay a lookup, it gets a one-dimension
grant table of its own, which is ANDed and so no longer keeps that value together with the
others; that is right only for a dimension independent of the rest.

**7. Wildcards.** A text dimension takes the policy's wildcard or its own. An integer
dimension has one only when it declares an integer literal. A list may have none; in a grant
table with several dimensions each needs one, or no grant could leave it open
(`security.grant-wildcard-missing`).

**8. A blank grant warns.** The grant tables are declared as the product's dbt source,
`<product>_grants` in `models/gold/security/_<product>_grants__sources.yml`: `not_null` on the
user column and the grant id (error); `not_null` and `kairos_not_blank` on every dimension
(warn); uniqueness of user and grant id, or of the whole row without one (warn); a
`relationships` test per direct single-column target on a dimension table (warn, wildcard
excluded); and `kairos_case_collision` on every compared text column. A blank dimension is a
loader mistake, but the filter ignores that grant, so stopping the build, and with it the
deploy, would punish every user for one row that grants nothing.

### Consequences

- **Breaking for a hub that authored entitlement tables** (5.36): its policy fails with
  `security.retired-term` until it is rewritten. The rewrite is mechanical, a table per
  dimension becomes a grant table with one dimension, and is the moment to put dimensions
  that go together in one table. The dataplatform renames its source binding from
  `<product>_entitlements` to `<product>_grants`; the warehouse tables do not change. The
  hidden model tables are named `grant_<name>`, and the report lists `grant_tables` with the
  filter form of each (`list` or `grants`).
- **A blank value in a list is now ignored.** Under DD-263 it matched rows whose column is
  blank. One persona of the verified scenario (`empty-key`) therefore sees nothing; the other
  committed expectations are unchanged.
- Diagnostic codes follow the concept: `security.grant-table-missing`,
  `security.invalid-grant-table`, `security.grant-dimension-missing`,
  `security.duplicate-grant-table`, `security.grant-name-collision`,
  `security.grant-wildcard-missing`, `security.grant-dimension-table-mismatch`,
  `security.grant-lookup-with-other-dimensions`. The `entitlement-*` codes are gone.
- A grant table with several dimensions tests each of the user's grants against each row of
  the target table, once per session. Measured on a dev Fabric workspace on 2026-12-08
  (`tests/rls_synthetic/fabric/grants_scale.py`; Direct Lake, 2 million rows in the filtered
  table, 4 million in a related one, 7,000 grants of other users): with 1, 4, 40 and 300
  grants the first query of a session took 1.8 to 2.6 seconds and later queries 0.6 to 1.3
  seconds, against 0.2 to 0.4 seconds without a role. The cost did not grow with the number
  of grants. Larger tables and thousands of grants per user were not measured.
- A cross product of values is not a multi-dimension grant table: load it as lists. A loader
  that writes thousands of grants for one user should be read as that.
- CI proves the logic: the generated filters are interpreted over synthetic rows and compared
  with independent oracles, for every persona and for random grants. It cannot prove the
  engine; the dev Fabric run does, and the multi-dimension form has not run there yet.
- **A lookup inside a grant with several conditions is deliberately not generated.** Cost: a
  list is looked up once, as a set; inside a multi-condition grant the lookup would run for
  every row of the target table and every grant of the user. Correctness: conditions through
  the same lookup table must hold on the same lookup row (a job with consignments AIR from US
  and SEA from BE must not match a grant AIR from BE), which is easy to get subtly wrong, and
  wrong means showing rows nobody granted. It can be added later for several-per-row values
  that must stay combined, after measuring it on a real model with realistic grant counts.
- **Per-report scope is not part of this.** Grant models often carry a report name on each
  grant. Load the grants of one scope into a grant table: loading every report's grants makes
  a user who is open on one report open everywhere. In the hub that raised this, scope affects
  more users than the problem above, and needs its own decision. Scope per **data product**
  was decided later, in
  [DD-274](dd-274-a-grant-table-is-read-per-data-product-by-a-condition-column.md); scope
  per report is still not generated.
- **Rejected:** keeping entitlement tables beside grant tables: two concepts for one thing,
  and combinations are lost again as soon as one dimension stays a separate list by habit.
  Folding the grant form into `EntitlementTable` with a mode switch (a grant id turns targets
  into dimensions): DD-263 refused two targets of one table on the same Gold table, and the
  grant form requires exactly that, so one predicate would carry opposite rules. Resolving the
  grants in dbt into a table of user and key that the model filters with `IN`: built and
  dropped; it was chosen for a grant count per user that turned out to be the cross product
  above, and at real sizes it only adds cost: a grant change, a revocation included, waits for
  the next build; a bad grant can stop that build; and the product gets a generated dbt model
  and an extra table. Scope by `CUSTOMDATA()`: the value is supplied by the client, and it is
  unproven that a user with Build or XMLA access cannot set it. Treating a blank as "any": a
  fail-open default in a security filter.

### Amendment (#1197): a dimension that does not apply to one table

**Context.** A grant table may filter a second table only if that table carries every
dimension (point 5). A quote fact has the company, branch and department of the grant table
that secures jobs, but no mode, countries or sales rep, so it could only be made public: a
second grant table cannot help, because the first must still reach the quote and a filtered
table cannot be public.

**Decision.** A dimension may declare `grantNotApplicable "<table>: <reason>"` for a table
the grant table filters.

- On that table a grant matches a row when every dimension that **applies** matches it. This
  is the grant table projected onto the applicable columns, which is how the oracle computes
  it. OR across a user's grants and AND across grant tables are unchanged.
- **A blank still grants nothing** (point 1). The filter keeps the skipped dimension's blank
  guard and drops only its comparison, so a grant blank in a skipped column matches neither
  the jobs nor the quotes.
- **Explicit only.** A dimension with no target and no declaration still fails
  `security.grant-dimension-table-mismatch`; a missing mapping never opens a table.
- **Only on a target.** The table must be targeted by another dimension of the same grant
  table. A table reached only through a relationship has no filter of its own: a declaration
  there would change nothing while reading as if it did
  (`security.invalid-grant-not-applicable`, which also covers a missing reason, a table named
  twice and a dimension that both targets and skips a table).
- **At least one dimension applies** on every table (`security.grant-nothing-applies`); a list
  can therefore not use it. Such a filter would only check that the user holds a grant.
  *Withdrawn by the amendment for #1273 below.*
- Coverage is unchanged: a partly matched table is a target, so it seeds the proof. The
  report lists the skipped dimensions per table (`partial_tables`) and marks a coverage path
  that starts on one `partial`. A policy without the term generates exactly what it did.

**Verified on a real engine.** On a dev Fabric workspace on 2026-12-08, `rls-hub` with its
grant table also filtering `dim_country` on the country alone (city and client type not
applicable) gave every one of the ten personas exactly what the oracle expects, the blank
guard on the skipped dimensions included (`tests/rls_synthetic/fabric/README.md`).

**Consequences.** Skipping is **open for the restriction it skips**: a user restricted only on
the mode sees every quote, and a user granted company A and sales rep X sees every quote of
company A, within their other grant tables. The how-to says so with both examples and asks
for the business's confirmation per skipped dimension. It is neither the wildcard (data, one
grant, every table) nor `securityPublicTable` (no filter at all); the how-to compares the
three.

**Rejected:** the closed reading, where on that table only grants holding the wildcard in
every skipped dimension count, so a restricted user sees no quotes. It is as cheap to
generate (the test becomes `value == wildcard`), but it is not what the business asked for:
quotes filtered on what quotes have. Treating a missing column as skipped without a
declaration: a typo or a missing mapping would silently open a table.

### Amendment (#1273): a grant table none of whose dimensions applies to a table

**Context.** An access portal writes one list per dimension. The lists are ANDed and each
targets the job. A quote is not related to the job, so each list must also filter the quote
on the quote's own columns, and some lists (department, origin country, sales rep) have none
there. `grantNotApplicable` was refused on a list (`security.grant-nothing-applies`), and
without it the quote failed `security.uncovered-table`: lists could not say what a grant
table with several dimensions already could.

**Decision.** A table every dimension of a grant table declares `grantNotApplicable` on is
filtered by that grant table, though no dimension targets it.

- There the filter checks only that the user **holds a usable grant**: for a list, a value
  that is not blank (`NOT ISEMPTY` of the user's values); for several dimensions, a grant
  none of whose values is blank, which is what the #1197 rule leaves when it skips every
  dimension. A user with no grant, or only blank ones, sees no row.
- The other grant tables still filter the table, ANDed as before. The reason stays required.
- The table seeds coverage like any target, so a quote secured this way is covered.
- **Refused where it changes nothing.** When a relationship from a table the grant table is
  matched on already carries its filter to the declared table, the declaration only reads as
  if the table were not restricted (`security.invalid-grant-not-applicable`, checked with
  coverage on the whole product). Skipping some dimensions on a table no dimension targets
  stays refused for the reason of #1197: the others have no filter there.
- `security.grant-nothing-applies` is withdrawn. Only policies it refused generate anything
  new; every policy that compiled before generates exactly what it did.

**Consequences.** Like a skipped dimension, this is **open for the restriction it skips**: a
user limited to one sales rep sees every quote the other lists allow. The how-to says so and
asks for the business's confirmation per list. It is still not `securityPublicTable`: a user
with no row in the list sees nothing.

**Rejected:** a per-table term on the grant table (`grantNotApplicableTable`). It would say
the same as declaring every dimension, through a second term and a second set of rules.

## Amendment (#1200): inputs that fail silently now warn

Three mistakes gave a user fewer rows than meant, without a word:

- a grant value or user with a space around it. `kairos_not_padded` reports it. Both sides of
  the comparison get an end marker, because SQL Server ignores trailing spaces;
- a user column holding another kind of value than `identityExpression` compares.
  `kairos_user_identity_format` checks the shape: an object id, a user principal name, or
  either. It accepts a guest's `#EXT#` form, which Microsoft documents as possible, and cannot
  tell an e-mail alias from a user principal name;
- a fact with an active and an inactive relationship to one filtered dimension.
  `security.inactive-role-unfiltered` names the inactive one, per grant table. A grant table
  matched on the fact itself is left alone, because it names its columns there.

All three warn. A bad grant shows too little, never too much, so it does not stop a deploy, and
following one role only can be the intent.
