# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""The country holiday table: ``holidayTableSource "seed:<name>"`` (DD-268 §6).

``dim_date.is_holiday`` marks one locality for every product, which does not fit a hub that
spans countries. The holiday table keeps ``dim_date`` neutral and publishes every country's
holidays as ``gold_shared.dim_public_holiday``; a business-day measure picks the country.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from kairos_ontology.core.projections.dbt.calendar_columns import (
    HOLIDAY_TABLE,
    HOLIDAY_TABLE_COLUMN_NAMES,
    HOLIDAY_TABLE_COLUMNS,
)

_URI = "https://example.test/ontology/party#Calendar"
_REPO = Path(__file__).resolve().parents[1]


def _calendar(seed: str = "public_holidays"):
    from kairos_ontology.core.projections.dbt.gold_specs import GoldCalendarSpec

    return GoldCalendarSpec(
        resource_uri=_URI,
        start_date="2018-01-01",
        end_date="2030-12-31",
        fiscal_year_start_month=1,
        week_pattern="iso-8601",
        locale="en-GB",
        holiday_source="none",
        time_zone="UTC",
        period_closure="open-periods-included",
        roles=(),
        approved=True,
        holiday_table_seed=seed,
    )


def _fact(table_source: str | None):
    from kairos_ontology.core.projections.dbt.policy_specs import (
        AuthoredValuesFact,
        CalendarFact,
    )

    def value(*items: str) -> AuthoredValuesFact:
        return AuthoredValuesFact(_URI, "urn:predicate", items)

    return CalendarFact(
        resource_uri=_URI,
        start_date=value("2018-01-01"),
        end_date=value("2030-12-31"),
        fiscal_year_start_month=value("1"),
        week_pattern=value("iso-8601"),
        locale=value("en-GB"),
        holiday_source=value("none"),
        time_zone=value("UTC"),
        period_closure=value("open-periods-included"),
        role_playing_dates=value("orderDate"),
        approval_status=value("approved"),
        holiday_table_source=None if table_source is None else value(table_source),
    )


class TestDeclaration:
    def test_the_columns_are_the_ones_the_seed_carries(self):
        assert [column.name for column in HOLIDAY_TABLE_COLUMNS] == [
            "country_code",
            "holiday_date",
            "holiday_name",
            "source",
        ]
        assert HOLIDAY_TABLE_COLUMN_NAMES == {column.name for column in HOLIDAY_TABLE_COLUMNS}

    def test_the_vocabulary_declares_the_term(self):
        vocabulary = (_REPO / "src/kairos_ontology/scaffold/kairos-ext.ttl").read_text(
            encoding="utf-8"
        )
        shapes = (_REPO / "src/kairos_ontology/scaffold/kairos-ext-shapes.shacl.ttl").read_text(
            encoding="utf-8"
        )
        assert "kairos-ext:holidayTableSource a owl:AnnotationProperty" in vocabulary
        assert "sh:path kairos-ext:holidayTableSource ; sh:maxCount 1" in shapes


class TestNormalization:
    def test_the_seed_name_is_read(self):
        from kairos_ontology.core.projections.dbt.policy_normalize import _normalize_calendar

        spec = _normalize_calendar(_fact("seed: public_holidays "))
        assert spec.holiday_table_seed.value == "public_holidays"

    def test_no_table_when_not_authored(self):
        from kairos_ontology.core.projections.dbt.policy_normalize import _normalize_calendar

        assert _normalize_calendar(_fact(None)).holiday_table_seed is None

    @pytest.mark.parametrize("source", ["seed:Public-Holidays", "seed:", "public_holidays", "none"])
    def test_anything_but_a_seed_name_is_rejected(self, source):
        from kairos_ontology.core.projections.dbt.policy_normalize import (
            PolicyNormalizationError,
            _normalize_calendar,
        )

        with pytest.raises(PolicyNormalizationError) as error:
            _normalize_calendar(_fact(source))
        assert error.value.code == "calendar.invalid-holiday-table-source"
        assert "holidayTableSource" in str(error.value)

    def test_dim_date_stays_neutral(self):
        """The table is independent of holidaySource: no calendar code is required."""
        from kairos_ontology.core.projections.dbt.policy_normalize import _normalize_calendar

        spec = _normalize_calendar(_fact("seed:public_holidays"))
        assert spec.holiday_source.value == "none"
        assert spec.holiday_calendar_code is None


