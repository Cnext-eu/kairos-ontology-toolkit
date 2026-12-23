# Dev Fabric run of `rls-hub` (DD-263, #1178)

CI interprets the generated row filters with `tests/rls_synthetic/dax_eval.py`. This harness
runs the same hub in a real Fabric workspace so the **engine** evaluates them, and compares
every persona's view with the committed `tests/rls_synthetic/expected/<persona>.json`.

It is run by hand, by a maintainer, against a dedicated dev workspace. Never point it at a
customer workspace; it loads only synthetic data. It is the starting point for
`rls-fabric-e2e.yml`.

## What it needs

- A Fabric workspace with a Warehouse (the Gold item). Bronze and the grant tables are
  created in that warehouse too, in schemas `erp` and `permissions`.
- Azure CLI signed in to the workspace's tenant (`az login --tenant <id>`); the harness always
  passes `--tenant`, so another default subscription does no harm. It is used for SQL, the
  Fabric REST API, refreshes and dbt.
- A **Power BI token** for XMLA, in a file. An Azure CLI token is refused by XMLA: its only
  scope is `user_impersonation`. One way to get a token from Microsoft's Power BI module:

  ```powershell
  Install-Module MicrosoftPowerBIMgmt.Profile -Scope CurrentUser
  Connect-PowerBIServiceAccount -Tenant <tenant-id>
  (Get-PowerBIAccessToken -AsString) -replace '^Bearer ', '' | Set-Content <file> -NoNewline
  ```

  In a session without a window, set `"ForceDeviceCodeAuthentication": true` in the module's
  `lib/netstandard2.0/settings.json` to sign in with a device code (set it back afterwards).
- ODBC Driver 18 for SQL Server, the .NET SDK (the XMLA tool targets .NET Framework 4.7.2, so
  Windows), Python packages `pyodbc` and `requests`, and `dbt-fabric` (1.12 or later).
  The ADOMD.NET client is restored from NuGet at build time; nothing is bundled.

## Configuration

All environment variables; nothing identifying is committed.

| Variable | Meaning |
|---|---|
| `RLS_E2E_TENANT_ID` | Entra tenant of the workspace |
| `RLS_E2E_WORKSPACE_ID`, `RLS_E2E_WORKSPACE_NAME` | the workspace |
| `RLS_E2E_WAREHOUSE_ID`, `RLS_E2E_WAREHOUSE_NAME` | the warehouse |
| `RLS_E2E_SQL_SERVER` | the warehouse SQL endpoint (`….datawarehouse.fabric.microsoft.com`) |
| `RLS_E2E_USER_UPN`, `RLS_E2E_USER_OBJECT_ID` | the person running it, who stands in for each persona |
| `RLS_E2E_PBI_TOKEN_FILE` | Power BI token file (default `<workdir>/pbi.token`) |
| `RLS_E2E_WORKDIR` | scratch folder (default `<temp>/kairos-rls-e2e`) |
| `RLS_E2E_DBT` | dbt executable (default `dbt`) |
| `RLS_E2E_MODEL_NAME` | semantic model name (default `rls-e2e-sales`) |

## Running

```bash
uv run --with pyodbc --with requests python -m tests.rls_synthetic.fabric.fabric_run prepare
uv run --with pyodbc --with requests python -m tests.rls_synthetic.fabric.fabric_run load
uv run --with pyodbc --with requests python -m tests.rls_synthetic.fabric.fabric_run build
uv run --with pyodbc --with requests python -m tests.rls_synthetic.fabric.fabric_run deploy
uv run --with pyodbc --with requests python -m tests.rls_synthetic.fabric.fabric_run personas
```

| Phase | Does |
|---|---|
| `prepare` | copies the hub, binds `kairos.yaml` to the warehouse, runs `compile --emit` and `emit-gold`, writes `profiles.yml`, the dataplatform's `generate_schema_name` macro and the source bindings |
| `load` | creates and fills `erp.*` and `permissions.*` in the warehouse |
| `build` | `dbt deps` and `dbt build`. Expect three warnings: a grant for a country no row has, and `kairos_case_collision` on `dim_country.country_code` (`BE`/`be`) and `dim_client.city` (`Antwerp`/`ANTWERP`). `kairos_user_identity_format` also warns on each grant table that holds a synthetic object ID (`oid-...`), which is not a real one |
| `deploy` | creates or updates the semantic model and refreshes it. It writes the runner as a member of `Reader`, which the service ignores (see "A restricted user"); the runs pass because the runner is a workspace admin using `Roles=` |
| `personas` | per persona: rewrite the grant tables, refresh until the model holds them, query over XMLA with `Roles=Reader`, compare. Exit code 1 on any difference |

