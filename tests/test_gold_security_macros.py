# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Which grant values the shipped dbt test macros report (#1200), by running their SQL.

SQLite runs it, so this proves the rules and not the warehouse's comparison semantics: SQL
Server ignores trailing spaces in ``<>``, which the end marker in ``kairos_not_padded`` is
there for. The Fabric harness covers that.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace

import jinja2
import pytest

import kairos_ontology

_MACROS = Path(kairos_ontology.__file__).parent / "templates/dbt/macros/kairos_security_tests.sql"
_OBJECT_ID = "3f2504e0-4f89-41d3-9a0c-0305e82c3301"
_UPN = "ann@example.test"
_GUEST = "ann_partner.test#EXT#@example.onmicrosoft.com"


def _reported(macro: str, rows: list[str | None], **arguments) -> list:
    adapter = SimpleNamespace(quote=lambda name: f'"{name}"')
    environment = jinja2.Environment(extensions=["jinja2.ext.do"])
    module = environment.from_string(
        _MACROS.read_text(encoding="utf-8"), globals={"adapter": adapter}
    ).module
    sql = getattr(module, f"test_{macro}")("grants", "value", **arguments)
    with sqlite3.connect(":memory:") as db:
        db.create_function("concat", 2, lambda left, right: (left or "") + (right or ""))
        db.execute('create table grants ("value" text)')
        db.executemany("insert into grants values (?)", [(value,) for value in rows])
        return [row[0] for row in db.execute(sql)]


def test_padded_values_are_reported_and_blank_ones_left_to_the_blank_test():
    values = ["BE", " BE", "BE ", " BE ", "New York", "*", "", "  ", None]
    assert _reported("kairos_not_padded", values) == [" BE", "BE ", " BE "]


@pytest.mark.parametrize(
    ("identity", "accepted"),
    [
        ("objectId", {_OBJECT_ID, _OBJECT_ID.upper()}),
        ("upn", {_UPN, _GUEST}),
        ("upnOrObjectId", {_OBJECT_ID, _OBJECT_ID.upper(), _UPN, _GUEST}),
    ],
)
def test_a_user_value_of_the_wrong_kind_is_reported(identity, accepted):
    wrong = ["Ann Peeters", "ann", "ann peeters@example.test", _OBJECT_ID.replace("-", ""), ""]
    values = [_OBJECT_ID, _OBJECT_ID.upper(), _UPN, _GUEST, *wrong]
    reported = _reported("kairos_user_identity_format", [*values, None], identity=identity)
    assert reported == [value for value in values if value not in accepted]


@pytest.mark.parametrize(
    ("rows", "reported"),
    [
        (["finance", "Sales-360"], []),  # compared ignoring case, as the model does
        (["finance", "it's"], []),
        (["finance", "sales", "", None], [0]),
        ([], [0]),
    ],
)
def test_a_product_none_of_whose_values_is_in_the_table_is_reported(rows, reported):
    """DD-274: a value misspelled in the policy leaves the product without a single grant."""
    values = ["SALES-360", "It's"]
    assert _reported("kairos_condition_value_present", rows, values=values) == reported


def test_a_padded_user_is_reported_once_by_the_padding_test_only():
    padded = [f" {_UPN} "]
    assert _reported("kairos_not_padded", padded) == padded
    assert _reported("kairos_user_identity_format", padded, identity="upn") == []
