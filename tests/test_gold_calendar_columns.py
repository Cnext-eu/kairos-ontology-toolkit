# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Every surface that names a `dim_date` column agrees with one declaration (#747).

The calendar is synthesized at render time rather than shaped from a Silver model, so it
is not a `GoldTableSpec` and nothing walking `spec.tables` can see it. Its column list was
restated in seven places and they disagreed: the dbt model and the DDL built eleven
columns; the TMDL, the dbt `schema.yml`, the ERD, the measure-dependency allowlist and the
insight-coverage allowlist each knew about two.

The reported symptom was insight coverage calling every date-sliced insight unanswerable --
6 of 9 on one hub, because essentially every legacy report compares a period against a
prior period -- while naming a column the warehouse demonstrably had. But coverage was
*right* about Power BI: with two columns in the TMDL, `dim_date.month_number` really was
absent from the semantic model. The emitter was under-declaring the table, so widening the
checker alone would have made the insight brief lie in the other direction.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kairos_ontology.core.insights import Insight, check_coverage
from kairos_ontology.core.projections.dbt.calendar_columns import (
    CALENDAR_COLUMN_NAMES,
    CALENDAR_COLUMNS,
)
from kairos_ontology.core.projections.dbt.gold_shape import (
    CALENDAR_TABLE,
    _CALENDAR_COLUMNS,
)


def _calendar(*, approved: bool = True):
    from kairos_ontology.core.projections.dbt.gold_specs import GoldCalendarSpec

    return GoldCalendarSpec(
        resource_uri="https://example.test/ontology/party#Calendar",
        start_date="2020-01-01",
        end_date="2030-12-31",
        fiscal_year_start_month=1,
        week_pattern="iso-8601-monday",
        locale="en-BE",
        holiday_source="none-approved",
        time_zone="Europe/Brussels",
        period_closure="none",
        roles=(),
        approved=approved,
    )


class TestDeclaration:
    def test_the_column_the_reported_hub_asked_for_is_declared(self):
        """`month_number` is the one the reported insights named and could not resolve."""
        assert "month_number" in CALENDAR_COLUMN_NAMES

    def test_the_governance_columns_are_marked_as_such(self):
        """`week_pattern` and friends carry the profile's declared policy on every row
        rather than a property of the date, which a consumer may want to tell apart."""
        attributes = {item.name for item in CALENDAR_COLUMNS if item.is_date_attribute}
        assert "month_number" in attributes
        assert "week_pattern" not in attributes

    def test_exactly_one_column_is_the_key(self):
        assert [item.name for item in CALENDAR_COLUMNS if item.is_key] == ["date_key"]

    def test_names_are_unique(self):
        names = [item.name for item in CALENDAR_COLUMNS]
        assert len(names) == len(set(names))

    def test_weekday_name_and_year_month_are_declared(self):
        """A report asked for both (#1206); without them each report re-derived them."""
        assert {"weekday_name", "day_of_week", "year_month"} <= CALENDAR_COLUMN_NAMES

    def test_every_sort_column_is_a_declared_number(self):
        """`weekday_name` sorts by `day_of_week` as `month_name` by `month_number`; a sort
        column that is not declared, or not a number, would not sort the names in order."""
        by_name = {item.name: item for item in CALENDAR_COLUMNS}
        sorted_names = {item.name: item.sort_by for item in CALENDAR_COLUMNS if item.sort_by}
        assert sorted_names == {"month_name": "month_number", "weekday_name": "day_of_week"}
        for sort_by in sorted_names.values():
            assert by_name[sort_by].kind == "int32", sort_by


