# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""``rls-hub`` deployed twice over one grant table read per data product (DD-274, #1305).

Two runs of the same hub, each a semantic model of its own, read one warehouse table,
``permissions.ProductGrants``, whose rows name the data product they are for in
``data_product_code``. The ``sales`` run reads the codes ``sales`` and ``all-products``;
the ``finance`` run reads ``finance``. Every persona holds rows for both, so each run
proves that the other product's rows have no effect on its model.

The grant table is the multi-dimension one of ``grants_hub`` (country, city, client
type) plus the condition column. Pure: no workspace, no I/O. ``fabric/product_grants_run``
deploys it, and ``tests/test_rls_product_grants_kit.py`` checks these expectations against
the generated DAX before anyone spends a Fabric run on them.
"""

from __future__ import annotations

from dataclasses import dataclass

from tests.rls_synthetic import grant_oracle, grants_hub, oracle, rls_hub

GRANTS = "ProductGrants"
MODEL_TABLE = f"grant_{GRANTS}"
CONDITION_COLUMN = "data_product_code"
#: The values each run's policy reads. ``all-products`` is a code for rows written for
#: every product: the sales policy names it beside its own, the finance policy does not.
PRODUCT_CODES = {"sales": ("sales", "all-products"), "finance": ("finance",)}
RUNS = tuple(PRODUCT_CODES)

#: The warehouse table's columns; the model carries all but the grant id.
GRANT_COLUMNS = (
    "user_reference",
    "grant_id",
    CONDITION_COLUMN,
    "country_reference",
    "city_reference",
    "type_reference",
)
MODEL_COLUMNS = tuple(column for column in GRANT_COLUMNS if column != "grant_id")


def policy_ttl(run: str) -> str:
    """The ``grants_hub`` policy over ``ProductGrants``, reading *run*'s codes."""
    values = ", ".join(f'"{value}"' for value in PRODUCT_CODES[run])
    text = (
        grants_hub.POLICY_TTL.replace(
            "    kairos-ext:grantTable sales:ClientGrants ;",
            f"    kairos-ext:grantConditionValue {values} ;\n"
            f"    kairos-ext:grantTable sales:{GRANTS} ;",
        )
        .replace(
            "sales:ClientGrants a kairos-ext:GrantTable ;",
            f"sales:{GRANTS} a kairos-ext:GrantTable ;",
        )
        .replace(
            'kairos-ext:grantTableName "ClientGrants" ;', f'kairos-ext:grantTableName "{GRANTS}" ;'
        )
        .replace(
            '    kairos-ext:grantIdColumn "grant_id" ;',
            '    kairos-ext:grantIdColumn "grant_id" ;\n'
            f'    kairos-ext:grantConditionColumn "{CONDITION_COLUMN}" ;',
        )
    )
    if "ClientGrants" in text or text.count("grantCondition") != 2:
        raise AssertionError("grants_hub.POLICY_TTL changed; update policy_ttl()")
    return text


@dataclass(frozen=True)
class Persona:
    name: str
    upn: str
    object_id: str
    #: ``(data product code, country, city, client type)`` per row; ``None`` is a null.
    grants: tuple[tuple[str | None, str | None, str | None, str | None], ...] = ()


PERSONAS = (
    # A different scope in each product: BE in sales, NL in finance.
    Persona(
        "both-products",
        "both@example.test",
        "oid-both",
        (("sales", "BE", "*", "*"), ("finance", "NL", "*", "*")),
    ),
    # Open on everything, in finance only: nothing in sales.
    Persona("finance-only", "fin@example.test", "oid-fin", (("finance", "*", "*", "*"),)),
    Persona("sales-only", "sal@example.test", "oid-sal", (("sales", "DE", "*", "*"),)),
    # A row written for every product: read by sales, which names the code, not by finance.
    Persona("shared-code", "shr@example.test", "oid-shr", (("all-products", "FR", "*", "*"),)),
    # The code is compared ignoring case, like every grant value.
    Persona(
        "code-case",
        "case@example.test",
        "oid-case",
        (("SALES", "BE", "Antwerp", "*"), ("Finance", "DE", "*", "*")),
    ),
    # Open grants whose code is blank, null, padded or another product's: nothing anywhere.
    Persona(
        "bad-code",
        "bad@example.test",
        "oid-bad",
        (
            ("", "*", "*", "*"),
            (None, "*", "*", "*"),
            (" sales", "*", "*", "*"),
            (" finance", "*", "*", "*"),
            ("sales-360", "*", "*", "*"),
        ),
    ),
    Persona("nobody", "nobody@example.test", "oid-nobody"),
)


def swapped(name: str | None, upn: str, object_id: str) -> tuple[Persona, ...]:
    """Every persona, the one called *name* carrying the runner's identity instead."""
    return tuple(
        Persona(item.name, upn, object_id, item.grants) if item.name == name else item
        for item in PERSONAS
    )


def grant_rows(personas=PERSONAS) -> list[dict[str, object]]:
    """The ``ProductGrants`` rows of every product, as the access application writes them."""
    rows: list[dict[str, object]] = []
    for persona in personas:
        for code, country, city, client_type in persona.grants:
            rows.append(
                {
                    "user_reference": persona.object_id,
                    "grant_id": len(rows) + 1,
                    CONDITION_COLUMN: code,
                    "country_reference": country,
                    "city_reference": city,
                    "type_reference": client_type,
                }
            )
    return rows


def for_run(rows: list[dict[str, object]], run: str) -> list[dict[str, object]]:
    """The rows *run*'s model reads: the code equals one of its values, ignoring case."""
    accepted = {value.casefold() for value in PRODUCT_CODES[run]}
    return [
        row
        for row in rows
        if isinstance(row[CONDITION_COLUMN], str) and row[CONDITION_COLUMN].casefold() in accepted
    ]


def expected_for(
    persona: Persona, rows: dict[str, list[dict[str, str]]], run: str, personas=PERSONAS
) -> dict[str, list[str]]:
    """Row keys per Gold table that *persona* sees in *run*'s model.

    The oracle never sees the condition: it is given only the rows written for the run.
    """
    grants = for_run(grant_rows(personas), run)
    own = dict(rows)
    own[rls_hub.DIM_CLIENT] = grant_oracle.visible(
        grants_hub.GRANT_POLICY, grants, rows[rls_hub.DIM_CLIENT], persona.upn, persona.object_id
    )
    shown = oracle.propagate(own, rls_hub.RELATIONSHIPS, rows)
    return {
        table: sorted("|".join(row[c] for c in rls_hub.ROW_KEYS[table]) for row in shown[table])
        for table in sorted(shown)
    }


def model_rows(rows: list[dict[str, object]]) -> list[list[str]]:
    """Grant rows as the model returns them: its columns, blanks as ``""``, case-folded."""
    return sorted(
        [("" if row[column] is None else str(row[column])).casefold() for column in MODEL_COLUMNS]
        for row in rows
    )


def own_grants(persona: Persona, run: str, personas=PERSONAS) -> list[list[str]]:
    """The rows of the hidden grant table *persona* reads directly in *run*'s model, as a
    user with Build permission could: their own, and only those for this product."""
    mine = grant_oracle.own_grants(
        grants_hub.GRANT_POLICY, for_run(grant_rows(personas), run), persona.upn, persona.object_id
    )
    return model_rows(mine)
