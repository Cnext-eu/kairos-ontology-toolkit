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
from tests.rls_synthetic.fixtures import (
    ROLES,
    grant_list_ttl,
    policy_block,
    with_policy,
    generate_client,
    write_client,
)

_TABLE = "dim_client"


_LOOKUP_TTL = (
    'kairos-ext:targetColumn "Client.client_id" ; kairos-ext:lookupTable "Client" ; '
    'kairos-ext:lookupKeyColumn "city" ; kairos-ext:lookupReturnColumn "client_id" ; '
    'kairos-ext:lookupConditionColumn "client_type" ; '
    'kairos-ext:lookupConditionValue "CORPORATE", "SME"'
)

#: #1189: a lookup whose reached cities are matched against two columns, ORed. The
#: client whose id is "Antwerp" (city Ghent) is reached through the second column only.
_OR_LOOKUP_TTL = (
    'kairos-ext:targetColumn "Client.city", "Client.client_id" ; '
    'kairos-ext:lookupTable "Client" ; '
    'kairos-ext:lookupKeyColumn "country" ; kairos-ext:lookupReturnColumn "city" ; '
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
    "or-lookup-and-direct": (
        _OR_LOOKUP_TTL,
        'kairos-ext:targetColumn "Client.city"',
        (
            oracle.Target(
                _TABLE,
                ("city", "client_id"),
                oracle.Lookup(_TABLE, "country", "city", "client_type", ("CORPORATE", "SME")),
            ),
            oracle.Target(_TABLE, ("city",)),
        ),
    ),
}


def _emit(tmp_path: Path, shape: str, identity: str) -> str:
    country, city, _ = _SHAPES[shape]
    block = (
        policy_block(identity=identity, tables=("CountryPermissions", "CityPermissions"))
        + grant_list_ttl("CountryPermissions", "country_reference", country)
        + grant_list_ttl("CityPermissions", "city_reference", city)
    )
    return generate_client(write_client(tmp_path, with_policy(block)))[ROLES]


@pytest.fixture(scope="module")
def emitted(tmp_path_factory) -> dict[tuple[str, str], str]:
    return {
        (shape, identity): _emit(tmp_path_factory.mktemp(f"{shape}-{identity}"), shape, identity)
        for shape in _SHAPES
        for identity in ("objectId", "upn", "upnOrObjectId")
    }


def _context(persona, rows, grants, filters=None) -> dax_eval.Context:
    tables: dict[str, list[dict[str, str]]] = {_TABLE: rows}
    for name, key in (
        ("CountryPermissions", "country_reference"),
        ("CityPermissions", "city_reference"),
    ):
        tables[f"grant_{name}"] = [
            {"user_reference": user, key: value} for user, value in grants.get(name, [])
        ]
    return dax_eval.Context(persona.upn, persona.object_id, tables, filters or {})


def _policy(shape: str, identity: str, rows) -> oracle.Policy:
    country, city = _SHAPES[shape][2]
    return oracle.Policy(
        identity=identity,
        lists=(
            oracle.GrantList(
                "CountryPermissions", "user_reference", "country_reference", (country,)
            ),
            oracle.GrantList("CityPermissions", "user_reference", "city_reference", (city,)),
        ),
        lookup_rows={_TABLE: rows},
    )


def _ids(rows) -> set[str]:
    return {row["client_id"] for row in rows}


def _shown(roles: str, persona, rows, grants) -> set[str]:
    return _ids(_visible(roles, _TABLE, persona, rows, grants))


def _visible(roles: str, table: str, persona, rows, grants) -> list[dict[str, str]]:
    filters = dax_eval.table_filters(roles, "ClientReader")
    return dax_eval.visible(filters[table], table, _context(persona, rows, grants, filters))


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
    grants = generate.grant_rows()
    shown = _shown(emitted[(shape, identity)], persona, rows, grants)
    expected = _expected(shape, identity, persona, rows, grants)
    assert shown - expected == set(), f"leak: {sorted(shown - expected)}"
    assert expected - shown == set(), f"over-blocked: {sorted(expected - shown)}"


