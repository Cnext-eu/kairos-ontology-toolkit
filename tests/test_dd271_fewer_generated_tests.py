# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""DD-271: the generated dbt package checks the same things with fewer queries.

- A model's ``not_null`` column tests become one ``kairos_not_null_columns`` test.
- A Gold table rebuilt from one Silver model does not repeat the Silver tests on the columns
  it passes through.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from jinja2 import Environment

from kairos_ontology.core.projections.dbt.gold_render import _schema_yaml
from kairos_ontology.core.projections.dbt.null_tests import (
    NOT_NULL_COLUMNS_TEST,
    combine_not_null_tests,
    inherited,
    silver_guarantees,
    unique_scope,
)
from kairos_ontology.core.projections.dbt.policy_specs import CanonicalTypeKind, GoldTableRole

_MACRO = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "kairos_ontology"
    / "templates"
    / "dbt"
    / "macros"
    / "kairos_null_tests.sql"
)


# --- combining not_null -------------------------------------------------------------------


class TestCombineNotNullTests:
    def test_plain_not_null_tests_move_to_one_model_test_in_column_order(self):
        columns = [
            {"name": "id", "tests": ["not_null", "unique"]},
            {"name": "note", "tests": []},
            {"name": "code", "tests": ["not_null"]},
        ]

        test = combine_not_null_tests(columns)

        assert test == {NOT_NULL_COLUMNS_TEST: {"arguments": {"columns": ["id", "code"]}}}
        assert [column["tests"] for column in columns] == [["unique"], [], []]

    def test_a_configured_not_null_keeps_its_own_test(self):
        """One query cannot apply a different severity or `where` per column."""
        warn = {"not_null": {"config": {"severity": "warn"}}}
        columns = [{"name": "id", "tests": [warn]}, {"name": "code", "tests": ["not_null"]}]

        test = combine_not_null_tests(columns)

        assert test == {NOT_NULL_COLUMNS_TEST: {"arguments": {"columns": ["code"]}}}
        assert columns[0]["tests"] == [warn]

    def test_no_not_null_column_means_no_test(self):
        columns = [{"name": "id", "tests": ["unique"]}, {"name": "note"}]

        assert combine_not_null_tests(columns) is None
        assert columns[0]["tests"] == ["unique"]


# --- the macro ----------------------------------------------------------------------------


def _render_macro(columns: list[str]) -> str:
    """Render the shipped macro the way dbt would, with ANSI identifier quoting."""
    env = Environment()
    env.globals["adapter"] = SimpleNamespace(quote=lambda name: f'"{name}"')
    module = env.from_string(_MACRO.read_text(encoding="utf-8")).module
    return str(module.test_kairos_not_null_columns(model="sample", columns=columns))


class TestNotNullColumnsMacro:
    @pytest.fixture
    def database(self):
        connection = sqlite3.connect(":memory:")
        connection.execute('create table sample ("id" integer, "code" text, "note" text)')
        yield connection
        connection.close()

    def test_clean_rows_pass(self, database):
        database.executemany("insert into sample values (?, ?, ?)", [(1, "a", None), (2, "b", "x")])

        assert database.execute(_render_macro(["id", "code"])).fetchall() == []

    def test_a_null_fails_with_one_row_counting_nulls_per_column(self, database):
        database.executemany(
            "insert into sample values (?, ?, ?)",
            [(1, None, None), (None, None, "x"), (3, "c", "y")],
        )

        assert database.execute(_render_macro(["id", "code"])).fetchall() == [(1, 2)]

    def test_an_empty_model_passes(self, database):
        assert database.execute(_render_macro(["id", "code"])).fetchall() == []

    def test_one_column(self, database):
        database.execute("insert into sample values (null, 'a', 'b')")

        assert database.execute(_render_macro(["id"])).fetchall() == [(1,)]


# --- what a Silver column guarantees ------------------------------------------------------


