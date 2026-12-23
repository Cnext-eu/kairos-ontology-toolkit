# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""``rls-hub`` secured by a grant table (DD-265): policy, personas and expectations.

The same hub, tables and synthetic rows as :mod:`tests.rls_synthetic.rls_hub`, with another
policy for product ``sales``: one grant table, ``ClientGrants``. A grant names a country, a
city and a client type; a client is visible when any of the user's grants matches it on
all three, and invoices follow their client.

The policy is transcribed below by hand, on purpose: the oracle reads what was authored.
The rows are adversarial for this rule too: countries and cities that are blank, that
look like the wildcard and that differ only by case.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from tests.rls_synthetic import grant_oracle, oracle, rls_hub
from tests.rls_synthetic.grant_oracle import Dimension, GrantPolicy

PRODUCT = rls_hub.PRODUCT
ROLE = rls_hub.ROLE
GRANTS = "ClientGrants"
MODEL_TABLE = f"grant_{GRANTS}"
#: The grant table's columns in the warehouse; the model carries all but the grant id.
GRANT_COLUMNS = (
    "user_reference",
    "grant_id",
    "country_reference",
    "city_reference",
    "type_reference",
)
MODEL_COLUMNS = tuple(column for column in GRANT_COLUMNS if column != "grant_id")

POLICY_TTL = """@prefix sales: <https://example.test/ontology/sales#> .
@prefix kairos-ext: <https://kairos.cnext.eu/ext#> .

# DD-265. A user sees a client when ANY of the user's grants matches it on EVERY
# dimension: country, city and client type. Only "*" means any value. Invoices follow
# their client through the relationship; exchange rates carry no client data.

sales:SalesSecurity a kairos-ext:SecurityPolicy ;
    kairos-ext:securesProduct "sales" ;
    kairos-ext:rolePolicy "Reader" ;
    kairos-ext:identityExpression "upnOrObjectId" ;
    kairos-ext:grantTable sales:ClientGrants ;
    kairos-ext:securityPublicTable "fact_exchange_rate: published market rates, no client data" ;
    kairos-ext:failClosed true .

sales:ClientGrants a kairos-ext:GrantTable ;
    kairos-ext:grantSchema "permissions" ;
    kairos-ext:grantTableName "ClientGrants" ;
    kairos-ext:grantUserColumn "user_reference" ;
    kairos-ext:grantIdColumn "grant_id" ;
    kairos-ext:grantDimension
        [ kairos-ext:grantColumn "country_reference" ;
          kairos-ext:targetColumn "Client.country" ] ,
        [ kairos-ext:grantColumn "city_reference" ;
          kairos-ext:targetColumn "Client.city" ] ,
        [ kairos-ext:grantColumn "type_reference" ;
          kairos-ext:targetColumn "Client.client_type" ] .
"""

#: The same grant table filtering the country table too (#1197). A country has a code but
#: no city or client type, so those two dimensions are declared not applicable there: the
#: country table is filtered on the country alone, and a grant blank in the city or the
#: type still grants nothing. The client table is filtered as above, and is also reached
#: through its relationship to the country table.
PARTIAL_POLICY_TTL = POLICY_TTL.replace(
    """        [ kairos-ext:grantColumn "country_reference" ;
          kairos-ext:targetColumn "Client.country" ] ,
        [ kairos-ext:grantColumn "city_reference" ;
          kairos-ext:targetColumn "Client.city" ] ,
        [ kairos-ext:grantColumn "type_reference" ;
          kairos-ext:targetColumn "Client.client_type" ] .""",
    """        [ kairos-ext:grantColumn "country_reference" ;
          kairos-ext:grantTarget [ kairos-ext:targetColumn "Client.country" ] ,
                                 [ kairos-ext:targetColumn "Country.country_code" ] ] ,
        [ kairos-ext:grantColumn "city_reference" ;
          kairos-ext:targetColumn "Client.city" ;
          kairos-ext:grantNotApplicable "Country: a country has no city" ] ,
        [ kairos-ext:grantColumn "type_reference" ;
          kairos-ext:targetColumn "Client.client_type" ;
          kairos-ext:grantNotApplicable "Country: a country has no client type" ] .""",
)
assert PARTIAL_POLICY_TTL != POLICY_TTL

