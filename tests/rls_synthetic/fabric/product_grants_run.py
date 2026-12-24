# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Two data products over one grant table on a dev Fabric workspace (DD-274, #1305).

Not collected by pytest and not run in CI. Same setup and environment variables as
``fabric_run`` (see ``README.md``). The hub is deployed twice, as two semantic models,
both reading ``permissions.ProductGrants``; ``--run`` picks which. Give each run its own
``RLS_E2E_WORKDIR`` and ``RLS_E2E_MODEL_NAME``. Phases, per run::

    python -m tests.rls_synthetic.fabric.product_grants_run prepare --run sales
    python -m tests.rls_synthetic.fabric.product_grants_run load
    python -m tests.rls_synthetic.fabric.product_grants_run build
    python -m tests.rls_synthetic.fabric.product_grants_run deploy
    python -m tests.rls_synthetic.fabric.product_grants_run personas --run sales

``prepare`` sets the model's Direct Lake behaviour to ``directLakeOnly``, so a query that
would fall back to DirectQuery fails instead of passing slowly. ``personas`` checks, per
persona: the Gold tables, the persona's own rows of the hidden grant table (as a user with
Build permission would query it), and that every partition of the model is Direct Lake.
"""

from __future__ import annotations

import argparse
import json
import sys
import time

from tests.rls_synthetic import product_grants_hub as kit
from tests.rls_synthetic import rls_hub
from tests.rls_synthetic.fabric import fabric_run
from tests.rls_synthetic.fabric.fabric_run import Config

_KINDS = {
    "user_reference": "varchar(200)",
    "grant_id": "int",
    kit.CONDITION_COLUMN: "varchar(50)",
    "country_reference": "varchar(10)",
    "city_reference": "varchar(100)",
    "type_reference": "varchar(20)",
}
_COLUMNS = [(column, _KINDS[column]) for column in kit.GRANT_COLUMNS]
_DIRECT_LAKE_ONLY = "\tdirectLakeBehavior: directLakeOnly"


# --- pure parts (unit-tested) ---------------------------------------------------------


def grant_table_rows(rows: list[dict[str, object]]) -> list[list[object]]:
    """Grant rows in the column order of the warehouse table."""
    return [[row[column] for column in kit.GRANT_COLUMNS] for row in rows]


def direct_lake_only(model_tmdl: str) -> str:
    """``model.tmdl`` with ``directLakeBehavior: directLakeOnly`` under ``model Model``."""
    if _DIRECT_LAKE_ONLY in model_tmdl:
        return model_tmdl
    head, separator, tail = model_tmdl.partition("model Model\n")
    if not separator:
        raise ValueError("model.tmdl has no 'model Model' line")
    return f"{head}{separator}{_DIRECT_LAKE_ONLY}\n{tail}"


def partition_problems(partitions: list[dict], tables: list[dict]) -> list[str]:
    """Partitions whose mode differs from the Gold tables': each security table must be
    read as Gold is, in Direct Lake (``INFO.PARTITIONS`` and ``INFO.TABLES`` rows)."""
    names = {row["[ID]"]: row["[Name]"] for row in tables}
    modes = {names.get(row["[TableID]"], row["[TableID]"]): row["[Mode]"] for row in partitions}
    gold = modes.get(rls_hub.DIM_CLIENT)
    if gold is None:
        return [f"no partition for {rls_hub.DIM_CLIENT}"]
    if kit.MODEL_TABLE not in modes:
        return [f"no partition for {kit.MODEL_TABLE}"]
    return [
        f"PARTITION {name} mode {mode}, {rls_hub.DIM_CLIENT} mode {gold}"
        for name, mode in sorted(modes.items())
        if mode != gold
    ]


# --- phases ---------------------------------------------------------------------------


def prepare(config: Config, run: str) -> None:
    fabric_run.prepare(config, policy=kit.policy_ttl(run))
    path = config.model_dir / "definition" / "model.tmdl"
    path.write_text(direct_lake_only(path.read_text(encoding="utf-8")), encoding="utf-8")
    table = config.model_dir / "definition" / "tables" / f"{kit.MODEL_TABLE}.tmdl"
    if "mode: directLake" not in table.read_text(encoding="utf-8"):
        raise RuntimeError(f"{table.name} is not emitted as a Direct Lake partition")
    print(f"prepared the {run} run: codes {kit.PRODUCT_CODES[run]}")


def load_grants(config: Config, rows: list[dict[str, object]]) -> None:
    with fabric_run.sql(config) as conn:
        fabric_run._fill(conn.cursor(), "permissions", kit.GRANTS, _COLUMNS, grant_table_rows(rows))


def _resting(config: Config) -> list[dict[str, object]]:
    """Every persona's rows, the runner standing in for none: what the table holds between
    persona checks."""
    return kit.grant_rows(kit.swapped(None, config.upn, config.object_id))


def load(config: Config) -> None:
    """Bronze as in ``fabric_run``; then the shared grant table."""
    fabric_run.load(config)
    load_grants(config, _resting(config))
    print(f"{kit.GRANTS} loaded")


def _granted(session: fabric_run.Xmla) -> list[list[str]]:
    table = kit.MODEL_TABLE
    columns = ", ".join(
        f'"c{index}", {table}[{column}]' for index, column in enumerate(kit.MODEL_COLUMNS)
    )
    rows = session.run(f"EVALUATE SELECTCOLUMNS({table}, {columns})")
    return sorted(
        [str(row[f"[c{index}]"] or "").casefold() for index in range(len(kit.MODEL_COLUMNS))]
        for row in rows
    )


def _sync(config: Config, rows: list[dict[str, object]], tries: int = 12) -> None:
    """Refresh until the model holds exactly the warehouse rows (see ``fabric_run._sync``)."""
    want = kit.model_rows(rows)
    for attempt in range(tries):
        time.sleep(10)
        fabric_run.refresh(config)
        admin = fabric_run.Xmla(config, "-")
        try:
            if _granted(admin) == want:
                print(f"     in sync after {attempt + 1} refresh(es)")
                return
        finally:
            admin.close()
    raise RuntimeError("the model never caught up with the warehouse")


def _direct_lake(config: Config) -> list[str]:
    admin = fabric_run.Xmla(config, "-")
    try:
        partitions = admin.run(
            'EVALUATE SELECTCOLUMNS(INFO.PARTITIONS(), "TableID", [TableID], "Mode", [Mode])'
        )
        tables = admin.run('EVALUATE SELECTCOLUMNS(INFO.TABLES(), "ID", [ID], "Name", [Name])')
    finally:
        admin.close()
    return partition_problems(partitions, tables)


def personas(config: Config, run: str, only: str = "", oid: str = "real") -> int:
    """Compare each persona with the oracle in *run*'s model. Exit code 1 on any difference.

    *oid*: ``session`` stores the runner's rows under the lowercase UPN, which is what
    ``USEROBJECTID()`` returns in an XMLA ``Roles=`` session (``README.md``).
    """
    object_id = config.object_id if oid == "real" else config.upn.lower()
    rows = rls_hub.product_rows()
    report = []
    problems = _direct_lake(config)
    print(("FAIL" if problems else "PASS") + " every partition is Direct Lake")
    for line in problems:
        print("     ", line)
    report.append({"check": "direct-lake", "problems": problems})
    try:
        for persona in kit.PERSONAS:
            if only and persona.name != only:
                continue
            cast = kit.swapped(persona.name, config.upn, object_id)
            me = next(item for item in cast if item.name == persona.name)
            grants = kit.grant_rows(cast)
            load_grants(config, grants)
            _sync(config, grants)
            expected = kit.expected_for(me, rows, run, cast)
            if expected != kit.expected_for(persona, rows, run):
                raise RuntimeError(f"{persona.name}: the identity swap changed visibility")
            session = fabric_run.Xmla(config, rls_hub.ROLE)
            try:
                actual = {
                    table: sorted((row["[k]"] or "") for row in session.run(dax))
                    for table, dax in fabric_run._QUERIES.items()
                }
                own = _granted(session)
            finally:
                session.close()
            found = fabric_run.compare(
                {"tables": expected, "grants": {}}, {"tables": actual, "grants": {}}
            )
            want = kit.own_grants(me, run, cast)
            if own != want:
                found.append(f"GRANTS shown {own} want {want}")
            counts = {table: len(keys) for table, keys in actual.items()}
            status = "FAIL" if found else "PASS"
            print(f"{status} {persona.name:14} {counts}")
            for line in found:
                print("     ", line)
            report.append(
                {"persona": persona.name, "status": status, "counts": counts} | {"problems": found}
            )
    finally:
        load_grants(config, _resting(config))
    path = config.workdir / f"report-product-grants-{run}-{oid}.json"
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"report: {path}")
    failed = problems or any(item.get("status") == "FAIL" for item in report)
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("phase", choices=["prepare", "load", "build", "deploy", "personas"])
    parser.add_argument(
        "--run", choices=kit.RUNS, help="which product: needed by prepare and personas"
    )
    parser.add_argument("--persona", default="", help="run one persona only")
    parser.add_argument(
        "--object-id",
        choices=["real", "session"],
        default="real",
        dest="oid",
        help="which value the runner's rows carry (see personas())",
    )
    args = parser.parse_args(argv)
    if args.phase in ("prepare", "personas") and not args.run:
        parser.error(f"{args.phase} needs --run ({' or '.join(kit.RUNS)})")
    config = Config.from_env()
    if args.phase == "personas":
        return personas(config, args.run, args.persona, args.oid)
    if args.phase == "prepare":
        prepare(config, args.run)
        return 0
    {"load": load, "build": fabric_run.build, "deploy": fabric_run.deploy}[args.phase](config)
    return 0


if __name__ == "__main__":
    sys.exit(main())