class TestDbtModel:
    @pytest.mark.parametrize(
        ("adapter", "text_type"), [("fabric", "varchar(2)"), ("databricks", "string")]
    )
    def test_the_model_reads_the_seed_and_types_every_column(self, adapter, text_type):
        from kairos_ontology.core.projections.dbt.gold_render import _dbt_holiday_table_sql

        sql = _dbt_holiday_table_sql(_calendar(), adapter)
        assert "schema='gold_shared'" in sql
        assert "from {{ ref('public_holidays') }}" in sql
        assert f"cast(upper(trim(country_code)) as {text_type}) as country_code" in sql
        assert "cast(holiday_date as date) as holiday_date" in sql
        for column in HOLIDAY_TABLE_COLUMN_NAMES:
            assert f" as {column}" in sql

    def test_its_tests_fail_the_build(self):
        from kairos_ontology.core.projections.dbt.gold_render import _holiday_table_model

        model = _holiday_table_model(_calendar())
        assert model["name"] == HOLIDAY_TABLE
        assert model["data_tests"] == [
            "kairos_holiday_table_unique",
            {
                "kairos_holiday_table_covers_calendar": {
                    "arguments": {"first_year": 2018, "last_year": 2030},
                }
            },
        ]
        assert "config" not in str(model["data_tests"])
        columns = {item["name"]: item["data_tests"] for item in model["columns"]}
        assert columns["country_code"] == ["not_null", "kairos_country_code_format"]
        assert all("not_null" in tests for tests in columns.values())

    def test_the_path_is_planned_only_with_a_table(self):
        from kairos_ontology.core.projections.dbt.gold_render import gold_dbt_artifact_paths

        physical = SimpleNamespace(
            dbt_schema_artifact_path="models/gold/x/_x.yml",
            exposures_artifact_path="models/gold/x/exposures.yml",
            tables=(),
        )
        with_table = gold_dbt_artifact_paths(
            SimpleNamespace(ontology_name="x", calendar=_calendar()), physical
        )
        without = gold_dbt_artifact_paths(
            SimpleNamespace(ontology_name="x", calendar=_calendar(seed="")), physical
        )
        assert f"models/gold/shared/{HOLIDAY_TABLE}.sql" in with_table
        assert f"models/gold/shared/{HOLIDAY_TABLE}.sql" not in without


class TestMacros:
    @staticmethod
    def _body(name: str) -> str:
        macro = (_REPO / "src/kairos_ontology/templates/dbt/macros/kairos_date_tests.sql").read_text(
            encoding="utf-8"
        )
        return macro.split(f"macro test_{name}(", 1)[1].split("endmacro")[0]

    def test_uniqueness_is_per_country_and_day(self):
        """Two countries may share a date; one country may not list it twice."""
        body = self._body("kairos_holiday_table_unique")
        assert "group by country_code, holiday_date" in body
        assert "having count(*) > 1" in body

    def test_coverage_is_every_country_in_every_calendar_year(self):
        body = self._body("kairos_holiday_table_covers_calendar")
        assert "range(first_year | int, (last_year | int) + 1)" in body
        assert "ref(" not in body
        assert "cross join calendar_years" in body
        assert "where covered.country_code is null" in body

    def test_the_code_format_branches_per_adapter(self):
        body = self._body("kairos_country_code_format")
        assert "rlike '^[A-Za-z]{2}$'" in body
        assert "len({{ column_name }}) <> 2" in body


class TestSemanticModel:
    @staticmethod
    def _tmdl() -> str:
        from kairos_ontology.core.projections.dbt.gold_render import _holiday_table_tmdl

        physical = SimpleNamespace(
            semantic_mode="directLake", adapter="databricks", catalog="", schema_name=""
        )
        return _holiday_table_tmdl(physical, None)

    def test_every_column_is_declared_and_never_summarized(self):
        tmdl = self._tmdl()
        assert tmdl.startswith(f"table {HOLIDAY_TABLE}")
        for column in HOLIDAY_TABLE_COLUMNS:
            assert f"\tcolumn {column.name}\n" in tmdl
        assert tmdl.count("summarizeBy: none") == len(HOLIDAY_TABLE_COLUMNS)
        assert "dataType: DateTime" in tmdl
        assert "partition" in tmdl

    def test_lineage_tags_are_distinct(self):
        tags = [line for line in self._tmdl().splitlines() if "lineageTag:" in line]
        assert len(tags) == len(set(tags)) == len(HOLIDAY_TABLE_COLUMNS) + 1

    def test_a_measure_may_depend_on_its_columns(self):
        from kairos_ontology.core.projections.dbt.gold_shape import _column_by_property

        dependency = f"{HOLIDAY_TABLE}.holiday_date"
        assert _column_by_property((), dependency, holiday_table=True) == (
            HOLIDAY_TABLE,
            "holiday_date",
        )
        assert _column_by_property((), dependency, holiday_table=False) is None