#: A list on the country alone, filtering clients (#1273). Exchange rates are not related
#: to clients and carry no country, so instead of a public table the list is declared not
#: applicable there: a user sees every rate when holding a usable country, none otherwise.
LIST_POLICY_TTL = POLICY_TTL.replace(
    '    kairos-ext:securityPublicTable "fact_exchange_rate: published market rates, no client data" ;\n',
    "",
).replace(
    """        [ kairos-ext:grantColumn "country_reference" ;
          kairos-ext:targetColumn "Client.country" ] ,
        [ kairos-ext:grantColumn "city_reference" ;
          kairos-ext:targetColumn "Client.city" ] ,
        [ kairos-ext:grantColumn "type_reference" ;
          kairos-ext:targetColumn "Client.client_type" ] .""",
    """        [ kairos-ext:grantColumn "country_reference" ;
          kairos-ext:targetColumn "Client.country" ;
          kairos-ext:grantNotApplicable "ExchangeRate: a rate has no country" ] .""",
)
assert "securityPublicTable" not in LIST_POLICY_TTL and "ExchangeRate:" in LIST_POLICY_TTL

LIST_POLICY = GrantPolicy(
    identity="upnOrObjectId",
    user_column="user_reference",
    dimensions=(Dimension("country_reference", ("country",)),),
)

#: The country table as the oracle reads it under the partial policy.
COUNTRY_POLICY = GrantPolicy(
    identity="upnOrObjectId",
    user_column="user_reference",
    dimensions=(
        Dimension("country_reference", ("country_code",)),
        Dimension("city_reference", ()),
        Dimension("type_reference", ()),
    ),
)
SKIPPED_ON_COUNTRY = ("city_reference", "type_reference")

GRANT_POLICY = GrantPolicy(
    identity="upnOrObjectId",
    user_column="user_reference",
    dimensions=(
        Dimension("country_reference", ("country",)),
        Dimension("city_reference", ("city",)),
        Dimension("type_reference", ("client_type",)),
    ),
)


@dataclass(frozen=True)
class Persona:
    name: str
    upn: str
    object_id: str
    #: One ``(country, city, client type)`` per grant; ``None`` is a null in the table.
    grants: tuple[tuple[str | None, str | None, str | None], ...] = ()
    stored_as: str = "objectId"

    @property
    def user(self) -> str:
        return self.upn if self.stored_as == "upn" else self.object_id


PERSONAS = (
    # The wildcard everywhere: every client, and the orphan invoices with them.
    Persona("global", "global@example.test", "oid-global", (("*", "*", "*"),)),
    Persona("nobody", "nobody@example.test", "oid-nobody"),
    # Two grants that fill the same columns: BE with Antwerp, NL with Rotterdam. Per
    # dimension this would also show BE with Rotterdam and NL with Antwerp.
    Persona(
        "two-lanes",
        "lanes@example.test",
        "oid-lanes",
        (("BE", "Antwerp", "*"), ("NL", "Rotterdam", "*")),
    ),
    # Two grants that leave different columns open: everything in DE, plus every
    # corporate client anywhere. Per dimension this would show everything.
    Persona(
        "de-or-corporate",
        "doc@example.test",
        "oid-doc",
        (("DE", "*", "*"), ("*", "*", "CORPORATE")),
    ),
    # One grant, two conditions: both must hold on the same client.
    Persona("be-sme", "bes@example.test", "oid-bes", (("BE", "*", "SME"),)),
    # A blank or null is not "any", and does not match a blank city or country either.
    Persona(
        "blank-grant",
        "blank@example.test",
        "oid-blank",
        (("BE", "", "*"), ("NL", None, "*"), ("", "*", "*"), ("DE", " ", "*")),
    ),
    Persona("by-upn", "upn@example.test", "oid-upn", (("FR", "*", "*"),), stored_as="upn"),
    # Text is compared as the engine compares it: "be" is "BE".
    Persona("lower-be", "lbe@example.test", "oid-lbe", (("be", "antwerp", "*"),)),
    Persona("unknown-keys", "unk@example.test", "oid-unk", (("XX", "Nowhere", "*"),)),
    # An open grant beside a narrow one: everything.
    Persona("open-and-narrow", "oan@example.test", "oid-oan", (("FR", "*", "*"), ("*", "*", "*"))),
)


