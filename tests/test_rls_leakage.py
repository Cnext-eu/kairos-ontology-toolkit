# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""DD-263 leak tests: the generated row filters show each persona exactly what the policy grants.

Two independent paths over the same synthetic rows (see ``tests/rls_synthetic``): the
oracle reads the authored policy, the interpreter reads the emitted ``roles/security.tmdl``.
Every persona, every policy shape and every identity expression must agree both ways:
nothing the oracle hides is shown (no leak), nothing it shows is hidden (no over-blocking).
"""

from __future__ import annotations

import random
from pathlib import Path

import pytest

from tests.rls_synthetic import dax_eval, generate, oracle
from tests.test_gold_projector import _generate, _gold_text, _write_gold
from tests.test_gold_security_dynamic import _POLICY, _ROLES

_TABLE = "dim_client"


def _entitlement_ttl(name: str, key: str, target: str) -> str:
    return f"""
acme:{name} a kairos-ext:EntitlementTable ;
    kairos-ext:entitlementSchema "permissions" ;
    kairos-ext:entitlementTableName "{name}" ;
    kairos-ext:entitlementUserColumn "user_reference" ;
    kairos-ext:entitlementKeyColumn "{key}" ;
    kairos-ext:entitlementTarget [ {target} ] .
"""


_LOOKUP_TTL = (
    'kairos-ext:targetColumn "Client.client_id" ; kairos-ext:lookupTable "Client" ; '
    'kairos-ext:lookupKeyColumn "city" ; kairos-ext:lookupReturnColumn "client_id" ; '
    'kairos-ext:lookupConditionColumn "client_type" ; '
    'kairos-ext:lookupConditionValue "CORPORATE", "SME"'
)

#: name -> (TTL target of CountryPermissions, TTL target of CityPermissions, oracle targets)
_SHAPES = {
    "and-direct": (
        'kairos-ext:targetColumn "Client.country"',
        'kairos-ext:targetColumn "Client.city"',
        (
            oracle.Target(_TABLE, ("country",)),
            oracle.Target(_TABLE, ("city",)),
        ),
    ),
    "or-columns-and-lookup": (
        'kairos-ext:targetColumn "Client.country", "Client.city"',
        _LOOKUP_TTL,
        (
            oracle.Target(_TABLE, ("country", "city")),
            oracle.Target(
                _TABLE,
                ("client_id",),
                oracle.Lookup(_TABLE, "city", "client_id", "client_type", ("CORPORATE", "SME")),
            ),
        ),
    ),
}


def _emit(tmp_path: Path, shape: str, identity: str) -> str:
    country, city, _ = _SHAPES[shape]
    policy = (
        f"""acme:ClientSecurity a kairos-ext:SecurityPolicy ;
    kairos-ext:rolePolicy "ClientReader" ;
    kairos-ext:identityExpression "{identity}" ;
    kairos-ext:entitlementTable acme:CountryPermissions , acme:CityPermissions ;
    kairos-ext:positiveSecurityTest "authorized-client-reader" ;
    kairos-ext:negativeSecurityTest "unauthorized-client-reader" ;
    kairos-ext:securityTestEvidence "security-run:client-access-v1" ;
    kairos-ext:failClosed true .
