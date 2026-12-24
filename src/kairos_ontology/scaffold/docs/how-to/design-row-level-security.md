# Design the row-level security of a data product

**Skill:** `kairos-design-data-product` (section "Row-level security")

Read this before you author a policy. It covers the decisions that come first: at which
level security works, how access is described to the business, which form of grant table to
use, what the access application must do, and what cannot be offered. How to write the
policy is in [Secure a data product](secure-a-data-product.md).

The outcome is a short design the business can accept: a set of personas, the dimensions
access depends on, the limits, and the list of decisions still open.

## 1. Granularity: the data product

Row-level security (RLS) works per data product. A data product is one semantic model:
the product is what you author in the hub, the model is what the toolkit emits for it, and
a product's policy becomes one role in that model. "Per data product" and "per semantic
model" mean the same thing here.

| Level | Possible | How |
|---|---|---|
| Per data product | Yes | Each product has its own policy. Products can share grant tables (section 5). |
| Per row of a table | Yes | The filter sits on one or more Gold tables and reaches the facts related to them. |
| Per report, page or visual | No | The engine does not tell the model which report is open. Every report on a model shares the user's scope. |
| Per column or measure | No | Object-level security is not generated. A column is in a model for every user or for none: leave a sensitive column out of the product. |
| Per user group | No | A group can be a member of the role, which lets its members open the model. The filter compares the signed-in user's identity with the grant rows, so a group id in a grant row matches nobody. |

A second data product is justified when the **rule** differs: staff see their companies,
customers see their own organisations. A product per report would bring per-report scope
back, and costs one more model to build, deploy, test and grant for each. Decide this
before anything else, because every later choice is made per product.

## 2. Describe access as personas

A business administrator does not think in grant tables. Describe access as a small set of
**personas**: a kind of user, what they see, and which dimensions are filled for them.

| Persona (example) | Sees | Filled | Left open (`*`) |
|---|---|---|---|
| Global user | Everything | nothing | every dimension |
| Company user | The jobs of one or more companies | company | the others |
| Branch user | The jobs of one or more branches | company, branch | the others |
| Key account user | The jobs of named clients | client | the others |
| Sales person | Their own jobs | sales person | the others |

A persona is a preset in the access application, not a concept in the hub. The hub only
knows dimensions and grant rows.

For each persona, check the data before you promise it:

- **Is the dimension filled on every row?** A row with an empty value matches only the
  wildcard. If one source system records no branch, a branch user sees none of its rows.
  Measure how many rows that is, per source.
- **Is a code unique across what it narrows?** If two companies use the same branch code, a
  branch list mixes them unless the company is filled too.

### Combining personas

With one list per dimension, every list must match. Personas therefore combine as "and",
never as "or".

| Case | Possible with lists | Example |
|---|---|---|
| Two personas that narrow each other | Yes | A key account user limited to two companies: a client list and a company list. |
| Several values of one kind | Yes | Three companies in the company list. |
| Two personas that add up | No | "My region **or** my own sales jobs." Filling both lists gives the jobs that are both: far less than either. |

A user with two job functions gets the persona that fits best, or the narrower overlap.
Count how many real users need "or" before choosing a form that offers it (section 3).

## 3. Choose the form

| | A. One list per dimension | B. One grant table, a row per grant | C. Lists plus an exception table | D. A product per scope |
|---|---|---|---|---|
| Rule | Every list must match | Any row may match; inside a row every column must match | A, and the exception table must match too | A or B per product |
| Keeps values together (this company with that mode) | No | Yes | Yes, for users in the exception table | No |
| "Or" between dimensions | No | Yes, as two rows | Yes, for those users | No |
| Different scope per group of reports | No | No | No | Yes |
| Read and maintained by an administrator | Good: one short list per dimension | Weak when a user holds many rows: nobody can review them | Weak: two mechanisms, and every other user needs a wildcard row in the exception table | Weak: grants per product, and users must know which product a report is on |
| Cost per query | Lowest: each list is read once as a set, whatever its length | About one second added, measured up to 300 rows per user on a table of 2 million rows; more is unmeasured | As B for those users | As A or B, once per product |

Guidance:

- **Start from A.** It is the form an administrator can read and the access application
  can write without a new screen.
