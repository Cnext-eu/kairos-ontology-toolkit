# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Run ``tests/scenarios/rls-hub`` on a dev Fabric workspace, one persona at a time (DD-263).

Not collected by pytest and not run in CI: it needs a Fabric workspace, a warehouse and two
signed-in identities. See ``README.md`` next to this file for setup and for what each
phase does. Phases, in order::

    python -m tests.rls_synthetic.fabric.fabric_run prepare     # hub copy, emit, dbt config
    python -m tests.rls_synthetic.fabric.fabric_run load        # bronze + permission tables
    python -m tests.rls_synthetic.fabric.fabric_run build       # dbt build (Silver, Gold)
    python -m tests.rls_synthetic.fabric.fabric_run deploy      # semantic model + refresh
    python -m tests.rls_synthetic.fabric.fabric_run personas    # the comparison

There are no test users: the persona under test gets the runner's identity in the
grant tables, every other persona keeps its synthetic one, and the model is queried
over XMLA in the ``Reader`` role. The result is compared with the committed
``tests/rls_synthetic/expected/<persona>.json``.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from collections import Counter
from dataclasses import dataclass
from itertools import chain, repeat
from pathlib import Path

import yaml

from kairos_ontology.core.projections.dbt.gold_security.security_sources import (
    grant_sources_path,
)
from tests.rls_synthetic import generate, rls_hub

HERE = Path(__file__).parent
REPO = HERE.parents[2]
FABRIC = "https://api.fabric.microsoft.com/v1"
PBI = "https://api.powerbi.com/v1.0/myorg"
SQL_SCOPE = "https://database.windows.net/"
FABRIC_SCOPE = "https://api.fabric.microsoft.com"
PBI_SCOPE = "https://analysis.windows.net/powerbi/api"

#: Environment variable -> Config field. All required; nothing identifying is committed.
_ENV = {
    "RLS_E2E_TENANT_ID": "tenant",
    "RLS_E2E_WORKSPACE_ID": "workspace_id",
    "RLS_E2E_WORKSPACE_NAME": "workspace_name",
    "RLS_E2E_WAREHOUSE_ID": "warehouse_id",
    "RLS_E2E_SQL_SERVER": "server",
    "RLS_E2E_WAREHOUSE_NAME": "database",
    "RLS_E2E_USER_UPN": "upn",
    "RLS_E2E_USER_OBJECT_ID": "object_id",
}


@dataclass(frozen=True)
class Config:
    tenant: str
    workspace_id: str
    workspace_name: str
    warehouse_id: str
    server: str
    database: str
    upn: str
    object_id: str
    workdir: Path
    model_name: str = "rls-e2e-sales"
    #: XMLA token from a Power BI client app: an Azure CLI token has no dataset scopes.
    pbi_token_file: Path | None = None
    dbt: str = "dbt"

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Config:
        env = dict(os.environ if env is None else env)
        missing = [name for name in _ENV if not env.get(name)]
        if missing:
            raise SystemExit("missing environment variable(s): " + ", ".join(missing))
        workdir = Path(env.get("RLS_E2E_WORKDIR") or Path(tempfile.gettempdir()) / "kairos-rls-e2e")
        token_file = env.get("RLS_E2E_PBI_TOKEN_FILE")
        return cls(
            **{field: env[name] for name, field in _ENV.items()},
            workdir=workdir,
            model_name=env.get("RLS_E2E_MODEL_NAME") or "rls-e2e-sales",
            pbi_token_file=Path(token_file) if token_file else workdir / "pbi.token",
            dbt=env.get("RLS_E2E_DBT") or "dbt",
        )

    @property
    def hub(self) -> Path:
        return self.workdir / "hub"

    @property
    def dbt_project(self) -> Path:
        return self.workdir / "ontology-hub-publish" / "medallion" / "dbt"

    @property
    def model_dir(self) -> Path:
        return self.workdir / "ontology-hub-publish" / "powerbi" / "sales" / "Sales.SemanticModel"