def swapped(name: str | None, upn: str, object_id: str) -> tuple[Persona, ...]:
    """Every persona, the one called *name* carrying the runner's identity instead.

    The dev Fabric run has no test users: the person running it stands in for the
    persona under test, and every other persona keeps its synthetic identity.
    """
    return tuple(
        Persona(item.name, upn, object_id, item.grants, item.stored_as)
        if item.name == name
        else item
        for item in PERSONAS
    )


def make_hub(directory: Path, *, partial: bool = False, policy_ttl: str = "") -> Path:
    """A copy of ``rls-hub`` at *directory* whose ``sales`` policy is the grant policy,
    with *partial* the one that also filters the country table (#1197), or *policy_ttl*."""
    shutil.copytree(rls_hub.HUB, directory)
    policy = policy_ttl or (PARTIAL_POLICY_TTL if partial else POLICY_TTL)
    (directory / "model" / "security" / "sales.ttl").write_text(policy, encoding="utf-8")
    return directory


def grant_rows(personas=PERSONAS) -> list[dict[str, object]]:
    """The ``ClientGrants`` rows, as the dataplatform would load them."""
    rows: list[dict[str, object]] = []
    for persona in personas:
        for country, city, client_type in persona.grants:
            rows.append(
                {
                    "user_reference": persona.user,
                    "grant_id": len(rows) + 1,
                    "country_reference": country,
                    "city_reference": city,
                    "type_reference": client_type,
                }
            )
    return rows


def own_grants(persona: Persona, personas=PERSONAS) -> list[list[str]]:
    """The rows of the grant table *persona* sees in the model, case-folded and sorted."""
    mine = grant_oracle.own_grants(
        GRANT_POLICY, grant_rows(personas), persona.upn, persona.object_id
    )
    return sorted(
        [("" if row[column] is None else str(row[column])).casefold() for column in MODEL_COLUMNS]
        for row in mine
    )


def expected_for(
    persona: Persona,
    rows: dict[str, list[dict[str, str]]],
    personas=PERSONAS,
    *,
    partial: bool = False,
) -> dict[str, list[str]]:
    """Row keys per Gold table that *persona* sees; *partial* for ``PARTIAL_POLICY_TTL``."""
    grants = grant_rows(personas)
    own = dict(rows)
    own[rls_hub.DIM_CLIENT] = grant_oracle.visible(
        GRANT_POLICY, grants, rows[rls_hub.DIM_CLIENT], persona.upn, persona.object_id
    )
    if partial:
        policy, projected = grant_oracle.projected(COUNTRY_POLICY, grants, SKIPPED_ON_COUNTRY)
        own[rls_hub.DIM_COUNTRY] = grant_oracle.visible(
            policy, projected, rows[rls_hub.DIM_COUNTRY], persona.upn, persona.object_id
        )
    shown = oracle.propagate(own, rls_hub.RELATIONSHIPS, rows)
    return {
        table: sorted("|".join(row[c] for c in rls_hub.ROW_KEYS[table]) for row in shown[table])
        for table in sorted(shown)
    }