There are no test users. The persona under test gets the runner's identity in the
grant tables, every other persona keeps its synthetic one, so the runner sees exactly
what that persona would see.

`--object-id session` stores the object-ID grants under the runner's lowercase UPN instead
of the object ID: in an XMLA `Roles=` session `USEROBJECTID()` returns the UPN. With the
default (`real`) only the personas whose grants are stored by UPN can pass in that session.

## Things that bit the first run

- Refill the grant tables with `DELETE`, never `DROP`: a dropped table fails framing.
- The warehouse publishes its Delta log to OneLake after the commit; a refresh straight after
  can frame the previous rows. `personas` refreshes until the model's rows equal the warehouse.
- Open a new XMLA session per persona; a long-lived one returned rows from before the refresh.
- REST `executeQueries` with `impersonatedUserName` and embed tokens with an effective identity
  are both refused for Direct Lake with SSO, which is what the toolkit emits.

## The grant-table run (DD-265, #1194)

`grants_run.py` deploys the same hub under another policy: one grant table,
`permissions.ClientGrants`, whose grants the row filter of `dim_client` evaluates
(`tests/rls_synthetic/grants_hub.py`). Same setup and variables; give it its own
`RLS_E2E_WORKDIR` and `RLS_E2E_MODEL_NAME`, or it replaces the other run's model.

```bash
uv run --with pyodbc --with requests python -m tests.rls_synthetic.fabric.grants_run prepare
uv run --with pyodbc --with requests python -m tests.rls_synthetic.fabric.grants_run load
uv run --with pyodbc --with requests python -m tests.rls_synthetic.fabric.grants_run build
uv run --with pyodbc --with requests python -m tests.rls_synthetic.fabric.grants_run deploy
uv run --with pyodbc --with requests python -m tests.rls_synthetic.fabric.grants_run personas
```

`load` also fills `permissions.ClientGrants`; `build` and `deploy` are the phases above.
`personas` rewrites the grant table per persona, refreshes until the model holds it, queries
over XMLA with `Roles=Reader` and compares with `grants_hub.expected_for`. It takes
`--object-id session` like `fabric_run`. Expect warnings
from `build`: the personas hold blank and null grants on purpose.

Run on a dev workspace on 2026-12-08 (#1194), with `--object-id session` (see above: in an
XMLA `Roles=` session `USEROBJECTID()` returns the UPN, so with the default only the persona
stored by UPN can pass). All ten personas passed, and so did the eight of `fabric_run` with
their one-dimension grant tables. That settles on a real engine what the CI interpreter only
models: `==` between a text column and a text literal, `TRIM ( ... ) <> ""` on a blank, as a
filter argument and inside `FILTER`, and `FILTER` over a table variable inside a row filter on
a Direct Lake model. The run uses a handful of grants per user; the next section covers a
user with hundreds of grants on a large table.

## A dimension that does not apply to one table (#1197)

`--partial` deploys the grant run under `grants_hub.PARTIAL_POLICY_TTL`: the same
`ClientGrants` table also filters `dim_country`, on the country only. City and client type
are declared `grantNotApplicable` there, so the country filter keeps only their blank guards.
`dim_client` is filtered as before and is also reached from `dim_country` through its
relationship. Give it its own workdir and model name.

```bash
uv run --with pyodbc --with requests python -m tests.rls_synthetic.fabric.grants_run prepare --partial
uv run --with pyodbc --with requests python -m tests.rls_synthetic.fabric.grants_run load
uv run --with pyodbc --with requests python -m tests.rls_synthetic.fabric.grants_run build
uv run --with pyodbc --with requests python -m tests.rls_synthetic.fabric.grants_run deploy
uv run --with pyodbc --with requests python -m tests.rls_synthetic.fabric.grants_run personas --partial --object-id session
```

`prepare` deletes the workdir, so keep the token file (`RLS_E2E_PBI_TOKEN_FILE`) and any
file of settings outside it. `build` needs dbt-fabric 1.12 or later: 1.10 fails with
"Authentication token is missing" on `token_credential`. A separate environment is enough
(`uv venv <dir>`, `uv pip install --python <dir>/Scripts/python.exe "dbt-fabric>=1.12"
azure-identity`, then `RLS_E2E_DBT=<dir>/Scripts/dbt.exe`).

Run on a dev workspace on 2026-12-08 with `--object-id session`: all ten personas passed.
The engine filtered `dim_country` on the country alone (`two-lanes` 3 countries, `be-sme`
2, `de-or-corporate`, open on the client type only, all 8), dropped every grant of
`blank-grant` there too (0 countries, among them a `BE` grant with a blank city), and left
`dim_client` and the invoices exactly as under the policy without the term.

## A restricted user (#1200)