# --- pure parts (unit-tested) ---------------------------------------------------------


def persona_grants(
    persona_name: str | None, upn: str, object_id: str
) -> dict[str, list[tuple[str, str]]]:
    """Every persona's grants; the one under test carries *upn* / *object_id* instead."""
    grants: dict[str, list[tuple[str, str]]] = {}
    for persona in generate.PERSONAS:
        if persona.name == persona_name:
            user = upn if persona.stored_as == "upn" else object_id
        else:
            user = persona.upn if persona.stored_as == "upn" else persona.object_id
        for table, keys in persona.grants.items():
            grants.setdefault(table, []).extend((user, key) for key in keys)
    return grants


def compare(expected: dict, actual: dict) -> list[str]:
    """Problems between an expectation and what the engine showed; empty when they agree.

    Keys are compared case-folded and counted: the engine stores text case-insensitively,
    so rows ``BE`` and ``be`` both come back with one spelling (#1181).
    """
    problems = []
    for table, keys in expected["tables"].items():
        shown = Counter(key.casefold() for key in actual["tables"][table])
        want = Counter(key.casefold() for key in keys)
        leaked, blocked = sorted((shown - want).elements()), sorted((want - shown).elements())
        if leaked:
            problems.append(f"LEAK {table}: {leaked[:10]} ({len(leaked)})")
        if blocked:
            problems.append(f"OVER-BLOCKED {table}: {blocked[:10]} ({len(blocked)})")
    for table, rows in expected["grants"].items():
        want = sorted([user.casefold(), key.casefold()] for user, key in rows)
        if actual["grants"][table] != want:
            problems.append(
                f"GRANTS {table}: shown {actual['grants'][table]} want {want}"
            )
    return problems


# --- Azure access ---------------------------------------------------------------------

_tokens: dict[str, tuple[float, str]] = {}


def token(config: Config, resource: str) -> str:
    cached = _tokens.get(resource)
    if cached and cached[0] > time.time() + 300:
        return cached[1]
    command = "az account get-access-token --tenant {} --resource {} -o json"
    out = subprocess.run(
        command.format(config.tenant, resource),
        capture_output=True,
        text=True,
        check=True,
        shell=True,
    )
    data = json.loads(out.stdout)
    _tokens[resource] = (float(data.get("expires_on", time.time() + 3000)), data["accessToken"])
    return data["accessToken"]


def sql(config: Config):
    import pyodbc

    raw = token(config, SQL_SCOPE).encode("utf-8")
    encoded = bytes(chain.from_iterable(zip(raw, repeat(0))))
    attrs = {1256: struct.pack("<i", len(encoded)) + encoded}  # SQL_COPT_SS_ACCESS_TOKEN
    return pyodbc.connect(
        f"Driver={{ODBC Driver 18 for SQL Server}};Server={config.server};"
        f"Database={config.database};Encrypt=yes;TrustServerCertificate=no",
        attrs_before=attrs,
        autocommit=True,
    )


def _fill(cur, schema: str, name: str, columns: list[tuple[str, str]], rows: list[list[str]]):
    """Create once, then empty and refill: a DROP makes Direct Lake framing fail."""
    cur.execute(f"IF SCHEMA_ID('{schema}') IS NULL EXEC('CREATE SCHEMA [{schema}]')")
    definition = ", ".join(f"[{column}] {kind}" for column, kind in columns)
    cur.execute(
        f"IF OBJECT_ID('[{schema}].[{name}]') IS NULL "
        f"CREATE TABLE [{schema}].[{name}] ({definition})"
    )
    cur.execute(f"DELETE FROM [{schema}].[{name}]")
    marks = "(" + ", ".join("?" for _ in columns) + ")"
    for start in range(0, len(rows), 200):
        chunk = rows[start : start + 200]
        cur.execute(
            f"INSERT INTO [{schema}].[{name}] VALUES " + ", ".join(marks for _ in chunk),
            [value for row in chunk for value in row],
        )


