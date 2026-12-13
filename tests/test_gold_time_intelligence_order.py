# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""DD-268 §5: Time Intelligence is applied first, gains PQ, and a fiscal year is flagged.

#1175: Time Intelligence had precedence 0, below every authored group, so an authored
date-basis group that replaced the calendar filter ran before it shifted the period, and
prior-period items returned the current one.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from types import SimpleNamespace

from kairos_ontology.core.projections.dbt.gold_render import (
    _time_intelligence_tmdl,
    time_intelligence_precedence,
)
from tests import semantic_baseline as baseline


def _groups(*precedences: int):
    return tuple(SimpleNamespace(precedence=value) for value in precedences)


class TestPrecedence:
    def test_it_is_one_above_the_highest_authored_group(self):
        assert time_intelligence_precedence(_groups(20, 5)) == 21

    def test_without_an_authored_group_it_keeps_the_default(self):
        assert time_intelligence_precedence(()) == 0

    def test_it_is_rendered_right_under_the_calculation_group(self):
        """Where `gold_assert._PRECEDENCE` reads it, so the collision check sees it."""
        tmdl = _time_intelligence_tmdl(None, 21)
        assert "\tcalculationGroup\n\t\tprecedence: 21\n\t\tcalculationItem Current" in tmdl

    def test_the_default_is_not_written(self):
        assert "precedence:" not in _time_intelligence_tmdl(None, 0)


class TestPriorQuarter:
    def test_pq_is_appended_after_every_existing_item(self):
        tmdl = _time_intelligence_tmdl(None)
        assert (
            "calculationItem PQ = CALCULATE(SELECTEDMEASURE(), "
            "DATEADD('dim_date'[full_date], -1, QUARTER))\n\t\t\tordinal: 11\n"
        ) in tmdl


def _hub_with_fiscal_year(tmp_path: Path, month: int) -> Path:
    source = tmp_path / "source"
    shutil.copytree(baseline.HUB, source, ignore=shutil.ignore_patterns("expected", ".kairos"))
    path = source / "model" / "extensions" / "billing-gold-ext.ttl"
    text = path.read_text(encoding="utf-8")
    old = "kairos-ext:fiscalYearStartMonth 1 ;"
    assert text.count(old) == 1
    path.write_bytes(text.replace(old, f"kairos-ext:fiscalYearStartMonth {month} ;").encode())
    return source


class TestEndToEnd:
    def test_the_scenario_applies_time_intelligence_before_its_date_basis(self, tmp_path):
        result = baseline.emit(tmp_path / "work")
        tmdl = result.files[
            "powerbi/invoicing/Invoicing.SemanticModel/definition/calculationGroups/"
            "time-intelligence.tmdl"
        ].decode("utf-8")
        assert "\t\tprecedence: " in tmdl

    def test_a_fiscal_year_outside_january_is_reported(self, tmp_path):
        result = baseline.emit(tmp_path / "work", hub=_hub_with_fiscal_year(tmp_path, 4))
        output = result.outputs["emit-gold invoicing --confirm-emit"]
        assert "calendar.fiscal-year-not-applied" in output
        assert "month 4" in output