"""
        + _entitlement_ttl("CountryPermissions", "country_reference", country)
        + _entitlement_ttl("CityPermissions", "city_reference", city)
    )
    text = _POLICY.sub(lambda _m: policy, _gold_text("client"), count=1)
    return _generate("client", gold_path=_write_gold(tmp_path, "client", text))[_ROLES]


@pytest.fixture(scope="module")
def emitted(tmp_path_factory) -> dict[tuple[str, str], str]:
    return {
        (shape, identity): _emit(tmp_path_factory.mktemp(f"{shape}-{identity}"), shape, identity)
        for shape in _SHAPES
        for identity in ("objectId", "upn", "upnOrObjectId")
    }


def _context(persona, rows, grants) -> dax_eval.Context:
    tables: dict[str, list[dict[str, str]]] = {_TABLE: rows}
    for name, key in (
        ("CountryPermissions", "country_reference"),
        ("CityPermissions", "city_reference"),
    ):
        tables[f"entitlement_{name}"] = [
            {"user_reference": user, key: value} for user, value in grants.get(name, [])
        ]
    return dax_eval.Context(upn=persona.upn, object_id=persona.object_id, tables=tables)


def _policy(shape: str, identity: str, rows) -> oracle.Policy:
    country, city = _SHAPES[shape][2]
    return oracle.Policy(
        identity=identity,
        entitlements=(
            oracle.Entitlement(
                "CountryPermissions", "user_reference", "country_reference", (country,)
            ),
            oracle.Entitlement("CityPermissions", "user_reference", "city_reference", (city,)),
        ),
        lookup_rows={_TABLE: rows},
    )


def _ids(rows) -> set[str]:
    return {row["client_id"] for row in rows}


def _shown(roles: str, persona, rows, grants) -> set[str]:
    body = dax_eval.table_filters(roles, "ClientReader")[_TABLE]
    return _ids(dax_eval.visible(body, _TABLE, _context(persona, rows, grants)))


def _expected(shape, identity, persona, rows, grants) -> set[str]:
    return _ids(
        oracle.visible(
            _policy(shape, identity, rows), _TABLE, rows, grants, persona.upn, persona.object_id
        )
    )


@pytest.mark.parametrize("identity", ["objectId", "upn", "upnOrObjectId"])
@pytest.mark.parametrize("shape", sorted(_SHAPES))
@pytest.mark.parametrize("persona", generate.PERSONAS, ids=lambda item: item.name)
def test_generated_filter_matches_the_oracle(emitted, shape, identity, persona):
    rows = generate.clients()
    grants = generate.entitlement_rows()
    shown = _shown(emitted[(shape, identity)], persona, rows, grants)
    expected = _expected(shape, identity, persona, rows, grants)
    assert shown - expected == set(), f"leak: {sorted(shown - expected)}"
    assert expected - shown == set(), f"over-blocked: {sorted(expected - shown)}"


def test_personas_exercise_both_outcomes(emitted):
    """Guard against a vacuous pass: some personas see rows, some see none."""
    rows, grants = generate.clients(), generate.entitlement_rows()
    counts = {
        persona.name: len(_shown(emitted[("and-direct", "objectId")], persona, rows, grants))
        for persona in generate.PERSONAS
    }
    assert counts["global"] == len(rows)
    assert counts["nobody"] == 0
    assert counts["country-only"] == 0  # AND: no city grant, nothing visible
    assert 0 < counts["be-antwerp"] < len(rows)


def test_engine_matching_is_case_insensitive(emitted):
    """A grant for "BE" shows "be" rows too: keys differing only by case are one key."""
    rows, grants = generate.clients(), generate.entitlement_rows()
    persona = next(item for item in generate.PERSONAS if item.name == "be-antwerp")
    shown = _shown(emitted[("and-direct", "objectId")], persona, rows, grants)
    lower = {
        row["client_id"]
        for row in rows
        if row["country"] == "be" and row["city"] in ("Antwerp", "ANTWERP")
    }
    assert lower and lower <= shown


def test_entitlement_tables_show_only_the_users_own_rows(emitted):
    grants = generate.entitlement_rows()
    filters = dax_eval.table_filters(emitted[("and-direct", "upnOrObjectId")], "ClientReader")
    for persona in generate.PERSONAS:
        ctx = _context(persona, generate.clients(), grants)
        own = dax_eval.visible(
            filters["entitlement_CountryPermissions"], "entitlement_CountryPermissions", ctx
        )
        users = {row["user_reference"].casefold() for row in own}
        assert users <= {persona.upn.casefold(), persona.object_id.casefold()}


@pytest.mark.parametrize(
    ("mutation", "kind"),
    [
        (("&&", "||"), "leak"),
        (('"*" IN __allowed_1\n', '"#" IN __allowed_1\n'), "over-blocked"),
        (("USEROBJECTID ()", "USERPRINCIPALNAME ()"), "over-blocked"),
    ],
)
def test_the_harness_catches_a_broken_filter(emitted, mutation, kind):
    """Mutate the generated DAX; at least one persona must then disagree with the oracle."""
    old, new = mutation
    roles = emitted[("and-direct", "objectId")]
    assert old in roles
    broken = roles.replace(old, new)
    rows, grants = generate.clients(), generate.entitlement_rows()
    disagreements = set()
    for persona in generate.PERSONAS:
        shown = _shown(broken, persona, rows, grants)
        expected = _expected("and-direct", "objectId", persona, rows, grants)
        if shown - expected:
            disagreements.add("leak")
        if expected - shown:
            disagreements.add("over-blocked")
    assert kind in disagreements


def test_an_unknown_dax_shape_is_refused(emitted):
    roles = emitted[("and-direct", "objectId")].replace(" IN __allowed_2", " IN VALUES(x)", 1)
    persona = generate.PERSONAS[0]
    with pytest.raises(dax_eval.UnknownShape):
        _shown(roles, persona, generate.clients(), generate.entitlement_rows())


@pytest.mark.parametrize("seed", range(20))
def test_removing_a_grant_never_widens_visibility(emitted, seed):
    rng = random.Random(seed)
    rows = generate.clients(seed=seed)
    persona = generate.Persona("random", "r@example.test", "oid-r")
    keys = {
        "CountryPermissions": [*generate.COUNTRIES, "XX"],
        "CityPermissions": [*generate.CITIES, "Nowhere"],
    }
    grants = {
        table: [("oid-r", value) for value in rng.sample(values, rng.randint(0, 4))]
        for table, values in keys.items()
    }
    roles = emitted[("or-columns-and-lookup", "objectId")]
    before = _shown(roles, persona, rows, grants)
    assert before == _expected("or-columns-and-lookup", "objectId", persona, rows, grants)
    table = rng.choice(sorted(grants))
    if grants[table]:
        reduced = {**grants, table: grants[table][1:]}
        assert _shown(roles, persona, rows, reduced) <= before


@pytest.mark.parametrize("seed", range(10))
def test_and_never_shows_more_than_either_table_alone(seed):
    rng = random.Random(seed)
    rows = generate.clients(seed=seed)
    grants = {
        "CountryPermissions": [("oid-r", value) for value in rng.sample(generate.COUNTRIES, 3)],
        "CityPermissions": [("oid-r", value) for value in rng.sample(generate.CITIES, 3)],
    }
    both = _policy("and-direct", "objectId", rows)
    alone = [
        oracle.Policy("objectId", (entitlement,), lookup_rows={_TABLE: rows})
        for entitlement in both.entitlements
    ]
    combined = _ids(oracle.visible(both, _TABLE, rows, grants, "r@example.test", "oid-r"))
    for policy in alone:
        assert combined <= _ids(
            oracle.visible(policy, _TABLE, rows, grants, "r@example.test", "oid-r")
        )