def test_personas_exercise_both_outcomes(emitted):
    """Guard against a vacuous pass: some personas see rows, some see none."""
    rows, grants = generate.clients(), generate.grant_rows()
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
    rows, grants = generate.clients(), generate.grant_rows()
    persona = next(item for item in generate.PERSONAS if item.name == "be-antwerp")
    shown = _shown(emitted[("and-direct", "objectId")], persona, rows, grants)
    lower = {
        row["client_id"]
        for row in rows
        if row["country"] == "be" and row["city"] in ("Antwerp", "ANTWERP")
    }
    assert lower and lower <= shown


def test_grant_tables_show_only_the_users_own_rows(emitted):
    grants = generate.grant_rows()
    filters = dax_eval.table_filters(emitted[("and-direct", "upnOrObjectId")], "ClientReader")
    for persona in generate.PERSONAS:
        ctx = _context(persona, generate.clients(), grants)
        own = dax_eval.visible(
            filters["grant_CountryPermissions"], "grant_CountryPermissions", ctx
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
    rows, grants = generate.clients(), generate.grant_rows()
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
        _shown(roles, persona, generate.clients(), generate.grant_rows())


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
        oracle.Policy("objectId", (item,), lookup_rows={_TABLE: rows})
        for item in both.lists
    ]
    combined = _ids(oracle.visible(both, _TABLE, rows, grants, "r@example.test", "oid-r"))
    for policy in alone:
        assert combined <= _ids(
            oracle.visible(policy, _TABLE, rows, grants, "r@example.test", "oid-r")
        )


_COPY = f"security_lookup_{_TABLE}"


@pytest.mark.parametrize("persona", generate.PERSONAS, ids=lambda item: item.name)
def test_a_lookup_copy_shows_only_the_rows_the_lookup_reads(emitted, persona):
    """#1200: hidden is not secured. A Build user who queries the copy gets the rows of
    their own granted cities that meet the lookup's condition, and nothing else; the
    wildcard is not a value of the key column, so it opens nothing here."""
    rows, grants = generate.clients(), generate.grant_rows()
    shown = _ids(_visible(emitted[("or-columns-and-lookup", "objectId")], _COPY, persona, rows, grants))
    cities = {
        value.casefold()
        for user, value in grants.get("CityPermissions", [])
        if user.casefold() == persona.object_id.casefold() and value.strip()
    }
    assert shown == {
        row["client_id"]
        for row in rows
        if row["city"].casefold() in cities and row["client_type"].casefold() in ("corporate", "sme")
    }


def test_the_lookup_copy_is_neither_open_nor_always_empty(emitted):
    """Guard the test above against a vacuous pass."""
    rows, grants = generate.clients(), generate.grant_rows()
    roles = emitted[("or-columns-and-lookup", "objectId")]
    counts = {
        persona.name: len(_visible(roles, _COPY, persona, rows, grants))
        for persona in generate.PERSONAS
    }
    assert counts["nobody"] == 0
    assert counts["global"] == 0  # the wildcard: every client, no lookup row
    assert 0 < counts["be-antwerp"] < len(rows)


def test_a_lookup_copy_without_a_filter_is_refused(emitted):
    roles = emitted[("or-columns-and-lookup", "objectId")]
    broken = roles.replace(f"tablePermission {_COPY} ", "tablePermission other ")
    assert broken != roles
    with pytest.raises(dax_eval.UnknownShape, match="does not filter"):
        _shown(broken, generate.PERSONAS[0], generate.clients(), generate.grant_rows())


def test_a_lookup_over_several_columns_reaches_through_each(emitted):
    """#1189: guard the OR lookup shape against a vacuous pass. The lookup reaches the
    city Antwerp; the client whose id is "Antwerp" lives in Ghent, so only the second
    column shows it. Dropping that column's test must hide it."""
    persona = next(item for item in generate.PERSONAS if item.name == "by-upn")  # DE, city *
    rows = [
        {"client_id": "C900", "country": "DE", "city": "Antwerp", "client_type": "SME"},
        {"client_id": "Antwerp", "country": "NL", "city": "Ghent", "client_type": "SME"},
    ]
    grants = generate.grant_rows()
    roles = emitted[("or-lookup-and-direct", "upn")]
    second = "|| 'dim_client'[client_id] IN __reached_2"
    assert "'dim_client'[city] IN __reached_2" in roles
    assert second in roles
    expected = _expected("or-lookup-and-direct", "upn", persona, rows, grants)
    assert _shown(roles, persona, rows, grants) == expected == {"C900", "Antwerp"}
    assert _shown(roles.replace(second, ""), persona, rows, grants) == {"C900"}
