# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Run ``rls-hub`` secured by a grant table on a dev Fabric workspace (DD-265).

Not collected by pytest and not run in CI. Same setup, environment variables and
workspace as ``fabric_run`` (see ``README.md``); give it a workdir of its own
(``RLS_E2E_WORKDIR``) and a model name of its own (``RLS_E2E_MODEL_NAME``), because it
deploys the same hub under another policy. Phases, in order::

    python -m tests.rls_synthetic.fabric.grants_run prepare    # hub copy, emit, dbt config
    python -m tests.rls_synthetic.fabric.grants_run load       # bronze + the grant table
    python -m tests.rls_synthetic.fabric.grants_run build      # dbt build (Silver, Gold)
    python -m tests.rls_synthetic.fabric.grants_run deploy     # semantic model + refresh
    python -m tests.rls_synthetic.fabric.grants_run personas   # the comparison

As in ``fabric_run`` there are no test users: the persona under test gets the runner's
identity in the grant table, and the model is queried over XMLA in the ``Reader`` role.
What each persona sees is compared with ``tests/rls_synthetic/grants_hub.expected_for``.
"""

from __future__ import annotations

import argparse
import json
import sys
import time

from tests.rls_synthetic import grants_hub, rls_hub
from tests.rls_synthetic.fabric import fabric_run
from tests.rls_synthetic.fabric.fabric_run import Config

_GRANT_COLUMNS = [
    ("user_reference", "varchar(200)"),
    ("grant_id", "int"),
    ("country_reference", "varchar(10)"),
    ("city_reference", "varchar(100)"),
    ("type_reference", "varchar(20)"),
]


# --- pure parts (unit-tested) ---------------------------------------------------------


def grant_table_rows(rows: list[dict[str, object]]) -> list[list[object]]:
    """Grant rows in the column order of the warehouse table."""
    return [[row[column] for column, _kind in _GRANT_COLUMNS] for row in rows]


def model_rows(rows: list[dict[str, object]]) -> list[list[str]]:
    """Grant rows as the model returns them: its columns, blanks as ``""``, case-folded."""
    return sorted(
        [
            ("" if row[column] is None else str(row[column])).casefold()
            for column in grants_hub.MODEL_COLUMNS
        ]
        for row in rows
    )


# --- phases ---------------------------------------------------------------------------


def prepare(config: Config, partial: bool = False) -> None:
    policy = grants_hub.PARTIAL_POLICY_TTL if partial else grants_hub.POLICY_TTL
    fabric_run.prepare(config, policy=policy)


def load_grants(config: Config, rows: list[dict[str, object]]) -> None:
    with fabric_run.sql(config) as conn:
        fabric_run._fill(
            conn.cursor(), "permissions", grants_hub.GRANTS, _GRANT_COLUMNS, grant_table_rows(rows)
        )


def load(config: Config) -> None:
    """Bronze as in ``fabric_run``; then the grant table."""
    fabric_run.load(config)
    load_grants(
        config, grants_hub.grant_rows(grants_hub.swapped(None, config.upn, config.object_id))
    )
    print("grant table loaded")


def _granted(session: fabric_run.Xmla) -> list[list[str]]:
    table = grants_hub.MODEL_TABLE
    columns = ", ".join(
        f'"c{index}", {table}[{column}]' for index, column in enumerate(grants_hub.MODEL_COLUMNS)
    )
    rows = session.run(f"EVALUATE SELECTCOLUMNS({table}, {columns})")
    return sorted(
        [str(row[f"[c{index}]"] or "").casefold() for index in range(len(grants_hub.MODEL_COLUMNS))]
        for row in rows
    )


def _sync(config: Config, rows: list[dict[str, object]], tries: int = 12) -> None:
    """Refresh until the model holds exactly the warehouse rows (see ``fabric_run._sync``)."""
    want = model_rows(rows)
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


def personas(config: Config, only: str = "", oid: str = "real", partial: bool = False) -> int:
    """Compare each persona with what the oracle expects. Exit code 1 on any difference.

    *oid*: ``real`` or ``session``, as in ``fabric_run.personas``. ``session`` stores
    object-ID grants under the lowercase UPN, which is what ``USEROBJECTID()`` returns in
    an XMLA ``Roles=`` session. *partial*: the deployment was prepared with
    ``--partial`` (#1197), so the country table is filtered too.
    """
    object_id = config.object_id if oid == "real" else config.upn.lower()
    rows = rls_hub.product_rows()
    report = []
    try:
        for persona in grants_hub.PERSONAS:
            if only and persona.name != only:
                continue
            cast = grants_hub.swapped(persona.name, config.upn, object_id)
            me = next(item for item in cast if item.name == persona.name)
            grants = grants_hub.grant_rows(cast)
            load_grants(config, grants)
            _sync(config, grants)
            expected_tables = grants_hub.expected_for(me, rows, cast, partial=partial)
            if expected_tables != grants_hub.expected_for(persona, rows, partial=partial):
                raise RuntimeError(f"{persona.name}: the identity swap changed visibility")
            session = fabric_run.Xmla(config, grants_hub.ROLE)
            try:
                actual_tables = {
                    table: sorted((row["[k]"] or "") for row in session.run(dax))
                    for table, dax in fabric_run._QUERIES.items()
                }
                own = _granted(session)
            finally:
                session.close()
            problems = fabric_run.compare(
                {"tables": expected_tables, "grants": {}},
                {"tables": actual_tables, "grants": {}},
            )
            want = grants_hub.own_grants(me, cast)
            if own != want:
                problems.append(f"GRANTS shown {own} want {want}")
            counts = {table: len(keys) for table, keys in actual_tables.items()}
            status = "FAIL" if problems else "PASS"
            print(f"{status} {persona.name:18} {counts}")
            for line in problems:
                print("     ", line)
            report.append(
                {"persona": persona.name, "status": status, "counts": counts}
                | {"problems": problems}
            )
    finally:
        load_grants(
            config, grants_hub.grant_rows(grants_hub.swapped(None, config.upn, config.object_id))
        )
    path = config.workdir / f"report-grants-{oid}{'-partial' if partial else ''}.json"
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
    parser.add_argument(
        "--partial",
        action="store_true",
        help="prepare / compare the policy that also filters the country table (#1197)",
    )
    args = parser.parse_args(argv)
    config = Config.from_env()
    if args.phase == "personas":
        return personas(config, args.persona, args.oid, args.partial)
    if args.phase == "prepare":
        prepare(config, args.partial)
        return 0
    {
        "load": load,
        "build": fabric_run.build,
        "deploy": fabric_run.deploy,
    }[args.phase](config)
    return 0


if __name__ == "__main__":
    sys.exit(main())
