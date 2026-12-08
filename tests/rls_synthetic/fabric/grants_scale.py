# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Measure the grant filter on a large model, on a dev Fabric workspace (DD-265).

Not collected by pytest and not run in CI. It runs on top of a ``grants_run`` deployment
(same environment variables, work folder and model): ``grants_run`` proves the filter
shows the right rows, this measures what it costs when the target table is large and a
user holds many grants. Phases::

    python -m tests.rls_synthetic.fabric.grants_scale scale     # grow the warehouse
    python -m tests.rls_synthetic.fabric.grants_run   build     # Silver and Gold at size
    python -m tests.rls_synthetic.fabric.grants_run   deploy    # refresh the model
    python -m tests.rls_synthetic.fabric.grants_scale measure   # the timings

``scale`` generates clients and invoices in the warehouse itself. ``measure`` gives the
runner 1, 4, 40 and 300 grants in turn and times, in a fresh session each time, the first
query (when the engine evaluates the row filter) and the queries after it. It also checks
the number of visible clients against the number the grants should give.

``grants_run load``, ``build`` and ``deploy`` restore the persona data afterwards.
"""

from __future__ import annotations

import argparse
import json
import sys
import time

from tests.rls_synthetic import grants_hub
from tests.rls_synthetic.fabric import fabric_run, grants_run
from tests.rls_synthetic.fabric.fabric_run import Config

CLIENTS = 2_000_000
INVOICES_PER_CLIENT = 2
COUNTRIES = 70
CITIES = 60
GRANT_COUNTS = (1, 4, 40, 300)
BACKGROUND_USERS = 300
BACKGROUND_GRANTS = 7_000
#: Clients ``S<i>`` get country ``K<i mod 70>`` and city ``T<i mod 60>``; a pair exists
#: only when the two agree modulo 10, and then repeats every 420 clients.
_PERIOD = 420

TABLE = grants_hub.MODEL_TABLE
QUERIES = {
    "clients": 'EVALUATE ROW("n", COUNTROWS(dim_client))',
    "invoices": 'EVALUATE ROW("n", COUNTROWS(fact_invoice))',
    "page": (
        "EVALUATE SUMMARIZECOLUMNS(dim_client[client_type], "
        '"clients", COUNTROWS(dim_client), "invoices", COUNTROWS(fact_invoice))'
    ),
}


# --- pure parts (unit-tested) ---------------------------------------------------------


def pairs(count: int) -> list[tuple[int, int]]:
    """The first *count* (country, city) pairs that some client has."""
    found = [
        (country, (country + 10 * step) % CITIES)
        for step in range(CITIES // 10)
        for country in range(COUNTRIES)
    ]
    if count > len(found):
        raise ValueError(f"only {len(found)} country and city pairs exist")
    return found[:count]


def scale_grants(user: str, count: int) -> list[dict[str, object]]:
    """*count* grants for *user*, one per (country, city) pair, plus the grants of many
    other users, so the grant table has the size of a real one."""
    rows: list[dict[str, object]] = []

    def add(who: str, country: str, city: str, client_type: str) -> None:
        rows.append(
            {
                "user_reference": who,
                "grant_id": len(rows) + 1,
                "country_reference": country,
                "city_reference": city,
                "type_reference": client_type,
            }
        )

    for country, city in pairs(count):
        add(user, f"K{country}", f"T{city}", "*")
    for index in range(BACKGROUND_GRANTS):
        who = f"oid-scale-{index % BACKGROUND_USERS:03d}"
        country = f"K{(index * 7) % COUNTRIES}"
        if index % 3 == 0:
            add(who, country, "*", "*")
        elif index % 3 == 1:
            add(who, country, "*", "CORPORATE")
        else:
            add(who, country, f"T{(index * 11) % CITIES}", "*")
    return rows


def expected_clients(count: int, clients: int = CLIENTS) -> int:
    """How many scale clients *count* grants show: those whose index matches a granted
    (country, city) pair. The pairs are distinct, so no client is counted twice."""
    total = 0
    for country, city in pairs(count):
        residue = next(
            index
            for index in range(_PERIOD)
            if index % COUNTRIES == country and index % CITIES == city
        )
        total += len(range(residue, clients, _PERIOD))
    return total


# --- phases ---------------------------------------------------------------------------

_DIGITS = " UNION ALL ".join(f"SELECT {digit} AS v" for digit in range(10))
_NUMBERS = (
    f"WITH d AS ({_DIGITS}), n AS ("
    "SELECT a.v + 10 * b.v + 100 * c.v + 1000 * e.v + 10000 * f.v + 100000 * g.v "
    "+ 1000000 * h.v AS i "
    "FROM d a CROSS JOIN d b CROSS JOIN d c CROSS JOIN d e CROSS JOIN d f "
    "CROSS JOIN d g CROSS JOIN d h) "
)


def scale(config: Config) -> None:
    """Add the scale rows to the bronze tables, generated in the warehouse."""
    invoices = CLIENTS * INVOICES_PER_CLIENT
    with fabric_run.sql(config) as conn:
        cur = conn.cursor()
        cur.execute("DELETE FROM [erp].[invoices] WHERE invoice_id LIKE 'SI%'")
        cur.execute("DELETE FROM [erp].[clients] WHERE client_id LIKE 'S[0-9]%'")
        cur.execute("DELETE FROM [erp].[countries] WHERE country_code LIKE 'K[0-9]%'")
        cur.execute(
            _NUMBERS + "INSERT INTO [erp].[countries] (country_code, country_name) "
            "SELECT CONCAT('K', i), CONCAT('Scale country ', i) FROM n "
            f"WHERE i < {COUNTRIES}"
        )
        cur.execute(
            _NUMBERS
            + "INSERT INTO [erp].[clients] (client_id, client_name, country, city, client_type) "
            "SELECT CONCAT('S', i), CONCAT('Scale client ', i), "
            f"CONCAT('K', i % {COUNTRIES}), CONCAT('T', i % {CITIES}), "
            "CASE i % 3 WHEN 0 THEN 'CORPORATE' WHEN 1 THEN 'SME' ELSE 'INDIVIDUAL' END "
            f"FROM n WHERE i < {CLIENTS}"
        )
        cur.execute(
            _NUMBERS + "INSERT INTO [erp].[invoices] (invoice_id, client_id, amount, invoice_date) "
            f"SELECT CONCAT('SI', i), CONCAT('S', i / {INVOICES_PER_CLIENT}), "
            "CAST(100 + i % 900 AS decimal(18,2)), "
            "DATEADD(day, i % 365, CAST('2026-01-01' AS date)) "
            f"FROM n WHERE i < {invoices}"
        )
        cur.execute("SELECT COUNT_BIG(*) FROM [erp].[clients]")
        clients = cur.fetchone()[0]
        cur.execute("SELECT COUNT_BIG(*) FROM [erp].[invoices]")
        print(f"bronze now holds {clients:,} clients and {cur.fetchone()[0]:,} invoices")


def _timed(session: fabric_run.Xmla, dax: str) -> tuple[float, list[dict]]:
    started = time.monotonic()
    rows = session.run(dax)
    return time.monotonic() - started, rows


def _sync(config: Config, user: str, total: int, mine: int, tries: int = 12) -> None:
    """Refresh until the model holds the grant rows just loaded."""
    dax = (
        f'EVALUATE ROW("n", COUNTROWS({TABLE}), "mine", '
        f'CALCULATE(COUNTROWS({TABLE}), {TABLE}[user_reference] = "{user}"))'
    )
    for attempt in range(tries):
        time.sleep(10)
        fabric_run.refresh(config)
        admin = fabric_run.Xmla(config, "-")
        try:
            (row,) = admin.run(dax)
        finally:
            admin.close()
        if int(row["[n]"] or 0) == total and int(row["[mine]"] or 0) == mine:
            print(f"     in sync after {attempt + 1} refresh(es)")
            return
    raise RuntimeError("the model never caught up with the warehouse")


def _session_times(config: Config, role: str) -> dict[str, float]:
    """Each query once in a fresh session, in order, then the page again three times."""
    session = fabric_run.Xmla(config, role)
    try:
        times: dict[str, float] = {}
        seen: dict[str, list[dict]] = {}
        for name, dax in QUERIES.items():
            times[name], seen[name] = _timed(session, dax)
        times["page_again"] = min(_timed(session, QUERIES["page"])[0] for _ in range(3))
        times["visible_clients"] = float(seen["clients"][0]["[n]"] or 0)
        return times
    finally:
        session.close()


def measure(config: Config) -> int:
    """Time the filter for a user with 1, 4, 40 and 300 grants; compare with no role."""
    user = config.upn.lower()  # what USEROBJECTID() returns in an XMLA Roles= session
    results = []
    wrong = 0
    try:
        for count in GRANT_COUNTS:
            rows = scale_grants(user, count)
            grants_run.load_grants(config, rows)
            _sync(config, user, len(rows), count)
            baseline = _session_times(config, "-")  # also loads the columns into memory
            baseline = _session_times(config, "-")
            role = _session_times(config, grants_hub.ROLE)
            want = expected_clients(count)
            right = int(role["visible_clients"]) == want
            wrong += not right
            results.append(
                {"grants": count, "expected_clients": want, "correct": right}
                | {"role": role, "no_role": baseline}
            )
            print(
                f"{count:>4} grants: clients {int(role['visible_clients']):>9,} "
                f"(expected {want:,}, {'ok' if right else 'WRONG'}) | "
                f"first query {role['clients']:6.2f}s | invoices {role['invoices']:6.2f}s | "
                f"page {role['page']:6.2f}s | page again {role['page_again']:6.2f}s | "
                f"no role: first {baseline['clients']:.2f}s, page {baseline['page']:.2f}s"
            )
    finally:
        grants_run.load_grants(
            config, grants_hub.grant_rows(grants_hub.swapped(None, config.upn, config.object_id))
        )
    path = config.workdir / "measure-grants.json"
    path.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"report: {path}")
    return 1 if wrong else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("phase", choices=["scale", "measure"])
    args = parser.parse_args(argv)
    config = Config.from_env()
    if args.phase == "measure":
        return measure(config)
    scale(config)
    return 0


if __name__ == "__main__":
    sys.exit(main())
