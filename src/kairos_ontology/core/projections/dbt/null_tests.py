# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Fewer generated dbt tests for the same guarantees (DD-271).

Two rules, both about cost, never about what is checked:

- A model's ``not_null`` column tests become one ``kairos_not_null_columns`` test, which
  checks every listed column in one query (``macros/kairos_null_tests.sql``).
- A Gold column that passes a Silver column through unchanged is not tested again for what
  the Silver model already tests, when the Gold model is a table rebuilt from that Silver
  model on every run.

Pure functions over test lists, shared by the Silver (Jinja) and Gold (YAML) renderers.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from ...dbt_contracts import NOT_NULL_COLUMNS_TEST

__all__ = [
    "NOT_NULL_COLUMNS_TEST",
    "combine_not_null_tests",
    "inherited",
    "silver_guarantees",
    "unique_scope",
]


def combine_not_null_tests(columns: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """Move each column's plain ``not_null`` test into one model-level test.

    *columns* are rendered column dictionaries, each with a ``name`` and a ``tests`` list;
    their plain ``not_null`` entries are removed in place. Returns the model-level test, or
    ``None`` when no column had one. A ``not_null`` with a ``config`` (a severity, a
    ``where``) keeps its own test: one query cannot apply a different config per column.
    """
    names: list[str] = []
    for column in columns:
        tests = list(column.get("tests") or ())
        if "not_null" not in tests:
            continue
        names.append(str(column["name"]))
        column["tests"] = [test for test in tests if test != "not_null"]
    if not names:
        return None
    return {NOT_NULL_COLUMNS_TEST: {"arguments": {"columns": names}}}


def unique_scope(tests: Sequence[object]) -> str | None:
    """Return the rows a ``unique`` test in *tests* covers.

    ``""`` for a plain ``unique`` (every row), the ``where`` text for one restricted by
    ``config.where`` (an SCD2 key is unique among current rows), and ``None`` when there is
    no ``unique`` test or it has a config other than ``where``.
    """
    for test in tests:
        if test == "unique":
            return ""
        if isinstance(test, Mapping) and "unique" in test:
            body = test["unique"]
            if not isinstance(body, Mapping) or set(body) != {"config"}:
                return None
            config = body["config"]
            if isinstance(config, Mapping) and set(config) == {"where"}:
                return str(config["where"])
            return None
    return None


def silver_guarantees(tests: Sequence[object]) -> frozenset[str]:
    """Return which of ``not_null`` and ``unique`` a Silver column's *tests* establish.

    ``unique`` is returned as ``unique`` for every row and as ``unique:<where>`` for a test
    restricted to the rows matching ``<where>``.
    """
    found: set[str] = set()
    if "not_null" in tests:
        found.add("not_null")
    scope = unique_scope(tests)
    if scope == "":
        found.add("unique")
    elif scope is not None:
        found.add(f"unique:{scope}")
    return frozenset(found)


def inherited(test: str, guarantees: frozenset[str], *, row_filter: str) -> bool:
    """Whether a Gold *test* on a passthrough column repeats a Silver guarantee.

    *row_filter* is the Gold model's own ``where`` on the Silver rows (``""`` for none).
    Selecting a subset of rows keeps a column non-null and keeps a unique column unique, so
    a guarantee over every Silver row covers any Gold filter. A ``unique`` restricted to
    some Silver rows covers the Gold model only when it keeps exactly those rows.
    """
    if test == "not_null":
        return "not_null" in guarantees
    if test == "unique":
        return "unique" in guarantees or (bool(row_filter) and f"unique:{row_filter}" in guarantees)
    return False