Every run above is the maintainer, a workspace admin, impersonating the role. That tests the
filters, not the access path. On 2026-12-08 a second account without admin rights was given
the `--partial` model (shared with Read and Build, added to `Reader` in the service) and one
grant, that of persona `be-sme`. Its queries went over REST `executeQueries`, as itself.

| Setup | The model | Directly |
|---|---|---|
| as emitted (single sign-on), no workspace role | every query fails, even a constant: "The data connection is unable to connect to the data source because Entra ID authentication failed" (REST, XMLA and the browser) | OneLake 403; SQL login refused |
| as emitted, workspace Viewer | fails the same way | SQL endpoint: all 61 clients, 92 invoices and 15 grant rows; OneLake 403 |
| bound to a fixed-identity connection (OAuth as the admin, single sign-on off), no workspace role | 9 clients, 10 invoices, 2 countries, as `be-sme` expects; 1 row of the grant table, its own | OneLake 403 |

More from that run:

- `CROSSFILTER(..., None)`, `ALL(dim_client)` and `REMOVEFILTERS()` around the invoice count
  all returned the same 10.
- `GenerateToken` with an effective identity is refused under single sign-on ("Creating embed
  token with effective identity is not supported for this datasource") and accepted with the
  fixed identity.
- Members in the deployed definition are ignored: the definition read back has none. A member
  added in the service survives `updateDefinition`.
- A user in no role gets `RLSNotAuthorizedForModel`; one without a Power BI licence
  `UserNotLicensed`. REST `executeQueries` needs Build. Adding a workspace Viewer role resets a
  Build permission shared on the model to Read.
- In a REST session `USEROBJECTID()` returned the UPN, as in an XMLA `Roles=` session.
- Not solved: a connection with the **workspace identity** (workspace Contributor, so ReadData
  and ReadAll on the warehouse) could not refresh the model: "source tables either do not
  exist or access was denied".
- Not explained: more than 20 minutes after the Viewer role was removed, the account, listed
  on neither the workspace nor the warehouse, still read every row over the SQL endpoint.

### Again on 5.40.0rc4 (2026-12-23)

Built with dbt 1.12.8 and dbt-fabric 1.12.0, `personas --object-id session`:

- **Lookup copies are filtered (#1200 B1).** All eight personas passed, the copy included. With
  the grants of `be-antwerp`, a model deployed before the filter shows all 61 rows of
  `security_lookup_dim_client`; rc4 shows 15. Both show the same 9 invoices, and query times did
  not differ (medians of 5 fresh sessions, 115 to 130 ms). The tables are small; the cost on a
  large lookup table was not measured.
- **`kairos_not_padded` needs its end marker.** On the warehouse `'BE ' <> trim('BE ')` is false;
  the test reports `' BE'`, `'BE '` and `' BE '`.
- **The workspace identity works now.** With the connection and permissions of 2026-12-08
  unchanged, a model bound to it refreshed, and an admin's query returned every row. So the
  earlier failure was not a missing permission; the likely cause is a delay before the permission
  took effect. A restricted user through this connection is still to be tested.

## The grant filter at size

`grants_scale.py` runs on top of a `grants_run` deployment and measures what the filter
costs. It adds 2,000,000 clients and 4,000,000 invoices to the warehouse, then gives the
runner 1, 4, 40 and 300 grants in turn (next to 7,000 grants of other users) and times a
fresh session each time. It also checks the number of visible clients.

```bash
uv run --with pyodbc --with requests python -m tests.rls_synthetic.fabric.grants_scale scale
uv run --with pyodbc --with requests python -m tests.rls_synthetic.fabric.grants_run build
uv run --with pyodbc --with requests python -m tests.rls_synthetic.fabric.grants_run deploy
uv run --with pyodbc --with requests python -m tests.rls_synthetic.fabric.grants_scale measure
```

Run on a dev workspace on 2026-12-08. Every count was right. Seconds:

| Grants | Visible clients | First query | Invoice count | Page | Page again | No role: first | No role: page |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 4,762 | 2.56 | 0.85 | 1.01 | 0.89 | 0.35 | 0.17 |
| 4 | 19,048 | 1.83 | 0.94 | 0.89 | 0.63 | 0.36 | 0.17 |
| 40 | 190,480 | 1.90 | 1.03 | 1.14 | 0.61 | 0.40 | 0.31 |
| 300 | 1,428,600 | 1.83 | 1.06 | 1.22 | 1.28 | 0.43 | 0.16 |

"Page" is one grouped query over both tables; "page again" is the fastest of three repeats
in the same session. One run each, over XMLA from a laptop, so read the figures to the
nearest half second. The cost does not grow with the number of grants.

`scale` leaves its rows in the warehouse (client ids `S<n>`, invoice ids `SI<n>`, country
codes `K<n>`); running it again replaces them.
