# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""As-of columns: a domain's Gold SQL computes days and buckets against the as-of date (DD-269).

The end-to-end output (dbt SQL, TMDL ``sortByColumn``, ``accepted_values``, DDL, a product
selecting only the label) is pinned by the ``semantic-model-hub`` baseline. These tests cover
the grammar, the checks and the SQL forms the scenario does not author.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kairos_ontology.core.projections.dbt.gold_shape import (
    _as_of_column_names,
    _as_of_columns,
    _check_as_of_tables,
)
from kairos_ontology.core.projections.dbt.gold_shape_checks import check_model_shape
from kairos_ontology.core.projections.dbt.gold_specs import GoldContractError
from kairos_ontology.core.projections.dbt.policy_common import PolicyNormalizationError
from kairos_ontology.core.projections.dbt.policy_normalize import _normalize_as_of_columns
from kairos_ontology.core.projections.dbt.policy_specs import (
    AsOfColumnFact,
    AuthoredValuesFact,
    CanonicalTypeKind,
    CanonicalTypeSpec,
    GoldTableRole,
)

_URI = "https://example.test/ontology/billing#"


def _v(*values: str, ordered: bool = False) -> AuthoredValuesFact:
    return AuthoredValuesFact("urn:resource", "urn:predicate", values, ordered=ordered)


def _days(name="days_past_due", **slots) -> AsOfColumnFact:
    defaults = {"direction": _v("since"), "date_column": _v("due_date")}
    defaults.update(slots)
    return AsOfColumnFact(
        resource_uri=f"{_URI}{name}",
        kind="days",
        table=_v("fact_invoice"),
        column_name=_v(name),
        **defaults,
    )


def _bucket(*ranges: str, name="ageing_bucket", **slots) -> AsOfColumnFact:
    defaults = {
        "days_column": _v("days_past_due"),
        "buckets": _v(*ranges, ordered=True),
        "empty_label": _v("Unknown"),
    }
    defaults.update(slots)
    return AsOfColumnFact(
        resource_uri=f"{_URI}{name}",
        kind="bucket",
        table=_v("fact_invoice"),
        column_name=_v(name),
        **defaults,
    )


_AGEING = ("Not Due=..0", "Overdue 1-30 Days=1..30", "Overdue 31+ Days=31..")


def _code(facts) -> str:
    with pytest.raises(PolicyNormalizationError) as excinfo:
        _normalize_as_of_columns(tuple(facts))
    return excinfo.value.code