def _request(method: str, url: str, bearer: str, **kwargs):
    import requests

    response = requests.request(
        method, url, headers={"Authorization": f"Bearer {bearer}"}, timeout=120, **kwargs
    )
    if response.status_code >= 400:
        raise RuntimeError(f"{response.status_code} {response.text}")
    return response


def _fabric(config: Config, method: str, url: str, **kwargs) -> dict:
    """A Fabric REST call, following a long-running operation to its result."""
    import requests

    bearer = token(config, FABRIC_SCOPE)
    response = _request(method, url, bearer, **kwargs)
    if response.status_code != 202:
        return response.json() if response.text else {}
    location = response.headers["Location"]
    while True:
        time.sleep(int(response.headers.get("Retry-After", 3)))
        response = _request("GET", location, bearer)
        state = response.json().get("status")
        if state == "Succeeded":
            break
        if state in ("Failed", "Undefined"):
            raise RuntimeError(json.dumps(response.json(), indent=2))
    result = requests.get(
        location + "/result", headers={"Authorization": f"Bearer {bearer}"}, timeout=60
    )
    return result.json() if result.status_code == 200 and result.text else {}


# --- phases ---------------------------------------------------------------------------


def _cli(config: Config, *args: str) -> None:
    env = {**os.environ, "KAIROS_SKILL_CONTEXT": "1"}
    subprocess.run(
        ["uv", "run", "--project", str(REPO), "kairos-ontology", *args],
        cwd=config.hub,
        env=env,
        check=True,
    )


def prepare(config: Config, policy: str | None = None) -> None:
    """Copy the hub, bind it to the workspace, emit dbt and TMDL, configure the dbt project.

    *policy*, when given, replaces the hub's ``model/security/sales.ttl``: the grant-table
    run (``grants_run``) deploys the same hub under another policy.
    """
    if config.workdir.exists():
        shutil.rmtree(config.workdir)
    shutil.copytree(rls_hub.HUB, config.hub)
    if policy is not None:
        (config.hub / "model" / "security" / "sales.ttl").write_text(policy, encoding="utf-8")
    settings_path = config.hub / "kairos.yaml"
    settings = yaml.safe_load(settings_path.read_text(encoding="utf-8"))
    settings["gold"]["direct_lake_connection"]["environments"]["DEV"] = {
        "workspace_id": config.workspace_id,
        "item_id": config.warehouse_id,
    }
    settings_path.write_text(yaml.safe_dump(settings, sort_keys=False), encoding="utf-8")
    _cli(config, "compile", rls_hub.PRODUCT, "--emit", "--confirm-emit")
    _cli(config, "emit-gold", rls_hub.PRODUCT, "--confirm-emit")

    project = config.dbt_project
    macro = REPO / "src/kairos_ontology/scaffold/dataplatform/macros/generate_schema_name.sql"
    shutil.copy(macro, project / "macros" / macro.name)
    # Bronze and grant tables both live in the warehouse here; a dataplatform binds
    # them in its _sources.yml with `overrides:` instead.
    for relative, schema in (
        ("models/silver/_erp__sources.yml", "erp"),
        (grant_sources_path(rls_hub.PRODUCT), "permissions"),
    ):
        path = project / relative
        sources = yaml.safe_load(path.read_text(encoding="utf-8"))
        sources["sources"][0].update(database=config.database, schema=schema)
        path.write_text(yaml.safe_dump(sources, sort_keys=False), encoding="utf-8")
    profile = {
        "kairos_medallion_project": {
            "target": "dev",
            "outputs": {
                "dev": {
                    "type": "fabric",
                    "driver": "ODBC Driver 18 for SQL Server",
                    "server": config.server,
                    "database": config.database,
                    "schema": "dbo",
                    "authentication": "token_credential",
                    "credential_class": "azure.identity.AzureCliCredential",
                    "credential_kwargs": {"tenant_id": config.tenant},
                    "threads": 4,
                }
            },
        }
    }
    (project / "profiles.yml").write_text(yaml.safe_dump(profile), encoding="utf-8")
    print(f"prepared {config.workdir}")