class TestEmittedSurfaces:
    """Each of these restated the column list and drifted from the dbt model and DDL."""

    def test_the_tmdl_declares_every_column(self):
        from kairos_ontology.core.projections.dbt.gold_render import _date_tmdl

        # directLake needs no connection object, which keeps this a unit test of the
        # column block rather than of partition rendering.
        physical = SimpleNamespace(
            semantic_mode="directLake", adapter="databricks", catalog="", schema_name=""
        )
        tmdl = _date_tmdl(_calendar(), physical, None)

        for column in CALENDAR_COLUMNS:
            assert f"column {column.name}" in tmdl, column.name
            assert f"sourceColumn: {column.name}" in tmdl, column.name
        assert "isKey" in tmdl

    def test_each_description_precedes_its_column_declaration(self):
        """A TMDL `///` description belongs *before* the object, at the object's indent,
        which is how `_table_tmdl` renders every other table. Emitted after
        `sourceColumn:` inside the column body it is not a description but an unparseable
        line: the TOM serializer rejected every calendar-bearing model ("Unexpected line
        type: Empty!") and Fabric could not load it. Substring checks passed regardless."""
        from kairos_ontology.core.projections.dbt.gold_render import _date_tmdl

        physical = SimpleNamespace(
            semantic_mode="directLake", adapter="databricks", catalog="", schema_name=""
        )
        lines = _date_tmdl(_calendar(), physical, None).splitlines()

        described = [index for index, line in enumerate(lines) if line.startswith("\t/// ")]
        assert len(described) == len(CALENDAR_COLUMNS)
        for index in described:
            assert lines[index + 1].startswith("\tcolumn "), lines[index : index + 2]
        assert not any(line.startswith("\t\t///") for line in lines)

    @pytest.mark.parametrize("adapter", ["databricks", "fabric-warehouse"])
    def test_the_dbt_model_selects_every_column(self, adapter):
        """The SQL is hand-built per adapter, so this keeps the generated *data* in step
        with everything else derived from the declaration."""
        from kairos_ontology.core.projections.dbt.gold_render import _dbt_calendar_sql

        sql = _dbt_calendar_sql(_calendar(), adapter)
        for column in CALENDAR_COLUMNS:
            assert f" as {column.name}" in sql, (adapter, column.name)

    def test_the_tmdl_sorts_weekday_name_by_day_of_week(self):
        from kairos_ontology.core.projections.dbt.gold_render import _date_tmdl

        physical = SimpleNamespace(
            semantic_mode="directLake", adapter="databricks", catalog="", schema_name=""
        )
        tmdl = _date_tmdl(_calendar(), physical, None)
        block = tmdl.split("\tcolumn weekday_name", 1)[1].split("\n\n", 1)[0]
        assert "sortByColumn: day_of_week" in block

    @pytest.mark.parametrize(
        ("adapter", "expected"),
        [
            # Spark's dayofweek is 1 = Sunday; shifted so Monday is 1, as ISO 8601 says.
            ("databricks", "((dayofweek(date_day) + 5) % 7) + 1 as day_of_week"),
            # T-SQL counts from 1900-01-01, a Monday, so @@DATEFIRST does not matter.
            (
                "fabric-warehouse",
                "(((datediff(day, cast('19000101' as date), date_day) % 7) + 7) % 7) + 1"
                " as day_of_week",
            ),
        ],
    )
    def test_day_of_week_is_iso_on_both_adapters(self, adapter, expected):
        from kairos_ontology.core.projections.dbt.gold_render import _dbt_calendar_sql

        sql = _dbt_calendar_sql(_calendar(), adapter)
        assert expected in sql
        assert "datepart(weekday" not in sql.lower()

    @pytest.mark.parametrize(
        ("adapter", "expected"),
        [
            ("databricks", "date_format(date_day, 'yyyy-MM') as year_month"),
            ("fabric-warehouse", "convert(varchar(7), date_day, 23) as year_month"),
        ],
    )
    def test_year_month_is_year_dash_month(self, adapter, expected):
        from kairos_ontology.core.projections.dbt.gold_render import _dbt_calendar_sql

        assert expected in _dbt_calendar_sql(_calendar(), adapter)


class TestMeasureDependencies:
    def test_the_allowlist_is_the_declaration(self):
        """It was `{date_key, full_date}`, so a measure depending on
        `dim_date.month_number` -- a column the dbt model and DDL both built -- did not
        resolve."""
        assert _CALENDAR_COLUMNS == CALENDAR_COLUMN_NAMES
        assert "month_number" in _CALENDAR_COLUMNS