class TestNormalization:
    def test_days_and_bucket_are_read(self):
        # Sorted by table and name, whatever the authored order.
        bucket, days = _normalize_as_of_columns((_days(), _bucket(*_AGEING)))
        assert (bucket.name, days.name) == ("ageing_bucket", "days_past_due")
        assert days.direction == "since" and days.date_column == "due_date"
        assert [(item.label, item.low, item.high) for item in bucket.buckets] == [
            ("Not Due", None, 0),
            ("Overdue 1-30 Days", 1, 30),
            ("Overdue 31+ Days", 31, None),
        ]
        assert bucket.empty_label == "Unknown"

    def test_one_open_range_covers_every_day(self):
        bucket, _ = _normalize_as_of_columns((_days(), _bucket("Any=..")))
        assert bucket.buckets[0].low is None and bucket.buckets[0].high is None

    def test_the_authored_order_is_kept_not_the_numeric_one(self):
        ranges = ("Overdue=1..", "Not Due=..0")
        bucket, _ = _normalize_as_of_columns((_days(), _bucket(*ranges)))
        assert [item.label for item in bucket.buckets] == ["Overdue", "Not Due"]

    def test_a_condition_is_read(self):
        fact = _days(condition_column=_v("status_code"), condition_values=_v("WRK", " HLD "))
        (days,) = _normalize_as_of_columns((fact,))
        assert days.condition_column == "status_code"
        assert days.condition_values == ("HLD", "WRK")

    @pytest.mark.parametrize(
        ("fact", "code"),
        [
            (_days(direction=_v("ago")), "gold.invalid-as-of-direction"),
            (_days(name="Days Past"), "gold.invalid-as-of-column-name"),
            (_days(condition_column=_v("status_code")), "gold.as-of-condition-incomplete"),
            (_days(condition_values=_v("WRK")), "gold.as-of-condition-incomplete"),
            # #1278: blank values are dropped, which used to leave `in ()` for dbt to refuse.
            (
                _days(condition_column=_v("status_code"), condition_values=_v(" ", "")),
                "gold.as-of-condition-incomplete",
            ),
            (_days(empty_label=_v("Unknown")), "gold.as-of-slot-mismatch"),
        ],
    )
    def test_a_days_column_is_refused(self, fact, code):
        assert _code((fact,)) == code

    @pytest.mark.parametrize(
        ("ranges", "code"),
        [
            (("Not Due=..0", "Overdue=2.."), "gold.as-of-buckets-incomplete"),  # day 1 missing
            (("Not Due=..0", "Overdue=0.."), "gold.as-of-buckets-incomplete"),  # day 0 twice
            (("Late=1..",), "gold.as-of-buckets-incomplete"),  # nothing below 1
            (("Early=..0",), "gold.as-of-buckets-incomplete"),  # nothing above 0
            (("Not Due=..0", "Overdue"), "gold.invalid-as-of-bucket"),
            (("Not Due=..0", "Overdue=1..x"), "gold.invalid-as-of-bucket"),
            (("Not Due=..0", "Mid=30..1", "Late=31.."), "gold.invalid-as-of-bucket"),
            (("Due=..0", "Due=1.."), "gold.invalid-as-of-bucket"),
            (("Unknown=..0", "Late=1.."), "gold.invalid-as-of-bucket"),  # the empty label
        ],
    )
    def test_ranges_are_refused(self, ranges, code):
        assert _code((_days(), _bucket(*ranges))) == code

    def test_ranges_must_keep_their_order(self):
        fact = _bucket(buckets=_v(*_AGEING, ordered=False))
        assert _code((_days(), fact)) == "gold.as-of-bucket-unordered"

    def test_a_bucket_reads_a_days_column_of_its_table(self):
        assert _code((_bucket(*_AGEING),)) == "gold.as-of-bucket-without-days"
        other = _bucket(*_AGEING, days_column=_v("ageing_bucket"))
        assert _code((_days(), other)) == "gold.as-of-bucket-without-days"

    def test_a_name_is_used_once_per_table(self):
        assert _code((_days(), _days())) == "gold.duplicate-as-of-column"


def _column(name, kind):
    return SimpleNamespace(name=name, canonical_type=CanonicalTypeSpec(kind))


def _context(specs, *, incremental="", calendar=True, columns=None):
    policy = SimpleNamespace(
        gold=SimpleNamespace(
            as_of_columns=specs,
            calendar=(
                SimpleNamespace(time_zone=SimpleNamespace(value="Europe/Brussels"))
                if calendar
                else None
            ),
        )
    )
    authored = SimpleNamespace(
        table_name=SimpleNamespace(value="fact_invoice"), incremental_policy_ref=incremental
    )
    model = SimpleNamespace(
        identity=SimpleNamespace(model_name="invoice"),
        columns=columns
        or (
            _column("invoice_id", CanonicalTypeKind.STRING),
            _column("due_date", CanonicalTypeKind.DATE),
            _column("issued_at", CanonicalTypeKind.TIMESTAMP),
            _column("status_code", CanonicalTypeKind.STRING),
            _column("amount", CanonicalTypeKind.DECIMAL),
        ),
    )
    return policy, authored, model


def _shape(facts, *, excluded=frozenset(), hidden=frozenset(), **context):
    policy, authored, model = _context(_normalize_as_of_columns(tuple(facts)), **context)
    return _as_of_columns(
        policy, authored, model, (), "urn:table", excluded=excluded, hidden=hidden
    )


def _shape_code(facts, **context) -> str:
    with pytest.raises(GoldContractError) as excinfo:
        _shape(facts, **context)
    return excinfo.value.code