class TestSilverGuarantees:
    def test_plain_tests(self):
        assert silver_guarantees(("not_null", "unique")) == {"not_null", "unique"}

    def test_a_unique_restricted_to_current_rows(self):
        tests = ({"unique": {"config": {"where": "is_current = 1"}}},)

        assert unique_scope(tests) == "is_current = 1"
        assert silver_guarantees(tests) == {"unique:is_current = 1"}

    @pytest.mark.parametrize(
        "test",
        [
            {"unique": {"config": {"severity": "warn"}}},
            {"unique": {"config": {"where": "x = 1", "severity": "warn"}}},
            {"unique": {"arguments": {}}},
            {"not_null": {"config": {"severity": "warn"}}},
        ],
    )
    def test_a_test_with_other_config_guarantees_nothing(self, test):
        assert silver_guarantees((test,)) == frozenset()

    def test_a_current_rows_guarantee_covers_only_the_same_filter(self):
        guarantees = frozenset({"unique:is_current = 1", "not_null"})

        assert inherited("unique", guarantees, row_filter="is_current = 1")
        assert not inherited("unique", guarantees, row_filter="")
        assert not inherited("unique", guarantees, row_filter="is_current = 0")
        # Filtering rows never introduces a null.
        assert inherited("not_null", guarantees, row_filter="is_current = 1")
        assert inherited("not_null", guarantees, row_filter="")

    def test_a_guarantee_over_every_row_covers_any_filter(self):
        assert inherited("unique", frozenset({"unique"}), row_filter="is_current = 1")

    def test_other_tests_are_never_inherited(self):
        assert not inherited("accepted_values", frozenset({"not_null", "unique"}), row_filter="")


# --- Gold ---------------------------------------------------------------------------------


def _gold(*, materialization="table", current_filter="", expression="", source_model="customer"):
    """A one-table Gold spec and physical plan: `customer_sk` key, `code`, `label`."""
    string = SimpleNamespace(kind=CanonicalTypeKind.STRING)

    def column(name, *, derived=""):
        return SimpleNamespace(
            name=name,
            source_name=name,
            expression=derived,
            accepted_values=(),
            canonical_type=string,
            role="business",
            provenance=(),
        )

    table = SimpleNamespace(
        name="dim_customer",
        source_model=source_model,
        source_version="1.0.0",
        role=GoldTableRole.DIMENSION,
        columns=(column("customer_sk"), column("code"), column("label", derived=expression)),
    )
    plan = SimpleNamespace(
        name="dim_customer",
        primary_key="customer_sk",
        materialization=materialization,
        current_filter=current_filter,
        columns=tuple(
            SimpleNamespace(name=name, nullable=False, comment=name, physical_type="VARCHAR(10)")
            for name in ("customer_sk", "code", "label")
        ),
    )
    spec = SimpleNamespace(
        tables=(table,), profile=SimpleNamespace(value="dimensional"), profile_version="1"
    )
    return spec, SimpleNamespace(tables=(plan,))


_SILVER = {
    "customer": {
        "customer_sk": ("not_null", "unique"),
        "code": ("not_null",),
        "label": ("not_null",),
    }
}


def _model(spec, physical, silver=_SILVER) -> dict:
    return yaml.safe_load(_schema_yaml(spec, physical, silver))["models"][0]


def _tested(model: dict) -> dict[str, list]:
    combined = set()
    for test in model.get("data_tests", ()):
        combined.update(test[NOT_NULL_COLUMNS_TEST]["arguments"]["columns"])
    return {
        column["name"]: (["not_null"] if column["name"] in combined else []) + column["tests"]
        for column in model["columns"]
    }


class TestGoldRepeats:
    def test_a_passthrough_column_of_a_table_is_not_tested_again(self):
        model = _model(*_gold())

        assert _tested(model) == {"customer_sk": [], "code": [], "label": []}
        assert "data_tests" not in model

    def test_a_derived_column_keeps_its_test(self):
        """`label` is computed in Gold, so the Silver test says nothing about it."""
        model = _model(*_gold(expression="upper(label)"))

        assert _tested(model) == {"customer_sk": [], "code": [], "label": ["not_null"]}

    def test_an_incremental_table_keeps_every_test(self):
        """It keeps rows from earlier runs, which today's Silver tests did not see."""
        model = _model(*_gold(materialization="incremental"))

        assert _tested(model) == {
            "customer_sk": ["not_null", "unique"],
            "code": ["not_null"],
            "label": ["not_null"],
        }

    def test_a_source_model_outside_this_package_keeps_every_test(self):
        model = _model(*_gold(source_model="supplier"))

        assert _tested(model)["customer_sk"] == ["not_null", "unique"]

    def test_without_silver_models_every_test_is_emitted(self):
        model = _model(*_gold(), silver={})

        assert _tested(model)["customer_sk"] == ["not_null", "unique"]

    def test_scd2_uniqueness_carries_over_only_to_the_current_rows(self):
        silver = {
            "customer": {
                **_SILVER["customer"],
                "customer_sk": ("not_null", {"unique": {"config": {"where": "is_current = 1"}}}),
            }
        }

        current = _model(*_gold(current_filter="is_current = 1"), silver=silver)
        history = _model(*_gold(), silver=silver)

        assert _tested(current)["customer_sk"] == []
        assert _tested(history)["customer_sk"] == ["unique"]