class TestCompile:
    @staticmethod
    def _contract(table_seed: str | None):
        calendar = SimpleNamespace(
            holiday_source=SimpleNamespace(value="none"),
            holiday_table_seed=None if table_seed is None else SimpleNamespace(value=table_seed),
        )
        return SimpleNamespace(policy=SimpleNamespace(gold=SimpleNamespace(calendar=calendar)))

    @staticmethod
    def _seed(hub: Path, header: str) -> Path:
        path = hub / "integration/transforms/dbt/seeds/hub-lists/public_holidays.csv"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{header}\nBE,2026-01-01,New Year's Day,decree\n", encoding="utf-8")
        return path

    def test_a_missing_seed_fails_the_compile(self, tmp_path):
        from kairos_ontology.core.compiler.kernel import _holiday_seed_diagnostics

        (diagnostic,) = _holiday_seed_diagnostics(
            self._contract("public_holidays"), tmp_path, "billing"
        )
        assert diagnostic.code == "calendar.missing-holiday-seed"
        assert "holidayTableSource" in diagnostic.message

    def test_a_seed_without_a_column_fails_the_compile(self, tmp_path):
        from kairos_ontology.core.compiler.kernel import _holiday_seed_diagnostics

        self._seed(tmp_path, "calendar_code,holiday_date,holiday_name,source")
        (diagnostic,) = _holiday_seed_diagnostics(
            self._contract("public_holidays"), tmp_path, "billing"
        )
        assert diagnostic.code == "calendar.holiday-table-seed-columns"
        assert "country_code" in diagnostic.message
        assert diagnostic.location.path.endswith("public_holidays.csv")

    def test_a_complete_seed_passes(self, tmp_path):
        from kairos_ontology.core.compiler.kernel import _holiday_seed_diagnostics

        self._seed(tmp_path, "country_code,holiday_date,holiday_name,source")
        assert _holiday_seed_diagnostics(
            self._contract("public_holidays"), tmp_path, "billing"
        ) == []

    def test_no_table_needs_no_seed(self, tmp_path):
        from kairos_ontology.core.compiler.kernel import _holiday_seed_diagnostics

        assert _holiday_seed_diagnostics(self._contract(None), tmp_path, "billing") == []


class TestSeedPublication:
    """A seed only the calendar reads is published with the plan, not left behind."""

    @staticmethod
    def _hub(tmp_path: Path) -> Path:
        extension = tmp_path / "model/extensions/billing-gold-ext.ttl"
        extension.parent.mkdir(parents=True)
        extension.write_text(
            "@prefix kairos-ext: <https://kairos.cnext.eu/ext#> .\n"
            "<urn:calendar> kairos-ext:holidaySource \"seed:be_holidays\" ;\n"
            "    kairos-ext:holidayTableSource \"seed:public_holidays\" .\n",
            encoding="utf-8",
        )
        seeds = tmp_path / "integration/transforms/dbt/seeds/hub-lists"
        seeds.mkdir(parents=True)
        (seeds / "public_holidays.csv").write_text("country_code\nBE\n", encoding="utf-8")
        (seeds / "public_holidays.yml").write_text("version: 2\n", encoding="utf-8")
        (seeds / "be_holidays.csv").write_text("calendar_code\nBE\n", encoding="utf-8")
        (seeds / "unrelated.csv").write_text("code\nX\n", encoding="utf-8")
        return tmp_path

    def test_both_holiday_sources_are_read_from_the_extension(self, tmp_path):
        from kairos_ontology.core.compiler.kernel import _calendar_seed_names

        hub = self._hub(tmp_path)
        names = _calendar_seed_names(hub / "model/extensions/billing-gold-ext.ttl")
        assert set(names) == {"be_holidays", "public_holidays"}

    def test_the_seeds_and_their_properties_are_planned(self, tmp_path):
        from kairos_ontology.core.compiler.kernel import (
            _calendar_seed_dependencies,
            _calendar_seed_files,
        )
        from kairos_ontology.core.compiler.scope import BuildScope, ProvenanceInput

        hub = self._hub(tmp_path)
        files = _calendar_seed_files(hub, hub / "model/extensions/billing-gold-ext.ttl")
        scope = BuildScope(
            domain="billing",
            hub_root=str(hub),
            api_version="kairos.eu/v5",
            adapter="fabric",
            namespace="https://example.test/",
            toolkit_version="0",
            inputs=tuple(
                ProvenanceInput(path.relative_to(hub).as_posix(), path.read_text(encoding="utf-8"))
                for path in files
            ),
        )
        planned = _calendar_seed_dependencies(scope, ())
        assert [(item.path, item.kind) for item in planned] == [
            ("seeds/hub-lists/be_holidays.csv", "seed"),
            ("seeds/hub-lists/public_holidays.csv", "seed"),
            ("seeds/hub-lists/public_holidays.yml", "seed_properties"),
        ]
        assert replace(planned[1]).model_name == "public_holidays"
        # A seed a binding's closure already publishes keeps that one entry.
        assert _calendar_seed_dependencies(scope, planned) == planned
