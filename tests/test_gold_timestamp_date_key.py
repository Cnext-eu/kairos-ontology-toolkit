# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""DD-268 §2: every business timestamp in Gold gets a hidden date key (#1109).

A relationship matches on the exact value, so a timestamp joined to the day-level calendar
matches no day once it has a time of day. The scenario hub's `PostedDate` role binds the
timestamp `fact_payment.posted_at`; the end-to-end tests mutate a copy of that hub.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from kairos_ontology.core.projections.dbt.gold_render import _dbt_table_sql
from kairos_ontology.core.projections.dbt.gold_shape import (
    DATE_KEY_RULE,
    _columns,
    date_key_name,
    date_key_source,
)
from kairos_ontology.core.projections.dbt.gold_specs import GoldContractError
from kairos_ontology.core.projections.dbt.policy_specs import (
    CanonicalTypeKind,
    CanonicalTypeSpec,
    SilverColumnRole,
)
from tests import semantic_baseline as baseline

_PRODUCT = Path("model") / "products" / "invoicing.ttl"


def _column(name, kind, role=SilverColumnRole.BUSINESS, provenance=("property:x",)):
    return SimpleNamespace(
        name=name,
        canonical_type=CanonicalTypeSpec(kind),
        nullable=True,
        role=role.value,
        description=name,
        provenance=provenance,
    )


def _model(*columns):
    return SimpleNamespace(columns=columns, identity=SimpleNamespace(model_name="silver_payment"))


class TestShape:
    def test_a_business_timestamp_gets_a_hidden_date_key_beside_it(self):
        columns = _columns(
            _model(
                _column("payment_id", CanonicalTypeKind.STRING),
                _column("posted_at", CanonicalTypeKind.TIMESTAMP),
                _column("paid_amount", CanonicalTypeKind.DECIMAL),
            ),
            "urn:test",
        )
        assert [item.name for item in columns] == [
            "payment_id",
            "posted_at",
            "posted_at_date",
            "paid_amount",
        ]
        key = columns[2]
        assert key.hidden
        assert key.canonical_type.kind is CanonicalTypeKind.DATE
        assert key.source_name == "posted_at"
        assert key.expression == "cast(posted_at as date)"
        assert date_key_source(key) == "posted_at"
        assert DATE_KEY_RULE in key.provenance
        # The timestamp itself is unchanged and stays visible.
        assert not columns[1].hidden and columns[1].expression == ""

    def test_the_key_carries_no_property_tag(self):
        """A copied `property:` tag would make a measure on the timestamp's property
        resolve to two columns."""
        (_, key) = _columns(_model(_column("posted_at", CanonicalTypeKind.TIMESTAMP)), "u")
        assert not any(item.startswith("property:") for item in key.provenance)

    @pytest.mark.parametrize(
        "role",
        [SilverColumnRole.AUDIT, SilverColumnRole.HISTORY, SilverColumnRole.SOURCE_IDENTITY],
    )
    def test_a_technical_timestamp_gets_none(self, role):
        columns = _columns(
            _model(_column("_loaded_at", CanonicalTypeKind.TIMESTAMP, role=role, provenance=())),
            "u",
        )
        assert [item.name for item in columns] == ["_loaded_at"]

    def test_a_date_gets_none(self):
        columns = _columns(_model(_column("payment_date", CanonicalTypeKind.DATE)), "u")
        assert [item.name for item in columns] == ["payment_date"]

    def test_an_excluded_timestamp_gets_none(self):
        columns = _columns(
            _model(
                _column("payment_id", CanonicalTypeKind.STRING),
                _column("posted_at", CanonicalTypeKind.TIMESTAMP),
            ),
            "u",
            excluded=frozenset({"posted_at"}),
        )
        assert [item.name for item in columns] == ["payment_id"]

    def test_a_taken_name_fails_instead_of_shadowing_the_column(self):
        with pytest.raises(GoldContractError) as raised:
            _columns(
                _model(
                    _column("posted_at", CanonicalTypeKind.TIMESTAMP),
                    _column("posted_at_date", CanonicalTypeKind.DATE),
                ),
                "u",
            )
        assert raised.value.code == "gold.timestamp-date-key-collision"

    def test_the_name_is_the_timestamp_with_a_date_suffix(self):
        assert date_key_name("posted_at") == "posted_at_date"