class TestInsightCoverage:
    """The reported symptom, exercised through the real coverage check."""

    @staticmethod
    def _spec(*, approved: bool = True):
        # check_coverage reads only measures, tables and calendar.
        return SimpleNamespace(measures=(), tables=(), calendar=_calendar(approved=approved))

    @staticmethod
    def _insight(*dimensions: str) -> Insight:
        return Insight(
            id="monthly_customers",
            persona="analyst",
            question="How many customers per month?",
            kpi="Customer count",
            product="party",
            measures=(),
            dimensions=dimensions,
            status="confirmed",
        )

    def test_a_date_sliced_insight_is_covered(self):
        coverage = check_coverage((self._insight(f"{CALENDAR_TABLE}.month_number"),), self._spec())
        assert coverage[0].missing_dimensions == ()
        assert coverage[0].covered

    def test_every_declared_calendar_column_resolves(self):
        insight = self._insight(
            *(f"{CALENDAR_TABLE}.{name}" for name in sorted(CALENDAR_COLUMN_NAMES))
        )
        assert check_coverage((insight,), self._spec())[0].missing_dimensions == ()

    def test_a_column_the_calendar_does_not_have_is_still_reported(self):
        """Widening must not become accepting anything. `week` is the column the shipped
        docs used to reference and the calendar has never emitted."""
        coverage = check_coverage((self._insight(f"{CALENDAR_TABLE}.week"),), self._spec())
        assert coverage[0].missing_dimensions == (f"{CALENDAR_TABLE}.week",)

    def test_a_draft_calendar_grants_nothing(self):
        """The allowlist is gated on approval, and widening it must not change that."""
        coverage = check_coverage(
            (self._insight(f"{CALENDAR_TABLE}.month_number"),), self._spec(approved=False)
        )
        assert coverage[0].missing_dimensions == (f"{CALENDAR_TABLE}.month_number",)


class TestWeekNumber:
    """#833: `week_pattern` was echoed onto every row and nothing acted on it."""

    @staticmethod
    def _fact(week: str):
        from kairos_ontology.core.projections.dbt.policy_specs import (
            AuthoredValuesFact,
            CalendarFact,
        )

        uri = "https://example.test/ontology/party#Calendar"

        def value(*items: str) -> AuthoredValuesFact:
            return AuthoredValuesFact(uri, "urn:predicate", items)

        return CalendarFact(
            resource_uri=uri,
            start_date=value("2020-01-01"),
            end_date=value("2030-12-31"),
            fiscal_year_start_month=value("1"),
            week_pattern=value(week),
            locale=value("en-BE"),
            holiday_source=value("none-approved"),
            time_zone=value("Europe/Brussels"),
            period_closure=value("none"),
            role_playing_dates=value("orderDate"),
            approval_status=value("approved"),
        )

    @pytest.mark.parametrize("week", ["iso-8601", "iso-8601-monday"])
    def test_the_iso_patterns_are_accepted(self, week):
        from kairos_ontology.core.projections.dbt.policy_normalize import _normalize_calendar

        assert _normalize_calendar(self._fact(week)).week_pattern.value == week

    @pytest.mark.parametrize("week", ["us-sunday", "iso-8601-sunday", "ISO"])
    def test_a_pattern_the_calendar_does_not_implement_is_rejected(self, week):
        from kairos_ontology.core.projections.dbt.policy_normalize import (
            PolicyNormalizationError,
            _normalize_calendar,
        )

        with pytest.raises(PolicyNormalizationError) as excinfo:
            _normalize_calendar(self._fact(week))
        assert excinfo.value.code == "calendar.unsupported-week-pattern"

    def test_the_shacl_shape_enumerates_the_same_patterns(self):
        """Authoring-time validation and normalization must accept the same set."""
        from importlib import resources

        from kairos_ontology.core.projections.dbt.calendar_columns import ISO_WEEK_PATTERNS

        shapes = (
            resources.files("kairos_ontology.scaffold")
            .joinpath("kairos-ext-shapes.shacl.ttl")
            .read_text(encoding="utf-8")
        )
        enumerated = " ".join(f'"{item}"' for item in sorted(ISO_WEEK_PATTERNS))
        assert f"sh:in ( {enumerated} )" in shapes

    @pytest.mark.parametrize(
        ("adapter", "week_function"),
        [("databricks", "weekofyear(date_day)"), ("fabric-warehouse", "datepart(iso_week,")],
    )
    def test_the_week_number_is_iso_on_each_adapter(self, adapter, week_function):
        """T-SQL's plain `week` part counts from Jan 1 and is not ISO; Spark's
        weekofyear is."""
        from kairos_ontology.core.projections.dbt.gold_render import _dbt_calendar_sql

        sql = _dbt_calendar_sql(_calendar(), adapter)
        assert f"{week_function}" in sql
        assert "datepart(week," not in sql

    def test_the_week_start_does_not_depend_on_datefirst(self):
        from kairos_ontology.core.projections.dbt.gold_render import _dbt_calendar_sql

        sql = _dbt_calendar_sql(_calendar(), "fabric-warehouse")
        # datepart(weekday, ...) depends on @@DATEFIRST; datename(weekday, ...) for
        # weekday_name (#1206) only names the day, so it is allowed.
        assert "datepart(weekday" not in sql.lower()
        assert "cast('19000101' as date)" in sql

    def test_an_insight_slicing_by_week_resolves(self):
        spec = SimpleNamespace(measures=(), tables=(), calendar=_calendar())
        insight = TestInsightCoverage._insight(
            f"{CALENDAR_TABLE}.week_number", f"{CALENDAR_TABLE}.week_start_date"
        )
        assert check_coverage((insight,), spec)[0].missing_dimensions == ()


