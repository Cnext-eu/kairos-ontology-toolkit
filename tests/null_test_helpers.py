# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Read which columns an emitted dbt model checks for nulls (DD-271).

The generated YAML checks them with one model-level ``kairos_not_null_columns`` test, and a
column keeps a ``not_null`` of its own only when that test has a config. A test asserting
"this column is not null" should not care which of the two forms the emitter chose.
"""

from __future__ import annotations

from typing import Any

NOT_NULL_COLUMNS_TEST = "kairos_not_null_columns"


def combined_not_null_columns(model: dict[str, Any]) -> list[str]:
    """Return the columns of *model*'s ``kairos_not_null_columns`` test, in order."""
    found: list[str] = []
    for test in model.get("data_tests") or ():
        if isinstance(test, dict) and NOT_NULL_COLUMNS_TEST in test:
            found.extend(test[NOT_NULL_COLUMNS_TEST]["arguments"]["columns"])
    return found


def checked_not_null(model: dict[str, Any]) -> set[str]:
    """Return every column of *model* that the emitted tests check for nulls."""
    checked = set(combined_not_null_columns(model))
    for column in model.get("columns") or ():
        for test in column.get("tests") or ():
            if test == "not_null" or (isinstance(test, dict) and "not_null" in test):
                checked.add(column["name"])
    return checked
