# Dev Fabric run of `rls-hub` (DD-263, #1178)

CI interprets the generated row filters with `tests/rls_synthetic/dax_eval.py`. This harness
runs the same hub in a real Fabric workspace so the **engine** evaluates them, and compares
every persona's view with the committed `tests/rls_synthetic/expected/<persona>.json`.

It is run by hand, by a maintainer, against a dedicated dev workspace. Never point it at a
customer workspace; it loads only synthetic data. It is the starting point for
`rls-fabric-e2e.yml`.

## What it needs

- A Fabric workspace with a Warehouse (the Gold item). Bronze and the entitlement tables are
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
| `build` | `dbt deps` and `dbt build`. Expect three warnings: a grant for a country no row has, and `kairos_case_collision` on `dim_country.country_code` (`BE`/`be`) and `dim_client.city` (`Antwerp`/`ANTWERP`) |
| `deploy` | creates or updates the semantic model, with the runner as the one member of `Reader`, and refreshes it |
| `personas` | per persona: rewrite the entitlement tables, refresh until the model holds them, query over XMLA with `Roles=Reader`, compare. Exit code 1 on any difference |

There are no test users. The persona under test gets the runner's identity in the
entitlement tables, every other persona keeps its synthetic one, so the runner sees exactly
what that persona would see.

`--object-id session` stores the object-ID grants under the runner's lowercase UPN instead
of the object ID: in an XMLA `Roles=` session `USEROBJECTID()` returns the UPN. With the
default (`real`) only the personas whose grants are stored by UPN can pass in that session.

## Things that bit the first run

- Refill the entitlement tables with `DELETE`, never `DROP`: a dropped table fails framing.
- The warehouse publishes its Delta log to OneLake after the commit; a refresh straight after
  can frame the previous rows. `personas` refreshes until the model's rows equal the warehouse.
- Open a new XMLA session per persona; a long-lived one returned rows from before the refresh.
- REST `executeQueries` with `impersonatedUserName` and embed tokens with an effective identity
  are both refused for Direct Lake with SSO, which is what the toolkit emits.
