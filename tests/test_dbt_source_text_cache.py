# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""The dbt SQL scanners remember each text once per process (#1221).

``compile --all`` scans the same model SQL through several consumers per domain. The
scanners are pure in their text, so the cache key is the text itself: an edited file is a
different key and can never be answered from a stale entry.
"""

from __future__ import annotations

import dataclasses

import pytest

from kairos_ontology.core.compiler import dbt_source
from kairos_ontology.core.compiler.dbt_source import (
    extract_refs,
    extract_sources,
    strip_sql_comments,
)

SCANNERS = (strip_sql_comments, extract_refs, extract_sources)

SQL = (
    "-- reads source('commented', 'out') in a comment\n"
    "select * from {{ source('erp', 'orders') }} o\n"
    "join {{ ref('stg_customers') }} c on c.id = o.customer_id\n"
)


@pytest.fixture(autouse=True)
def _fresh_caches():
    for scanner in SCANNERS:
        scanner.cache_clear()
    yield
    for scanner in SCANNERS:
        scanner.cache_clear()


def test_repeated_text_is_scanned_once():
    # Distinct string objects with equal content, as separate file reads produce.
    texts = ["".join(list(SQL)) for _ in range(5)]
    results = [extract_sources(text) for text in texts]
    assert all(result == results[0] for result in results)
    info = extract_sources.cache_info()
    assert (info.misses, info.hits) == (1, 4)


def test_cached_results_match_the_scan():
    sources = extract_sources(SQL)
    assert sources.pairs == frozenset({("erp", "orders"), ("commented", "out")})
    assert sources.unparsed == 0
    assert extract_refs(SQL) == frozenset({"stg_customers"})
    assert "commented" not in strip_sql_comments(SQL)
    # Second call answers from the cache with the same value.
    assert extract_sources(SQL) is sources


def test_edited_text_is_rescanned():
    before = extract_sources(SQL)
    edited = SQL.replace("'orders'", "'invoices'")
    after = extract_sources(edited)
    assert ("erp", "invoices") in after.pairs
    assert ("erp", "orders") not in after.pairs
    assert before.pairs != after.pairs
    assert extract_sources.cache_info().misses == 2


def test_cached_values_are_immutable():
    result = extract_sources(SQL)
    assert isinstance(result.pairs, frozenset)
    assert isinstance(extract_refs(SQL), frozenset)
    with pytest.raises(dataclasses.FrozenInstanceError):
        result.unparsed = 1  # type: ignore[misc]


def test_cache_is_bounded():
    for scanner in SCANNERS:
        assert scanner.cache_info().maxsize == dbt_source._SQL_TEXT_CACHE_SIZE
    for index in range(dbt_source._SQL_TEXT_CACHE_SIZE + 10):
        strip_sql_comments(f"select {index} -- note\n")
    assert strip_sql_comments.cache_info().currsize == dbt_source._SQL_TEXT_CACHE_SIZE


def test_unparsed_calls_still_fail_closed_from_cache():
    dynamic = "select * from {{ source(var('src'), 'orders') }}"
    assert extract_sources(dynamic).unparsed == 1
    assert extract_sources(dynamic).unparsed == 1