class TestShaping:
    def test_since_counts_from_the_date_to_the_as_of_date(self):
        (days,) = _shape((_days(),))
        assert days.expression == (
            "cast({{ dbt.datediff('cast(due_date as date)', "
            "kairos_as_of_date('Europe/Brussels'), 'day') }} as {{ dbt.type_bigint() }})"
        )
        assert days.canonical_type.kind is CanonicalTypeKind.INT64 and days.nullable
        assert days.provenance == ("derived:as-of:due_date", "rule:DD-269")

    def test_until_counts_the_other_way(self):
        (days,) = _shape((_days(direction=_v("until")),))
        assert days.expression.startswith(
            "cast({{ dbt.datediff(kairos_as_of_date('Europe/Brussels'), 'cast(due_date as date)'"
        )

    def test_a_timestamp_counts_by_its_day(self):
        (days,) = _shape((_days(date_column=_v("issued_at")),))
        assert "'cast(issued_at as date)'" in days.expression

    def test_a_condition_limits_the_rows(self):
        fact = _days(condition_column=_v("status_code"), condition_values=_v("WRK", "O'K"))
        (days,) = _shape((fact,))
        assert days.expression.startswith("case when status_code in ('O''K', 'WRK') then cast({{")
        assert days.expression.endswith("}}) end")

    def test_a_bucket_has_a_hidden_order_column_it_sorts_by(self):
        _, label, order = _shape((_days(), _bucket(*_AGEING)))
        assert label.sort_by == "ageing_bucket_order" and not label.hidden
        assert label.accepted_values == (
            "Not Due",
            "Overdue 1-30 Days",
            "Overdue 31+ Days",
            "Unknown",
        )
        assert label.canonical_type.length == len("Overdue 1-30 Days") and not label.nullable
        assert order.name == "ageing_bucket_order" and order.hidden
        assert "between 1 and 30 then 'Overdue 1-30 Days'" in label.expression
        assert "is null then 'Unknown'" in label.expression
        assert "between 1 and 30 then 2" in order.expression
        assert "is null then 4" in order.expression

    def test_no_authored_column_adds_nothing(self):
        assert _shape(()) == ()

    def test_the_condition_column_is_spelled_as_silver_spells_it(self):
        # #1278: matched case-insensitively, so the author's spelling must not reach SQL.
        fact = _days(condition_column=_v("Status_Code"), condition_values=_v("WRK"))
        (days,) = _shape((fact,))
        assert days.expression.startswith("case when status_code in ('WRK') then")

    def test_a_bucket_label_is_sized_in_utf8_bytes(self):
        # #1278: Fabric's UTF-8 collation counts VARCHAR(n) in bytes, not characters.
        _, label, _ = _shape((_days(), _bucket("Non échu=..0", "Échu=1..")))
        assert label.canonical_type.length == len("Non échu".encode("utf-8")) == 9

    def test_a_timestamp_days_column_records_the_stored_day_it_counts_from(self):
        (from_timestamp,) = _shape((_days(date_column=_v("issued_at")),))
        (from_date,) = _shape((_days(),))
        assert from_timestamp.stored_day_of == "issued_at"
        assert from_date.stored_day_of == ""


class TestHideAndExclude:
    """#1278: an as-of column is a Gold column, so goldHideColumn and goldExcludeColumn
    apply to it like to the Silver model's own."""

    def test_a_hidden_days_column_and_label_are_hidden(self):
        days, label, order = _shape(
            (_days(), _bucket(*_AGEING)), hidden=frozenset({"days_past_due", "ageing_bucket"})
        )
        assert days.hidden and label.hidden and order.hidden

    def test_an_excluded_days_column_still_feeds_its_bucket(self):
        label, order = _shape((_days(), _bucket(*_AGEING)), excluded=frozenset({"days_past_due"}))
        assert (label.name, order.name) == ("ageing_bucket", "ageing_bucket_order")
        assert "dbt.datediff('cast(due_date as date)'" in label.expression

    def test_an_excluded_bucket_takes_its_order_column_with_it(self):
        (days,) = _shape((_days(), _bucket(*_AGEING)), excluded=frozenset({"ageing_bucket"}))
        assert days.name == "days_past_due"

    def test_the_names_an_author_may_exclude_or_hide(self):
        policy, _, _ = _context(_normalize_as_of_columns((_days(), _bucket(*_AGEING))))
        excludable, hideable = _as_of_column_names(policy, "FACT_INVOICE")
        assert excludable == {"days_past_due", "ageing_bucket"}
        # The order column goes with its label; excluding it alone would break the sort.
        assert hideable == excludable | {"ageing_bucket_order"}
        assert _as_of_column_names(policy, "fact_payment") == (frozenset(), frozenset())


