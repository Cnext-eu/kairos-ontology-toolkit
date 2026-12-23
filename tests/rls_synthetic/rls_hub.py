# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""The ``tests/scenarios/rls-hub`` product as the oracle sees it, its seeds and expectations.

The policy below is transcribed from ``model/security/sales.ttl`` by hand,
on purpose: the oracle reads what was *authored*, never what the renderer made of it.

- :func:`product_rows` gives every Gold table's synthetic rows, keyed by business key.
- :func:`expected` gives what each persona must see in every table.
- :func:`write_seeds` writes the source and grant rows as CSV, for the dev Fabric
  run to load; CI does not use it.

Regenerate the committed expectations after a deliberate change::

    uv run python -m tests.rls_synthetic.rls_hub --expected
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

from tests.rls_synthetic import generate, oracle

HUB = Path(__file__).parents[1] / "scenarios" / "rls-hub"
EXPECTED_DIR = Path(__file__).parent / "expected"
PRODUCT = "sales"
ROLE = "Reader"

DIM_COUNTRY = "dim_country"
DIM_CLIENT = "dim_client"
FACT_INVOICE = "fact_invoice"
FACT_RATE = "fact_exchange_rate"

#: Grant table (a list) -> its column.
GRANT_KEYS = {
    "CountryPermissions": "country_reference",
    "CityPermissions": "city_reference",
}

POLICY_TARGETS = (
    oracle.GrantList(
        "CountryPermissions",
        "user_reference",
        "country_reference",
        (oracle.Target(DIM_COUNTRY, ("country_code",)),),
    ),
    oracle.GrantList(
        "CityPermissions",
        "user_reference",
        "city_reference",
        (
            oracle.Target(
                DIM_CLIENT,
                ("client_id",),
                oracle.Lookup(DIM_CLIENT, "city", "client_id", "client_type", ("CORPORATE", "SME")),
            ),
        ),
    ),
)

#: The hidden copy the city list looks its clients up in.
LOOKUP_COPY = f"security_lookup_{DIM_CLIENT}"

#: The relationships the oracle assumes; ``test_gold_security_rls_hub`` checks the emitted
#: model. CountryPermissions reaches invoices only along the snowflake
#: dim_country -> dim_client -> fact_invoice.
RELATIONSHIPS = (
    oracle.Relationship(DIM_CLIENT, "country", DIM_COUNTRY, "country_code"),
    oracle.Relationship(FACT_INVOICE, "client_id", DIM_CLIENT, "client_id"),
)

#: The column (or columns) each table's rows are identified by in the expectations.
ROW_KEYS = {
    DIM_COUNTRY: ("country_code",),
    DIM_CLIENT: ("client_id",),
    FACT_INVOICE: ("invoice_id",),
    FACT_RATE: ("currency_code", "rate_date"),
}


def product_rows(seed: int = 1178) -> dict[str, list[dict[str, str]]]:
    clients = generate.clients(seed=seed)
    return {
        DIM_COUNTRY: generate.countries(),
        DIM_CLIENT: clients,
        FACT_INVOICE: generate.invoices(clients, seed=seed),
        FACT_RATE: generate.exchange_rates(),
    }


def policy(rows: dict[str, list[dict[str, str]]]) -> oracle.Policy:
    return oracle.Policy(
        identity="upnOrObjectId",
        lists=POLICY_TARGETS,
        lookup_rows={DIM_CLIENT: rows[DIM_CLIENT]},
    )


def _row_key(table: str, row: dict[str, str]) -> str:
    return "|".join(row[column] for column in ROW_KEYS[table])