def load(config: Config) -> None:
    """Bronze source tables and the grant tables, in the warehouse."""
    rows = rls_hub.product_rows()
    with sql(config) as conn:
        cur = conn.cursor()
        _fill(
            cur,
            "erp",
            "countries",
            [("country_code", "varchar(10)"), ("country_name", "varchar(100)")],
            [[r["country_code"], r["country_name"]] for r in rows[rls_hub.DIM_COUNTRY]],
        )
        _fill(
            cur,
            "erp",
            "clients",
            [
                ("client_id", "varchar(30)"),
                ("client_name", "varchar(200)"),
                ("country", "varchar(10)"),
                ("city", "varchar(100)"),
                ("client_type", "varchar(20)"),
            ],
            [
                [r["client_id"], f"Synthetic client {r['client_id']}", r["country"], r["city"]]
                + [r["client_type"]]
                for r in rows[rls_hub.DIM_CLIENT]
            ],
        )
        _fill(
            cur,
            "erp",
            "invoices",
            [
                ("invoice_id", "varchar(30)"),
                ("client_id", "varchar(30)"),
                ("amount", "decimal(18,2)"),
                ("invoice_date", "date"),
            ],
            [
                [r["invoice_id"], r["client_id"], r["amount"], r["invoice_date"]]
                for r in rows[rls_hub.FACT_INVOICE]
            ],
        )
        _fill(
            cur,
            "erp",
            "exchange_rates",
            [("currency_code", "char(3)"), ("rate_date", "date"), ("rate", "decimal(18,6)")],
            [[r["currency_code"], r["rate_date"], r["rate"]] for r in rows[rls_hub.FACT_RATE]],
        )
    load_permissions(config, persona_grants(None, config.upn, config.object_id))
    print("bronze and permission tables loaded")


def load_permissions(config: Config, grants: dict[str, list[tuple[str, str]]]) -> None:
    with sql(config) as conn:
        cur = conn.cursor()
        for name, key in rls_hub.GRANT_KEYS.items():
            _fill(
                cur,
                "permissions",
                name,
                [("user_reference", "varchar(200)"), (key, "varchar(100)")],
                [list(item) for item in grants.get(name, [])],
            )


def build(config: Config) -> None:
    for command in (["deps"], ["build"]):
        subprocess.run(
            [config.dbt, *command, "--profiles-dir", "."], cwd=config.dbt_project, check=True
        )


def _parts(config: Config) -> list[dict]:
    """The emitted model, with the runner added as the one member of the role."""
    parts = []
    for path in sorted(config.model_dir.rglob("*")):
        if not path.is_file() or path.name == ".platform":
            continue
        relative = path.relative_to(config.model_dir).as_posix()
        data = path.read_bytes()
        if relative == "definition/roles/security.tmdl":
            member = f"\tmodelPermission: read\n\n\tmember '{config.upn}'\n\t\tidentityProvider: AzureAD\n"
            data = data.decode("utf-8").replace("\tmodelPermission: read\n", member, 1).encode()
        parts.append(
            {
                "path": relative,
                "payload": base64.b64encode(data).decode(),
                "payloadType": "InlineBase64",
            }
        )
    return parts


def model_id(config: Config) -> str | None:
    url = f"{FABRIC}/workspaces/{config.workspace_id}/semanticModels"
    items = _fabric(config, "GET", url)["value"]
    return next((item["id"] for item in items if item["displayName"] == config.model_name), None)


def deploy(config: Config) -> None:
    existing = model_id(config)
    definition = {"parts": _parts(config)}
    base = f"{FABRIC}/workspaces/{config.workspace_id}/semanticModels"
    if existing is None:
        body = {"displayName": config.model_name, "definition": definition}
        _fabric(config, "POST", base, json=body)
    else:
        _fabric(
            config, "POST", f"{base}/{existing}/updateDefinition", json={"definition": definition}
        )
    refresh(config)
    print(f"deployed and refreshed {config.model_name} ({model_id(config)})")