def _column_blocks(tmdl: str) -> dict[str, list[str]]:
    """Column name -> its property lines, from a rendered `dim_date` table."""
    blocks: dict[str, list[str]] = {}
    current = None
    for line in tmdl.splitlines():
        if line.startswith("\tcolumn "):
            current = line.removeprefix("\tcolumn ").strip()
            blocks[current] = []
        elif line.startswith("\t\t") and current is not None:
            blocks[current].append(line.strip())
        elif line.strip():
            # Any other object at table level (a description, the partition) ends it.
            current = None
    return blocks


def _rendered_date_table() -> str:
    from kairos_ontology.core.projections.dbt.gold_render import _date_tmdl

    physical = SimpleNamespace(
        semantic_mode="directLake", adapter="databricks", catalog="", schema_name=""
    )
    return _date_tmdl(_calendar(), physical, None)


class TestBestPracticeByDesign:
    """DD-238 / #979: dim_date renders the way `_table_tmdl` renders every other table."""

    def test_every_calendar_column_is_never_summarized(self):
        blocks = _column_blocks(_rendered_date_table())
        assert set(blocks) == CALENDAR_COLUMN_NAMES
        for name, properties in blocks.items():
            assert "summarizeBy: none" in properties, name

    def test_every_calendar_column_has_a_stable_distinct_lineage_tag(self):
        from kairos_ontology.core.projections.dbt.gold_render import _guid

        blocks = _column_blocks(_rendered_date_table())
        tags = {
            name: next(item for item in properties if item.startswith("lineageTag: "))
            for name, properties in blocks.items()
        }
        assert len(set(tags.values())) == len(tags)
        assert tags["month_number"] == f"lineageTag: {_guid('dim_date.month_number')}"
        assert _rendered_date_table() == _rendered_date_table()

    def test_month_name_sorts_by_month_number(self):
        blocks = _column_blocks(_rendered_date_table())
        assert "sortByColumn: month_number" in blocks["month_name"]
        sorted_columns = [name for name, props in blocks.items() if any("sortByColumn" in p for p in props)]
        assert sorted_columns == ["month_name", "weekday_name"]
        assert "sortByColumn: day_of_week" in blocks["weekday_name"]

    def test_the_key_is_the_datetime_column_the_relationships_join(self):
        from kairos_ontology.core.projections.dbt.gold_shape import CALENDAR_COLUMN

        blocks = _column_blocks(_rendered_date_table())
        keyed = [name for name, properties in blocks.items() if "isKey" in properties]
        assert keyed == ["full_date"] == [CALENDAR_COLUMN]
        assert "dataType: DateTime" in blocks["full_date"]
        assert "dataCategory: Time" in _rendered_date_table()

    def test_every_role_relationship_targets_the_key(self):
        from kairos_ontology.core.projections.dbt.gold_shape import _calendar_relationships
        from kairos_ontology.core.projections.dbt.gold_specs import GoldCalendarRoleSpec
        from dataclasses import replace

        calendar = replace(
            _calendar(),
            roles=(
                GoldCalendarRoleSpec("Ordered", "fact_order", "ordered_date"),
                GoldCalendarRoleSpec("Shipped", "fact_order", "shipped_date"),
            ),
        )
        keyed = next(item.name for item in CALENDAR_COLUMNS if item.marks_date_table)
        assert {item.target_column for item in _calendar_relationships(calendar)} == {keyed}

    def test_the_warehouse_key_is_unchanged(self):
        """Only the semantic model moves: the DDL, ERD and dbt tests still key on date_key."""
        assert [item.name for item in CALENDAR_COLUMNS if item.is_key] == ["date_key"]

    @pytest.mark.skipif(
        __import__("shutil").which("dotnet") is None, reason="dotnet SDK not installed"
    )
    def test_a_calendar_bearing_model_deserializes_in_tom(self):
        import tests.test_gold_projector as harness
        from kairos_ontology.core.projections.dbt.tmdl_validate import validate_tmdl_artifacts

        artifacts = harness._generate("invoice")
        assert any(path.endswith("/tables/dim_date.tmdl") for path in artifacts)
        results = validate_tmdl_artifacts(artifacts)
        assert results and all(item.status == "pass" for item in results), [
            item.message for item in results
        ]