def expected_for(
    persona: generate.Persona,
    rows: dict[str, list[dict[str, str]]],
    grants: dict[str, list[tuple[str, str]]],
) -> dict[str, object]:
    """What *persona* sees: row keys per Gold table, and its own grant rows."""
    shown = oracle.visible_product(
        policy(rows), rows, RELATIONSHIPS, grants, persona.upn, persona.object_id
    )
    identities = {persona.upn.casefold(), persona.object_id.casefold()}
    return {
        "persona": persona.name,
        "upn": persona.upn,
        "object_id": persona.object_id,
        "tables": {
            table: sorted(_row_key(table, row) for row in shown[table]) for table in sorted(shown)
        },
        "grants": {
            f"grant_{name}": sorted(
                [user, key] for user, key in grants.get(name, []) if user.casefold() in identities
            )
            for name in sorted(GRANT_KEYS)
        },
    }


def expected_lookup(
    persona: generate.Persona,
    rows: dict[str, list[dict[str, str]]],
    grants: dict[str, list[tuple[str, str]]],
) -> list[str]:
    """The client ids *persona* sees in :data:`LOOKUP_COPY` when querying it directly:
    those the city lookup reads for them, none for the wildcard (#1200)."""
    identities = {persona.upn.casefold(), persona.object_id.casefold()}
    cities = {
        value.casefold()
        for user, value in grants.get("CityPermissions", [])
        if user.casefold() in identities and value.strip()
    }
    return sorted(
        row["client_id"]
        for row in rows[DIM_CLIENT]
        if row["city"].casefold() in cities and row["client_type"] in ("CORPORATE", "SME")
    )


def expected(seed: int = 1178) -> dict[str, dict[str, object]]:
    """``{persona name: expectation}`` for every persona in :data:`generate.PERSONAS`."""
    rows = product_rows(seed)
    grants = generate.grant_rows()
    return {persona.name: expected_for(persona, rows, grants) for persona in generate.PERSONAS}


def render_expected(expectation: dict[str, object]) -> str:
    return json.dumps(expectation, indent=2, sort_keys=True) + "\n"


def write_expected(directory: Path = EXPECTED_DIR) -> list[Path]:
    directory.mkdir(parents=True, exist_ok=True)
    written = []
    for name, expectation in expected().items():
        path = directory / f"{name}.json"
        path.write_bytes(render_expected(expectation).encode("utf-8"))
        written.append(path)
    return written


def _write_csv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


def write_seeds(out_dir: Path, seed: int = 1178) -> list[Path]:
    """Write ``erp/<table>.csv`` and ``permissions/<grant table>.csv`` under *out_dir*.

    Column names match the hub's source vocabulary and grant tables, so the dev
    dataplatform can load them as they are.
    """
    rows = product_rows(seed)
    clients = [
        {**row, "client_name": f"Synthetic client {row['client_id']}"} for row in rows[DIM_CLIENT]
    ]
    files = {
        "erp/countries.csv": (["country_code", "country_name"], rows[DIM_COUNTRY]),
        "erp/clients.csv": (
            ["client_id", "client_name", "country", "city", "client_type"],
            clients,
        ),
        "erp/invoices.csv": (
            ["invoice_id", "client_id", "amount", "invoice_date"],
            rows[FACT_INVOICE],
        ),
        "erp/exchange_rates.csv": (["currency_code", "rate_date", "rate"], rows[FACT_RATE]),
    }
    written = []
    for relative, (header, table_rows) in files.items():
        path = out_dir / relative
        _write_csv(path, header, [[row[column] for column in header] for row in table_rows])
        written.append(path)
    for name, key in GRANT_KEYS.items():
        path = out_dir / "permissions" / f"{name}.csv"
        grants = generate.grant_rows().get(name, [])
        _write_csv(path, ["user_reference", key], [list(item) for item in grants])
        written.append(path)
    return written


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--expected", action="store_true", help="rewrite expected/*.json")
    parser.add_argument("--seeds", type=Path, help="write the CSV seeds into this directory")
    args = parser.parse_args(argv)
    if not args.expected and args.seeds is None:
        parser.error("give --expected, --seeds DIR, or both")
    if args.expected:
        for path in write_expected():
            print(path)
    if args.seeds is not None:
        for path in write_seeds(args.seeds):
            print(path)


if __name__ == "__main__":
    main()