def refresh(config: Config, attempts: int = 6) -> None:
    for attempt in range(attempts):
        try:
            return _refresh_once(config)
        except RuntimeError as exc:
            if attempt == attempts - 1:
                raise
            print(f"     refresh retry {attempt + 1}: {str(exc)[:120]}")
            time.sleep(20)


def _refresh_once(config: Config) -> None:
    bearer = token(config, PBI_SCOPE)
    base = f"{PBI}/groups/{config.workspace_id}/datasets/{model_id(config)}/refreshes"
    started = _request(
        "POST", base, bearer, json={"type": "full", "notifyOption": "NoNotification"}
    )
    request_id = started.headers.get("RequestId") or started.headers.get("x-ms-request-id")
    while True:
        time.sleep(3)
        runs = _request("GET", base + "?$top=10", bearer).json()["value"]
        latest = next((run for run in runs if run.get("requestId") == request_id), None)
        if latest and latest["status"] not in ("Unknown", "NotStarted", "InProgress"):
            break
    if latest["status"] != "Completed":
        raise RuntimeError(json.dumps(latest, indent=2))


class Xmla:
    """One XMLA session through the small ADOMD.NET tool in ``xmla/``."""

    def __init__(self, config: Config, role: str):
        exe = config.workdir / "xmla" / "xmla.exe"
        if not exe.is_file():
            subprocess.run(
                ["dotnet", "build", str(HERE / "xmla"), "-c", "Release", "-o", str(exe.parent)],
                check=True,
            )
        if not config.pbi_token_file or not config.pbi_token_file.is_file():
            raise SystemExit(f"no Power BI token at {config.pbi_token_file}; see README.md")
        env = {**os.environ, "XMLA_TOKEN": config.pbi_token_file.read_text().strip()}
        source = f"powerbi://api.powerbi.com/v1.0/{config.tenant}/{config.workspace_name}"
        self.proc = subprocess.Popen(
            [str(exe), source, config.model_name, role],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            env=env,
            bufsize=1,
        )
        first = json.loads(self.proc.stdout.readline() or '{"error": "xmla exited"}')
        if not first.get("ready"):
            raise RuntimeError(first)

    def run(self, dax: str) -> list[dict]:
        self.proc.stdin.write(json.dumps(dax) + "\n")
        self.proc.stdin.flush()
        out = json.loads(self.proc.stdout.readline())
        if "error" in out:
            raise RuntimeError(f"{out['error']}\n{dax}")
        return out["rows"]

    def close(self) -> None:
        self.proc.kill()


_QUERIES = {
    rls_hub.DIM_COUNTRY: 'EVALUATE SELECTCOLUMNS(dim_country, "k", dim_country[country_code])',
    rls_hub.DIM_CLIENT: 'EVALUATE SELECTCOLUMNS(dim_client, "k", dim_client[client_id])',
    rls_hub.FACT_INVOICE: 'EVALUATE SELECTCOLUMNS(fact_invoice, "k", fact_invoice[invoice_id])',
    rls_hub.FACT_RATE: (
        'EVALUATE SELECTCOLUMNS(fact_exchange_rate, "k", fact_exchange_rate[currency_code] '
        '& "|" & FORMAT(fact_exchange_rate[rate_date], "yyyy-MM-dd"))'
    ),
}


#: Queried directly, as a Build user could: hidden is not secured (#1200).
_LOOKUP_QUERY = (
    f'EVALUATE SELECTCOLUMNS({rls_hub.LOOKUP_COPY}, "k", {rls_hub.LOOKUP_COPY}[client_id])'
)


def _granted(session: Xmla) -> dict[str, list[list[str]]]:
    out = {}
    for name, key in rls_hub.GRANT_KEYS.items():
        table = f"grant_{name}"
        rows = session.run(
            f'EVALUATE SELECTCOLUMNS({table}, "u", {table}[user_reference], "k", {table}[{key}])'
        )
        out[table] = sorted([row["[u]"].casefold(), (row["[k]"] or "").casefold()] for row in rows)
    return out