class TestMonthStartAndIsoYear:
    """DD-268 §5: a date-typed month and the ISO year that pairs with the week number."""

    def test_both_are_declared(self):
        by_name = {item.name: item for item in CALENDAR_COLUMNS}
        assert by_name["month_start_date"].kind == "date"
        assert by_name["iso_year"].kind == "int32"

    @pytest.mark.parametrize("adapter", ["databricks", "fabric-warehouse"])
    def test_month_start_uses_dbts_cross_database_macro(self, adapter):
        from kairos_ontology.core.projections.dbt.gold_render import _dbt_calendar_sql

        sql = _dbt_calendar_sql(_calendar(), adapter)
        assert (
            "cast({{ dbt.date_trunc('month', 'date_day') }} as date) as month_start_date" in sql
        )

    @pytest.mark.parametrize(
        ("adapter", "expected"),
        [
            (
                "databricks",
                "year(date_add(cast(date_trunc('WEEK', date_day) as date), 3)) as iso_year",
            ),
            (
                "fabric-warehouse",
                "year(dateadd(day, 3 - (((datediff(day, cast('19000101' as date), date_day) "
                "% 7) + 7) % 7), date_day)) as iso_year",
            ),
        ],
    )
    def test_the_iso_year_is_the_year_of_the_weeks_thursday(self, adapter, expected):
        from kairos_ontology.core.projections.dbt.gold_render import _dbt_calendar_sql

        assert expected in _dbt_calendar_sql(_calendar(), adapter)

    def test_the_names_do_not_claim_the_calendar_locale(self):
        """The SQL ignores the locale; the description says what the names really are."""
        by_name = {item.name: item for item in CALENDAR_COLUMNS}
        for name in ("month_name", "weekday_name"):
            assert "calendar locale" not in by_name[name].description, name


