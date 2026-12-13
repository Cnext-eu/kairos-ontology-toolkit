# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""DD-268 §4: one as-of date per build, `dim_date.day_offset`, and no clock reads.

Each authored model used to read the clock when it ran, in the warehouse's zone, so a build
that crossed midnight disagreed with itself and no report could show which day its figures
were as of.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kairos_ontology.core.dbt_contract_lint import _clock_read_findings
from kairos_ontology.core.projections.dbt.calendar_columns import CALENDAR_COLUMN_NAMES
from kairos_ontology.core.projections.dbt.gold_render import _dbt_calendar_sql
from kairos_ontology.core.projections.dbt.policy_normalize import _is_time_zone
from tests.test_gold_calendar_columns import _calendar

_MACRO = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "kairos_ontology"
    / "templates"
    / "dbt"
    / "macros"
    / "kairos_as_of_date.sql"
)


class TestMacro:
    def test_it_converts_the_runs_start_in_jinja(self):
        text = _MACRO.read_text(encoding="utf-8")
        assert "{% macro kairos_as_of_date(time_zone='UTC') -%}" in text
        assert "run_started_at" in text
        assert "modules.pytz.timezone(time_zone)" in text
        assert "cast('{{ local.strftime(\"%Y-%m-%d\") }}' as date)" in text

    def test_it_renders_the_day_in_the_zone(self):
        """Render the macro the way dbt would, with a start time just after midnight UTC
        that is still the previous day in New York.

        dbt exposes `modules.pytz`; the toolkit does not depend on pytz, so `zoneinfo` stands
        in for the two names the macro uses."""
        import datetime as datetime_module
        from datetime import datetime, timezone
        from types import SimpleNamespace
        from zoneinfo import ZoneInfo

        import jinja2

        modules = SimpleNamespace(
            pytz=SimpleNamespace(timezone=ZoneInfo, utc=timezone.utc),
            datetime=datetime_module,
        )
        source = _MACRO.read_text(encoding="utf-8")
        module = (
            jinja2.Environment()
            .from_string(source)
            .make_module(
                {
                    "run_started_at": datetime(2026, 12, 13, 0, 30, tzinfo=timezone.utc),
                    "modules": modules,
                }
            )
        )
        assert str(module.kairos_as_of_date("UTC")).strip() == "cast('2026-12-13' as date)"
        assert (
            str(module.kairos_as_of_date("America/New_York")).strip()
            == "cast('2026-12-12' as date)"
        )


class TestDayOffset:
    def test_it_is_a_calendar_column(self):
        assert "day_offset" in CALENDAR_COLUMN_NAMES

    @pytest.mark.parametrize("adapter", ["databricks", "fabric-warehouse"])
    def test_it_uses_dbts_datediff_from_the_as_of_date(self, adapter):
        sql = _dbt_calendar_sql(_calendar(), adapter)
        assert (
            "{{ dbt.datediff(kairos_as_of_date('Europe/Brussels'), 'date_day', 'day') }}"
            " as day_offset," in sql
        )


class TestTimeZone:
    @pytest.mark.parametrize("name", ["UTC", "Europe/Brussels", "America/New_York"])
    def test_an_iana_name_is_accepted(self, name):
        assert _is_time_zone(name)

    @pytest.mark.parametrize(
        "name", ["", "Europe/Brusels", "W. Europe Standard Time", " UTC", "../etc/passwd"]
    )
    def test_anything_else_is_rejected(self, name):
        assert not _is_time_zone(name)


class TestNoTimeZoneDatabase:
    """Found when a development environment lost ``tzdata``: every zone, valid or not, was
    refused with a message calling 'Europe/Brussels' not an IANA name."""

    def test_a_machine_without_a_database_accepts_the_name(self, monkeypatch):
        import zoneinfo

        def missing(name):
            raise zoneinfo.ZoneInfoNotFoundError(name)

        monkeypatch.setattr(zoneinfo, "ZoneInfo", missing)
        monkeypatch.setattr(zoneinfo, "available_timezones", lambda: set())
        assert _is_time_zone("Europe/Brussels")

    def test_with_a_database_a_misspelt_zone_is_still_refused(self, monkeypatch):
        import zoneinfo

        def missing(name):
            raise zoneinfo.ZoneInfoNotFoundError(name)

        monkeypatch.setattr(zoneinfo, "ZoneInfo", missing)
        monkeypatch.setattr(zoneinfo, "available_timezones", lambda: {"UTC"})
        assert not _is_time_zone("Europe/Brusels")


def _model(tmp_path: Path, name: str, sql: str) -> Path:
    models = tmp_path / "integration" / "transforms" / "dbt" / "models"
    models.mkdir(parents=True, exist_ok=True)
    (models / f"{name}.sql").write_text(sql, encoding="utf-8")
    return tmp_path / "integration" / "transforms" / "dbt"


class TestClockReadLint:
    @pytest.mark.parametrize(
        "expression",
        [
            "getdate()",
            "GETUTCDATE()",
            "sysdatetime()",
            "current_date",
            "CURRENT_TIMESTAMP",
            "now()",
            "{{ kairos_current_date() }}",
        ],
    )
    def test_a_clock_read_in_any_authored_model_warns(self, tmp_path, expression):
        transforms = _model(
            tmp_path,
            "int_tms__shipment",
            f"select datediff(day, eta, {expression}) as days_late from {{{{ ref('stg') }}}}",
        )
        (finding,) = _clock_read_findings(transforms, tmp_path)
        assert finding.code == "dbt-contract.clock-read"
        assert finding.severity == "warning"
        assert finding.model == "int_tms__shipment"
        assert "kairos_as_of_date" in finding.message
        assert "day_offset" in finding.message

    def test_a_clock_read_in_a_comment_does_not(self, tmp_path):
        transforms = _model(
            tmp_path,
            "int_tms__shipment",
            "-- never use getdate() here\n{# nor current_date #}\nselect 1 as x",
        )
        assert _clock_read_findings(transforms, tmp_path) == []

    def test_the_as_of_macro_does_not(self, tmp_path):
        transforms = _model(
            tmp_path,
            "int_tms__shipment",
            "select {{ kairos_as_of_date('UTC') }} as as_of, created_date from x",
        )
        assert _clock_read_findings(transforms, tmp_path) == []

    def test_one_finding_names_every_spelling(self, tmp_path):
        transforms = _model(tmp_path, "m", "select getdate() as a, current_date as b, getdate()")
        (finding,) = _clock_read_findings(transforms, tmp_path)
        assert "(current_date, getdate)" in finding.message