def _sync(config: Config, grants: dict[str, list[tuple[str, str]]], tries: int = 12) -> None:
    """Refresh until the model holds exactly the warehouse rows.

    The warehouse publishes its Delta log to OneLake a little after the SQL commits, so a
    refresh right after the load can frame the previous persona's grants.
    """
    want = {
        f"grant_{name}": sorted(
            [user.casefold(), key.casefold()] for user, key in grants.get(name, [])
        )
        for name in rls_hub.GRANT_KEYS
    }
    for attempt in range(tries):
        time.sleep(10)
        refresh(config)
        admin = Xmla(config, "-")
        try:
            if _granted(admin) == want:
                print(f"     in sync after {attempt + 1} refresh(es)")
                return
        finally:
            admin.close()
    raise RuntimeError("the model never caught up with the warehouse")


def personas(config: Config, only: str = "", oid: str = "real") -> int:
    """Compare each persona with its expectation. *oid*: ``real`` or ``session``.

    ``session`` stores object-ID grants under the lowercase UPN, which is what
    ``USEROBJECTID()`` returns in an XMLA ``Roles=`` session (finding on #1178).
    """
    object_id = config.object_id if oid == "real" else config.upn.lower()
    rows = rls_hub.product_rows()
    committed = {
        path.stem: json.loads(path.read_text(encoding="utf-8"))
        for path in rls_hub.EXPECTED_DIR.glob("*.json")
    }
    report = []
    try:
        for persona in generate.PERSONAS:
            if only and persona.name != only:
                continue
            grants = persona_grants(persona.name, config.upn, object_id)
            load_permissions(config, grants)
            _sync(config, grants)
            me = generate.Persona(
                persona.name, config.upn, object_id, persona.grants, persona.stored_as
            )
            expected = rls_hub.expected_for(me, rows, grants)
            if expected["tables"] != committed[persona.name]["tables"]:
                raise RuntimeError(f"{persona.name}: the identity swap changed visibility")
            lookup = rls_hub.expected_lookup(me, rows, grants)
            expected["tables"] = {**expected["tables"], rls_hub.LOOKUP_COPY: lookup}
            session = Xmla(config, rls_hub.ROLE)
            try:
                actual = {
                    "tables": {
                        table: sorted((row["[k]"] or "") for row in session.run(dax))
                        for table, dax in _QUERIES.items()
                    },
                    "grants": _granted(session),
                }
                actual["tables"][rls_hub.LOOKUP_COPY] = sorted(
                    (row["[k]"] or "") for row in session.run(_LOOKUP_QUERY)
                )
                who = session.run('EVALUATE ROW("upn", USERPRINCIPALNAME(), "oid", USEROBJECTID())')
            finally:
                session.close()
            problems = compare(expected, actual)
            counts = {table: len(keys) for table, keys in actual["tables"].items()}
            status = "FAIL" if problems else "PASS"
            print(f"{status} {persona.name:18} {counts}")
            for line in problems:
                print("     ", line)
            report.append(
                {"persona": persona.name, "status": status, "counts": counts}
                | {"problems": problems, "functions": who[0]}
            )
    finally:
        load_permissions(config, persona_grants(None, config.upn, object_id))
    path = config.workdir / f"report-{oid}.json"
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"report: {path}")
    return 1 if any(item["status"] == "FAIL" for item in report) else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("phase", choices=["prepare", "load", "build", "deploy", "personas"])
    parser.add_argument("--persona", default="", help="run one persona only")
    parser.add_argument(
        "--object-id",
        choices=["real", "session"],
        default="real",
        dest="oid",
        help="which value object-ID grants carry (see personas())",
    )
    args = parser.parse_args(argv)
    config = Config.from_env()
    if args.phase == "personas":
        return personas(config, args.persona, args.oid)
    {"prepare": prepare, "load": load, "build": build, "deploy": deploy}[args.phase](config)
    return 0


if __name__ == "__main__":
    sys.exit(main())