class TestHierarchies:
    """DD-268 §5: Direct Lake creates no automatic date hierarchy."""

    def test_both_drill_paths_are_rendered_before_the_partition(self):
        tmdl = _rendered_date_table()
        calendar = tmdl.index("\thierarchy Calendar\n")
        iso = tmdl.index("\thierarchy 'ISO Week'\n")
        assert calendar < iso < tmdl.index("\tpartition ")

    def test_every_level_names_a_calendar_column(self):
        from kairos_ontology.core.projections.dbt.gold_render import CALENDAR_HIERARCHIES

        for _, levels in CALENDAR_HIERARCHIES:
            for _, column in levels:
                assert column in CALENDAR_COLUMN_NAMES, column

    def test_the_calendar_levels_drill_year_to_day(self):
        import re

        tmdl = _rendered_date_table()
        block = tmdl.split("\thierarchy Calendar\n", 1)[1].split("\thierarchy ", 1)[0]
        assert re.findall(r"column: (\w+)", block) == [
            "year_number",
            "quarter_number",
            "month_name",
            "day_of_month",
        ]


class TestKnownDates:
    """DD-268 §5: the calendar SQL is checked in the hub's build on dates it gets wrong."""

    def test_the_expected_values_are_the_iso_calendar(self):
        from kairos_ontology.core.projections.dbt.calendar_columns import known_date_rows

        rows = {row["full_date"]: row for row in known_date_rows()}
        # A December Monday in week 1 of the next ISO year.
        assert rows["2018-12-31"]["iso_year"] == 2019
        assert rows["2018-12-31"]["week_number"] == 1
        # A Sunday in week 53 of the previous ISO year.
        assert rows["2021-01-03"]["day_of_week"] == 7
        assert rows["2021-01-03"]["week_number"] == 53
        assert rows["2021-01-03"]["iso_year"] == 2020
        assert rows["2021-01-03"]["week_start_date"] == "2020-12-28"
        assert rows["2024-02-29"]["month_start_date"] == "2024-02-01"

    def test_every_compared_column_is_a_calendar_column(self):
        from kairos_ontology.core.projections.dbt.calendar_columns import KNOWN_DATE_COLUMNS

        assert set(KNOWN_DATE_COLUMNS) <= CALENDAR_COLUMN_NAMES

    def test_dim_date_carries_the_test_as_a_warning(self):
        """Read from the scenario hub's pinned emit, which the baseline test keeps current."""
        from pathlib import Path

        import yaml

        from kairos_ontology.core.projections.dbt.calendar_columns import known_date_rows

        path = (
            Path(__file__).parent
            / "scenarios"
            / "semantic-model-hub"
            / "expected"
            / "dbt"
            / "shared"
            / "_shared__gold_models.yml"
        )
        schema = yaml.safe_load(path.read_text(encoding="utf-8"))
        tests = schema["models"][0]["data_tests"]
        (test,) = [item for item in tests if "kairos_calendar_known_dates" in item]
        assert test == {
            "kairos_calendar_known_dates": {
                "arguments": {"expected": known_date_rows()},
                "config": {"severity": "warn"},
            }
        }
        # The scenario calendar reads a holiday seed, so the coverage test is there too.
        assert any("kairos_holiday_seed_covers_calendar" in item for item in tests)