class TestDbtModel:
    def _table(self):
        (timestamp, key) = _columns(_model(_column("posted_at", CanonicalTypeKind.TIMESTAMP)), "u")
        return SimpleNamespace(
            columns=(timestamp, key),
            schema_name="gold",
            source_version="1",
            role=SimpleNamespace(value="fact"),
            source_model="silver_payment",
            fact_grain="",
            bridge_grain="",
        )

    def _physical(self, materialization):
        return SimpleNamespace(
            materialization=materialization,
            unique_key=("payment_sk",) if materialization == "incremental" else (),
            updated_at="",
            current_filter="",
        )

    def test_the_key_is_selected_as_a_cast(self):
        sql = _dbt_table_sql(self._table(), self._physical("table"))
        assert "    posted_at as posted_at,\n" in sql
        assert "    cast(posted_at as date) as posted_at_date\n" in sql

    def test_an_incremental_table_fails_on_a_schema_change(self):
        """dbt's default ignores a new column on an incremental table, so the Delta table
        would lack the key the semantic model declares."""
        sql = _dbt_table_sql(self._table(), self._physical("incremental"))
        assert "on_schema_change='fail'" in sql

    def test_a_table_model_is_unchanged(self):
        sql = _dbt_table_sql(self._table(), self._physical("table"))
        assert "on_schema_change" not in sql


def _mutated_hub(tmp_path: Path, *replacements: tuple[str, str]) -> Path:
    source = tmp_path / "source"
    shutil.copytree(baseline.HUB, source, ignore=shutil.ignore_patterns("expected", ".kairos"))
    path = source / _PRODUCT
    text = path.read_text(encoding="utf-8")
    for old, new in replacements:
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    path.write_bytes(text.encode("utf-8"))
    return source


@pytest.fixture(scope="module")
def emitted(tmp_path_factory) -> baseline.Emission:
    return baseline.emit(tmp_path_factory.mktemp("date-key"))


class TestEndToEnd:
    def test_the_role_relates_through_the_key(self, emitted):
        relationships = emitted.files[
            "powerbi/invoicing/Invoicing.SemanticModel/definition/relationships.tmdl"
        ].decode("utf-8")
        assert "fromColumn: fact_payment.posted_at_date" in relationships
        assert "fromColumn: fact_payment.posted_at\n" not in relationships

    def test_the_report_names_the_authored_column_and_its_key(self, emitted):
        roles = {item["name"]: item for item in emitted.reports["invoicing"]["calendar"]["roles"]}
        assert roles["PostedDate"] == {
            "name": "PostedDate",
            "binding": "fact_payment.posted_at",
            "date_key": "posted_at_date",
        }
        assert "date_key" not in roles["InvoiceDate"]

    def test_a_primary_relationship_naming_the_timestamp_still_applies(self, tmp_path):
        hub = _mutated_hub(
            tmp_path,
            (
                '"fact_invoice.invoice_date -> dim_date.full_date" ;',
                '"fact_payment.posted_at -> dim_date.full_date" ;',
            ),
        )
        result = baseline.emit(tmp_path / "work", hub=hub)
        model = baseline.digest(result.files, "invoicing")
        active = {
            item["from"]: item["active"]
            for item in model["relationships"]
            if item["to"] == "dim_date.full_date"
        }
        assert active["fact_payment.posted_at_date"] is True

    def test_dax_naming_the_timestamp_fails_with_the_key_to_use(self, tmp_path):
        """A measure written before DD-268 declares and names the timestamp."""
        hub = _mutated_hub(
            tmp_path,
            (
                "USERELATIONSHIP(fact_payment[posted_at_date], dim_date[full_date])",
                "USERELATIONSHIP(fact_payment[posted_at], dim_date[full_date])",
            ),
            ('"fact_payment.posted_at_date" , "dim_date', '"fact_payment.posted_at" , "dim_date'),
        )
        with pytest.raises(AssertionError) as raised:
            baseline.emit(tmp_path / "work", hub=hub)
        message = str(raised.value)
        assert "calendar.dax-names-timestamp-role" in message
        # Quoted as DAX writes it, so an author can search for it (found on a real hub).
        assert "names 'fact_payment'[posted_at] in a relationship function" in message
        assert "use 'fact_payment'[posted_at_date]" in message
        assert "fact_payment.posted_at_date in its measureColumnDependency" in message

    def test_a_calendar_outside_utc_asks_about_the_stored_day(self, tmp_path):
        """The scenario's calendar is in Europe/Brussels; without its exception the
        PostedDate role is reported."""
        hub = _mutated_hub(
            tmp_path,
            (
                ' ,\n    "semantic-model.timestamp-role-is-the-stored-day on relationship '
                "fact_payment.posted_at_date -> dim_date.full_date: the ledger posts in local "
                "time, so the stored day is the calendar's day\" .",
                " .",
            ),
        )
        result = baseline.emit(tmp_path / "work", hub=hub)
        output = result.outputs["emit-gold invoicing --confirm-emit"]
        assert "calendar.timestamp-day-is-stored-day" in output
        assert "Europe/Brussels" in output
