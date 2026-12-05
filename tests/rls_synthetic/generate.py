# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Seeded synthetic rows for the acme ``dim_client`` table and its entitlement tables.

Anonymised and deterministic. Adversarial on purpose: a key that looks like the
wildcard, an empty key, keys that differ only by case (the engine compares strings
case-insensitively), grants for keys no row carries, and a user known by UPN in one
table and by object ID in another.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

COUNTRIES = ("BE", "NL", "DE", "FR", "be", "*", "")
CITIES = ("Antwerp", "Ghent", "Rotterdam", "Hamburg", "Lille", "ANTWERP", "")
CLIENT_TYPES = ("CORPORATE", "SME", "INDIVIDUAL")


@dataclass(frozen=True)
class Persona:
    name: str
    upn: str
    object_id: str
    #: entitlement table name -> keys granted to this persona (under the identity below)
    grants: dict[str, tuple[str, ...]] = field(default_factory=dict)
    #: Which identity the entitlement rows carry for this persona: "upn" or "objectId".
    stored_as: str = "objectId"


def clients(seed: int = 1178, count: int = 60) -> list[dict[str, str]]:
    rng = random.Random(seed)
    rows = []
    for index in range(count):
        rows.append(
            {
                "client_id": f"C{index:03d}",
                "country": rng.choice(COUNTRIES),
                "city": rng.choice(CITIES),
                "client_type": rng.choice(CLIENT_TYPES),
            }
        )
    # A client id that collides with a city grant once case is ignored.
    rows.append({"client_id": "Antwerp", "country": "NL", "city": "Ghent", "client_type": "SME"})
    return rows


PERSONAS = (
    Persona(
        "global",
        "global@example.test",
        "oid-global",
        {"CountryPermissions": ("*",), "CityPermissions": ("*",)},
    ),
    Persona("nobody", "nobody@example.test", "oid-nobody", {}),
    Persona("country-only", "country@example.test", "oid-country", {"CountryPermissions": ("BE",)}),
    Persona(
        "be-antwerp",
        "bea@example.test",
        "oid-bea",
        {"CountryPermissions": ("BE", "NL"), "CityPermissions": ("Antwerp",)},
    ),
    Persona(
        "wildcard-country",
        "wc@example.test",
        "oid-wc",
        {"CountryPermissions": ("*",), "CityPermissions": ("Rotterdam", "Hamburg")},
    ),
    Persona(
        "by-upn",
        "upn@example.test",
        "oid-upn",
        {"CountryPermissions": ("DE",), "CityPermissions": ("*",)},
        stored_as="upn",
    ),
    Persona(
        "unknown-keys",
        "unk@example.test",
        "oid-unk",
        {"CountryPermissions": ("XX",), "CityPermissions": ("Nowhere",)},
    ),
    Persona(
        "empty-key",
        "empty@example.test",
        "oid-empty",
        {"CountryPermissions": ("",), "CityPermissions": ("*",)},
    ),
)


def entitlement_rows(personas=PERSONAS) -> dict[str, list[tuple[str, str]]]:
    """``{entitlement table: [(user_reference, key)]}`` as the dataplatform would load it."""
    tables: dict[str, list[tuple[str, str]]] = {}
    for persona in personas:
        user = persona.upn if persona.stored_as == "upn" else persona.object_id
        for table, keys in persona.grants.items():
            tables.setdefault(table, []).extend((user, key) for key in keys)
    return tables