class TestHolidaySource:
    """`holidaySource "seed:<name>"` fills `is_holiday` from a hub dbt seed."""

    @staticmethod
    def _fact(holiday: str, code: str | None = "BE"):
        from kairos_ontology.core.projections.dbt.policy_specs import (
            AuthoredValuesFact,
            CalendarFact,
        )

        uri = "https://example.test/ontology/party#Calendar"

        def value(*items: str) -> AuthoredValuesFact:
            return AuthoredValuesFact(uri, "urn:predicate", items)

        return CalendarFact(
            resource_uri=uri,
            start_date=value("2020-01-01"),
            end_date=value("2030-12-31"),
            fiscal_year_start_month=value("1"),
            week_pattern=value("iso-8601-monday"),
            locale=value("en-BE"),
            holiday_source=value(holiday),
            time_zone=value("Europe/Brussels"),
            period_closure=value("none"),
            role_playing_dates=value("orderDate"),
            approval_status=value("approved"),
            holiday_calendar_code=None if code is None else value(code),
        )

    @staticmethod
    def _sql(holiday: str, adapter: str) -> str:
        from dataclasses import replace

        from kairos_ontology.core.projections.dbt.gold_render import _dbt_calendar_sql

        calendar = replace(_calendar(), holiday_source=holiday, holiday_calendar_code="BE")
        return _dbt_calendar_sql(calendar, adapter)

    @pytest.mark.parametrize(
        ("source", "seed"),
        [
            ("seed:belgian_holidays", "belgian_holidays"),
            ("seed: holidays_be ", "holidays_be"),
            ("none-approved", None),
            ("external-approved", None),
        ],
    )
    def test_the_seed_name_is_read_from_the_source(self, source, seed):
        from kairos_ontology.core.projections.dbt.calendar_columns import holiday_seed_name

        assert holiday_seed_name(source) == seed

    @pytest.mark.parametrize("source", ["seed:", "seed:Holidays", "seed:1st", "seed:a b", "seed:x')"])
    def test_a_seed_name_dbt_cannot_ref_is_rejected_at_normalization(self, source):
        from kairos_ontology.core.projections.dbt.policy_normalize import (
            PolicyNormalizationError,
            _normalize_calendar,
        )

        with pytest.raises(PolicyNormalizationError) as excinfo:
            _normalize_calendar(self._fact(source))
        assert excinfo.value.code == "calendar.invalid-holiday-source"

    @pytest.mark.parametrize(
        ("source", "code", "error"),
        [
            ("seed:holidays", None, "calendar.missing-holiday-calendar-code"),
            ("none-approved", "BE", "calendar.holiday-calendar-code-without-seed"),
            ("seed:holidays", "BE'; drop", "calendar.invalid-holiday-calendar-code"),
            ("seed:holidays", "-BE", "calendar.invalid-holiday-calendar-code"),
        ],
    )
    def test_the_calendar_code_goes_with_a_seed_and_only_with_one(self, source, code, error):
        """DD-268 §6: the seed holds every locality's holidays; the code picks one."""
        from kairos_ontology.core.projections.dbt.policy_normalize import (
            PolicyNormalizationError,
            _normalize_calendar,
        )

        with pytest.raises(PolicyNormalizationError) as excinfo:
            _normalize_calendar(self._fact(source, code))
        assert excinfo.value.code == error

    def test_without_a_seed_no_code_is_needed(self):
        from kairos_ontology.core.projections.dbt.policy_normalize import _normalize_calendar

        assert _normalize_calendar(self._fact("none-approved", None)).holiday_calendar_code is None

    def test_a_seed_source_is_accepted_at_normalization(self):
        from kairos_ontology.core.projections.dbt.policy_normalize import _normalize_calendar

        spec = _normalize_calendar(self._fact("seed:belgian_holidays", "US-NY"))
        assert spec.holiday_source.value == "seed:belgian_holidays"
        assert spec.holiday_calendar_code.value == "US-NY"

    @pytest.mark.parametrize(
        ("adapter", "true_literal", "false_literal"),
        [
            ("fabric-warehouse", "cast(1 as bit)", "cast(0 as bit)"),
            ("databricks", "true", "false"),
        ],
    )
    def test_a_seed_source_marks_its_dates_and_no_other(self, adapter, true_literal, false_literal):
        sql = self._sql("seed:belgian_holidays", adapter)
        assert (
            f"case when holiday.holiday_date is not null then {true_literal} "
            f"else {false_literal} end as is_holiday"
        ) in sql
        assert "from {{ ref('belgian_holidays') }}" in sql
        # Only the profile's locality: the seed holds every locality's holidays.
        assert "    where calendar_code = 'BE'" in sql
        # Distinct dates, so a date listed twice cannot duplicate a calendar row.
        assert "select distinct cast(holiday_date as date) as holiday_date" in sql
        assert "left join (" in sql
        assert sql.index("from date_spine") < sql.index("left join (")

    @pytest.mark.parametrize("adapter", ["fabric-warehouse", "databricks"])
    def test_other_sources_keep_their_meaning_and_join_nothing(self, adapter):
        assert "as is_holiday" in self._sql("none-approved", adapter)
        assert "ref(" not in self._sql("none-approved", adapter)
        assert "cast(null as" in self._sql("external-approved", adapter)
        assert "ref(" not in self._sql("external-approved", adapter)