def _product_table(*columns):
    return SimpleNamespace(
        name="fact_invoice",
        role=GoldTableRole.FACT,
        resource_uri="urn:fact_invoice",
        source_model="fact_invoice",
        fact_type=None,
        bridge_weight_column="",
        bridge_cardinality=None,
        bridge_allocation="",
        columns=columns,
    )


class TestStoredDayWarning:
    """#1278: an as-of days column on a timestamp warns like a calendar role does."""

    def _findings(self, time_zone):
        (days,) = _shape((_days(date_column=_v("issued_at")),))
        return check_model_shape((_product_table(days),), (), (), calendar_time_zone=time_zone)

    def test_a_calendar_outside_utc_warns(self):
        (finding,) = [
            item
            for item in self._findings("Europe/Brussels")
            if item.code == "calendar.timestamp-day-is-stored-day"
        ]
        assert "fact_invoice.days_past_due" in finding.message
        assert "issued_at" in finding.message
        assert "on table fact_invoice" in finding.message

    def test_a_utc_calendar_does_not(self):
        assert not [
            item
            for item in self._findings("UTC")
            if item.code == "calendar.timestamp-day-is-stored-day"
        ]

    @pytest.mark.parametrize(
        ("facts", "context", "code"),
        [
            ((_days(),), {"incremental": "urn:policy"}, "gold.as-of-column-on-incremental-table"),
            ((_days(),), {"calendar": False}, "gold.as-of-column-needs-calendar"),
            ((_days(date_column=_v("nowhere")),), {}, "gold.as-of-source-column"),
            ((_days(date_column=_v("amount")),), {}, "gold.as-of-source-column"),
            (
                (_days(condition_column=_v("amount"), condition_values=_v("1")),),
                {},
                "gold.as-of-source-column",
            ),
            ((_days(name="amount"),), {}, "gold.as-of-column-collision"),
            (
                (_days(name="ageing_bucket_order"), _days(), _bucket(*_AGEING)),
                {},
                "gold.as-of-column-collision",
            ),
        ],
    )
    def test_the_table_refuses(self, facts, context, code):
        assert _shape_code(facts, **context) == code

    def test_an_unknown_table_is_refused(self):
        policy, _, _ = _context(_normalize_as_of_columns((_days(),)))
        _check_as_of_tables(policy, {"fact_invoice"})
        with pytest.raises(GoldContractError) as excinfo:
            _check_as_of_tables(policy, {"fact_payment"})
        assert excinfo.value.code == "gold.as-of-unknown-table"


def test_the_terms_stay_out_of_a_product_file():
    """Data terms (DD-266): a product file that authors them is refused, like a calendar."""
    from kairos_ontology.core.projections.dbt.policy_bind import DATA_CLASSES, DATA_PREDICATES
    from kairos_ontology.core.projections.dbt.policy_rdf import EXT

    assert {EXT.AsOfDays, EXT.AsOfBucket} <= set(DATA_CLASSES)
    assert {EXT.asOfTable, EXT.asOfBucket, EXT.asOfDateColumn} <= set(DATA_PREDICATES)


def test_the_vocabulary_declares_every_term():
    from importlib import resources

    from rdflib import Graph, URIRef

    text = (
        resources.files("kairos_ontology.scaffold")
        .joinpath("kairos-ext.ttl")
        .read_text(encoding="utf-8")
    )
    graph = Graph().parse(data=text, format="turtle")
    ext = "https://kairos.cnext.eu/ext#"
    for term in (
        "AsOfDays",
        "AsOfBucket",
        "asOfTable",
        "asOfColumnName",
        "asOfDirection",
        "asOfDateColumn",
        "asOfConditionColumn",
        "asOfConditionValue",
        "asOfDaysColumn",
        "asOfBucket",
        "asOfEmptyLabel",
    ):
        assert (URIRef(ext + term), None, None) in graph, term