- **Use B where a grant really is a combination** and the table stays small, for example a
  company with a branch.
- **Choose C or D only for a counted need.** Find out how many users lose access under A,
  and what they lose, before paying for a second mechanism or another model.
- A and B can sit in one policy: tables are ANDed.

A long legacy grant table is often lists written out. Thousands of origin and destination
pairs for one user are usually two lists of countries; check before treating them as pairs.

A dimension that should match **either** of two columns is still one list. "Jobs from or to
these countries" is one list with two target columns (origin country, destination country),
not two lists. Two lists would mean "from these **and** to these".

## 4. What can and cannot be offered

Say this to the business before the design is accepted.

**Offered**

- One scope per user per data product, on the dimensions chosen, with several values each.
- Fail closed: an unknown user, a user missing from a list, or a blank value sees nothing.
  Only the wildcard widens.
- A dimension that a table does not have can be skipped there on purpose, with a reason.
- A table no access rule is about can be declared public, with a reason. Every other fact is
  proven filtered each time the model is generated.
- Different rules over the same data in different products.

**Not offered**

| Not possible | What happens instead |
|---|---|
| A scope per report, page or visual | One scope per product. |
| Combinations or "or", when lists are chosen | The user gets every combination of their lists (wider), or shorter lists (narrower). |
| Hiding a column or a measure for some users | Leave the column out of the product, or give that audience another product. |
| Hiding names in a slicer | A dimension is public unless the policy protects it (`securityProtectedTable`). Decide per dimension whether its names may be seen by everyone. |
| Rows with an empty value in a restricted dimension | They match only the wildcard. |
| Fact rows without a parent in the filtered table | Only a user who sees every row sees them (section 6). |
| Protecting the warehouse | The filter is in the model. Filtered users get the report or the model, no workspace role and no SQL access, and the model reads the warehouse with a fixed identity. |
| Totals over rows the user may not see ("my share of the total") | Every number is computed from the user's own rows. |
| Grants that expire, and an audit trail | The access application's job. A grant table holds the user and the values. |

## 5. Requirements on the access application

The grant tables are written by an access application (a portal, an identity system, an HR
feed), never by the hub. Agree these rules with its owner; the design depends on them.

| Rule | Why |
|---|---|
| A new user gets a row in **every** list, with the wildcard where they are not restricted | A user missing from one list sees nothing. Nothing generated checks this. |
| "Any value" is written as the wildcard, never as an empty value | A blank grants nothing. |
| Values are picked from the warehouse's codes, not typed | A value that matches nothing is a silent "no access". |
| Values are business keys, of the same kind as the Gold column they are matched with | Display names and surrogate keys do not match. |
| The user is written as the identity the policy compares (an object id for `objectId`) | A display name or a group id matches nobody. |
| A derived rule is written as plain rows | "An account manager sees the customers they manage" can be written by the application as client rows, rewritten when an assignment changes. The model then needs no extra rule, and the user's access reads as a plain list. The alternative is a list with a lookup. |
| Each row names the data product it is for, when several products read the same tables | Otherwise a grant written for one product also applies in the others. |

### One set of tables for several data products

When one application writes the grants of several products into the same tables, each row
carries a code for its product, and each policy declares the code it reads
(`grantConditionColumn`, `grantConditionValue`).

- **Name the column for what it holds**, for example `data_product_code`. Keep it apart from
  the dimension columns, which hold values matched against the data.
- **Use the product's name as its code.** The name the product has in `kairos.yaml`
  (`securesProduct "sales-360"`) is also the code the application writes
  (`grantConditionValue "sales-360"`). There is then one identifier per data product and no
  separate list of codes to keep. It is not the semantic model's display name, so renaming
  the model in the workspace changes nothing.
- **The code is still written in the policy**, not taken from the product's name. If you
  rename the product, the policy keeps reading the old code until the application's rows
  are changed; taken from the name, the rename would close the product for every user.
- **A second code is the exception**: a code for rows written for every product, which
  several policies name beside their own.
- **The code names the data product, never a report.** If rows named reports, a product
  would have to accept all of its reports' codes, and a user's grants from every report
  would add up to the widest scope.
- **The hub is the source of truth.** The policy declares the code; the application writes
  the same code.