class TestHolidaySeedCoverage:
    """DD-268 §6: a seed that ends before the calendar does is reported in the build."""

    def test_a_seed_calendar_carries_the_coverage_test(self):
        from dataclasses import replace

        from kairos_ontology.core.projections.dbt.gold_render import _holiday_coverage_tests

        calendar = replace(
            _calendar(),
            holiday_source="seed:holidays",
            holiday_calendar_code="BE",
            end_date="2030-12-31",
        )
        assert _holiday_coverage_tests(calendar) == [
            {
                "kairos_holiday_seed_covers_calendar": {
                    "arguments": {
                        "seed": "holidays",
                        "calendar_code": "BE",
                        "last_year_start": "2030-01-01",
                    },
                    "config": {"severity": "warn"},
                }
            }
        ]

    def test_a_calendar_without_a_seed_has_none(self):
        from dataclasses import replace

        from kairos_ontology.core.projections.dbt.gold_render import _holiday_coverage_tests

        assert _holiday_coverage_tests(replace(_calendar(), holiday_source="none-approved")) == []

    def test_the_macro_filters_on_the_code_and_the_last_year(self):
        from pathlib import Path

        macro = (
            Path(__file__).resolve().parents[1]
            / "src/kairos_ontology/templates/dbt/macros/kairos_date_tests.sql"
        ).read_text(encoding="utf-8")
        body = macro.split("test_kairos_holiday_seed_covers_calendar", 1)[1].split("endmacro")[0]
        assert "from {{ ref(seed) }}" in body
        assert "where calendar_code = '{{ calendar_code }}'" in body
        assert "< cast('{{ last_year_start }}' as date)" in body
        assert "is null" in body


class TestHolidaySeedExists:
    """DD-268 §6: a holiday seed the hub does not have fails the compile, not the dbt build."""

    @staticmethod
    def _contract(source: str):
        from types import SimpleNamespace

        calendar = SimpleNamespace(holiday_source=SimpleNamespace(value=source))
        return SimpleNamespace(policy=SimpleNamespace(gold=SimpleNamespace(calendar=calendar)))

    @staticmethod
    def _seed(hub, relative: str) -> None:
        path = hub / "integration" / "transforms" / "dbt" / "seeds" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("calendar_code,holiday_date\nBE,2026-01-01\n", encoding="utf-8")

    def test_a_missing_seed_is_an_error_at_the_gold_extension(self, tmp_path):
        from kairos_ontology.core.compiler.kernel import _holiday_seed_diagnostics

        (diagnostic,) = _holiday_seed_diagnostics(
            self._contract("seed:public_holidays"), tmp_path, "billing"
        )
        assert diagnostic.code == "calendar.missing-holiday-seed"
        assert diagnostic.severity.value == "error"
        assert "public_holidays" in diagnostic.message
        assert diagnostic.location.path.endswith("billing-gold-ext.ttl")

    def test_a_seed_in_a_subfolder_is_found(self, tmp_path):
        from kairos_ontology.core.compiler.kernel import _holiday_seed_diagnostics

        self._seed(tmp_path, "reference/public_holidays.csv")
        assert _holiday_seed_diagnostics(
            self._contract("seed:public_holidays"), tmp_path, "billing"
        ) == []

    def test_two_seeds_of_one_name_are_not_a_seed(self, tmp_path):
        """dbt cannot tell them apart; the duplicate has its own lint error (#1145)."""
        from kairos_ontology.core.compiler.kernel import _holiday_seed_diagnostics

        self._seed(tmp_path, "a/public_holidays.csv")
        self._seed(tmp_path, "b/public_holidays.csv")
        (diagnostic,) = _holiday_seed_diagnostics(
            self._contract("seed:public_holidays"), tmp_path, "billing"
        )
        assert diagnostic.code == "calendar.missing-holiday-seed"

    @pytest.mark.parametrize("source", ["none-approved", "external-approved"])
    def test_other_sources_need_no_seed(self, tmp_path, source):
        from kairos_ontology.core.compiler.kernel import _holiday_seed_diagnostics

        assert _holiday_seed_diagnostics(self._contract(source), tmp_path, "billing") == []
