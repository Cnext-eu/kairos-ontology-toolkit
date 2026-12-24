# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""The Year in View example of the dates guide compiles as printed (#1303).

Hubs copy it from the guide, so the text itself is compiled here, not a copy of it.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from kairos_ontology.core.projections.medallion_gold_projector import (
    generate_gold_from_compile_plan,
)
from tests.test_gold_parameters import _CALENDAR, _plan, _product_error, _table

_GUIDE = Path(__file__).parents[1] / "docs" / "guide" / "how-to" / "handle-dates-and-time.md"
_LINKS = (
    "  kairos-ext:measure party:AmountYoYPct ;\n"
    "  kairos-ext:calculationGroup party:YearInView ;\n"
    "  kairos-ext:calendarProfile party:PartyCalendar ;\n"
)
_ITEMS = ["Selected Year", "Previous Year", "Two Years Ago", "YoY Δ", "YoY %"]


def _example(marker: str) -> str:
    """The Turtle block after *marker*, with the test hub's names."""
    text = _GUIDE.read_text(encoding="utf-8")
    found = re.search(rf"<!-- {marker}:[^\n]*-->\n```turtle\n(.*?)```", text, re.DOTALL)
    assert found, f"the guide has no {marker} example"
    return (
        found.group(1)
        .replace("sales:TotalAmount", "party:CustomerCount")
        .replace("[Total Amount]", "[Customers]")
        .replace("sales:", "party:")
    )


def test_the_guides_group_and_measure_compile(tmp_path):
    body = _CALENDAR + _example("year-in-view-group") + _example("year-in-view-measure")
    plan = _plan(tmp_path, links=_LINKS, body=body)
    assert not plan.blocked, [item.render() for item in plan.diagnostics.items]
    artifacts = generate_gold_from_compile_plan(plan)
    group = next(
        text
        for path, text in artifacts.items()
        if path.endswith(".tmdl") and "calculationItem 'Selected Year'" in text
    )
    names = re.findall(r"^\s*calculationItem '?(.+?)'? =", group, re.MULTILINE)
    assert names == _ITEMS
    assert "'Year in View'[Year in View] = \"YoY %\"" in _table(artifacts, "dim_customer")


@pytest.mark.parametrize("item", _ITEMS)
def test_every_item_stops_at_the_as_of_date(item):
    """A year in progress compared with a whole one is the error the group exists to avoid."""
    block = _example("year-in-view-group").split(f'calculationItemName "{item}"')[1]
    expression = block.split('"""')[1]
    assert "KEEPFILTERS ( 'dim_date'[day_offset] <= 0 )" in expression
    assert "TODAY" not in expression


def test_a_misspelled_item_in_the_guides_measure_is_refused(tmp_path):
    measure = _example("year-in-view-measure").replace('\\"YoY %\\"', '\\"YoY pct\\"')
    error = _product_error(
        tmp_path, links=_LINKS, body=_CALENDAR + _example("year-in-view-group") + measure
    )
    assert error.code == "measure.unknown-calculation-item"