- **Order of rollout:** the application adds the column and fills it on every existing row
  first. Then the policy declares its code. The other way round closes the product for
  every user.
- **When it is needed:** as soon as a row for a second product is written into a table the
  first product reads. Before that it filters nothing.
- **Not a view per product:** a view takes the grant tables out of Direct Lake.

### What the administrator should be able to do

- **Give access:** pick a persona and fill in its values from pick-lists.
- **Read someone's access:** one screen, one line per dimension.
- **Take access away:** remove the user's rows. No rows is no data.

A grant change needs no deploy and no model release. Measure how long the model takes to
pick up a new row in your own workspace before you promise a time.

## 6. Rows the filter does not reach as you expect

**Fact rows without a parent.** A filter on a dimension reaches a fact through the
relationship. A fact row whose key matches no dimension row is visible only to a user who
sees every row of the dimension. Measure how many such rows each fact has, and what they
are worth in the reports. Then choose:

| Option | Effect | Cost |
|---|---|---|
| Keep them hidden | Restricted users miss those rows; say so in the report | None |
| Give them a parent (`missingParent: unknown-member`, or a placeholder row per company) | Users whose grants match the placeholder see them. A user restricted on a dimension the placeholder leaves empty still does not | A Gold change |
| Filter the fact on its own columns, not through the parent | The fact is filtered only on the dimensions it carries itself, so the others no longer limit it: wider for some users | A model change that affects every measure on the fact |

Adding a filter on the fact's own columns does not by itself show such rows: the
relationship still hides them, and the two filters are ANDed.

**A table with fewer dimensions.** A fact that is not related to the filtered table needs
its own targets, and may lack some dimensions. Skipping a dimension there
(`grantNotApplicable`) opens the table for that restriction. Confirm each one with the
business, above all a personal restriction such as a sales person.

**Public tables.** A table declared public is seen whole by every user of the product.
Before declaring one, ask whether the product needs the table at all. A table left out of
the product through its selection cannot be read, which is safer than a public table and
needs no confirmation from a data owner.

## 7. Moving from an existing security model

- **Grants that differ per report.** A legacy model often holds a scope per report. One
  product has one scope. Load the **narrowest** scope per user and hand the business the
  list of affected users with both scopes, so an administrator can widen where the job
  needs it. Loading the widest shows data people cannot see today.
- **Reports with no security.** If they read tables the product filters, they are filtered
  too. Giving their users the wildcard opens every other report on the product. Filter
  them, or put them on a product of their own.
- **Names to codes.** Legacy grants often hold display names. The lists hold codes. Plan a
  one-time conversion, give it an owner, and return the names that match no code to the
  business. Without it the new tables start empty and every user sees nothing.
- **Count what is lost.** For each pattern the new form drops (combinations, "or", scope
  per report), count the users and what each loses. A handful of users is an exception to
  agree per user; a large group is a reason to revisit section 3.
- **Keep a traceable list** of the legacy requirements with a status each: supported,
  partly, not supported on purpose, or open.

## 8. Checks, and what nothing checks

| Check | State |
|---|---|
| Blank values, padded values, users of the wrong kind, values spelled in two ways | Generated dbt tests on the grant source (warnings) |
| A value that matches nothing in the data | Generated only for a dimension matched with one column of a dimension table. Not for a target on a fact, several target columns, or a lookup |
| A product whose code no row carries | Generated (`kairos_condition_value_present`, warning) |
| A user present in some lists and missing from others | **Not generated.** Such a user sees nothing. Add a query or a test of your own |
| The real grants in each environment | The tests run where the dataplatform's build runs. Check that this includes the environments that hold real grants |

## 9. Before go-live

- The design is accepted: personas, dimensions, form, and the limits of section 4.
- Each open point has an owner: public tables, skipped dimensions, rows without a parent,
  users who lose access.
- The grant tables exist in every environment, and are filled for the test users.
- Measured on your own model: query time for the user with the most grant rows, through
  the route users take (the service, or an embedded report), and the time a grant change
  takes to apply.
- Tested per persona as a user with no workspace role: a global user, a restricted user, a
  user with no rows, and a user missing from one list.
- The warehouse refuses the same users on its SQL endpoint.
