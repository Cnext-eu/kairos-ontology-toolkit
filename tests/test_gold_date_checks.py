# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""DD-268 §3: role dates are checked as dbt tests on the hub's own data.

- every business date or timestamp column of a domain Gold table gets the generic
  `kairos_date_in_engine_range` test (an error);
- each calendar role of a product gets two singular tests, written by the product step:
  values outside the calendar range and too many rows without a date (warnings).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kairos_ontology.core.hub_utils import publish_root
from kairos_ontology.core.projections.dbt.gold_date_checks import (
    DATE_CHECKS_DIR,
    MISSING_THRESHOLD_PERCENT,
    date_check_tests,
    product_of,
)
from kairos_ontology.core.projections.dbt.gold_specs import (
    GoldCalendarRoleSpec,
    GoldCalendarSpec,
)
from tests import semantic_baseline as baseline

_MACROS = (
    Path(__file__).resolve().parents[1] / "src" / "kairos_ontology" / "templates" / "dbt" / "macros"
)


def _calendar(*roles: GoldCalendarRoleSpec, approved: bool = True) -> GoldCalendarSpec:
    return GoldCalendarSpec(
        resource_uri="urn:calendar",
        start_date="2020-01-01",
        end_date="2030-12-31",
        fiscal_year_start_month=1,
        week_pattern="iso",
        locale="en-GB",
        holiday_source="none",
        time_zone="UTC",
        period_closure="none",
        roles=roles,
        approved=approved,
    )


_INVOICE = GoldCalendarRoleSpec("InvoiceDate", "fact_invoice", "invoice_date")
_POSTED = GoldCalendarRoleSpec(
    "PostedDate", "fact_payment", "posted_at_date", authored_column="posted_at"
)


class TestProductTests:
    def test_each_role_gets_a_range_and_a_missing_test(self):
        files = date_check_tests("invoicing", _calendar(_INVOICE, _POSTED))
        assert sorted(files) == [
            f"{DATE_CHECKS_DIR}/invoicing/invoicing__invoicedate__date_in_calendar.sql",
            f"{DATE_CHECKS_DIR}/invoicing/invoicing__invoicedate__date_missing.sql",
            f"{DATE_CHECKS_DIR}/invoicing/invoicing__posteddate__date_in_calendar.sql",
            f"{DATE_CHECKS_DIR}/invoicing/invoicing__posteddate__date_missing.sql",
        ]

    def test_the_range_test_uses_the_calendar_bounds_and_warns(self):
        sql = date_check_tests("invoicing", _calendar(_INVOICE))[
            f"{DATE_CHECKS_DIR}/invoicing/invoicing__invoicedate__date_in_calendar.sql"
        ]
        assert sql.startswith("{{ config(severity='warn'")
        assert "calendar.role-date-outside-calendar" in sql
        assert "from {{ ref('fact_invoice') }}" in sql
        assert "where invoice_date < cast('2020-01-01' as date)" in sql
        assert "or invoice_date > cast('2030-12-31' as date)" in sql

    def test_the_missing_test_uses_the_threshold(self):
        sql = date_check_tests("invoicing", _calendar(_INVOICE))[
            f"{DATE_CHECKS_DIR}/invoicing/invoicing__invoicedate__date_missing.sql"
        ]
        assert "calendar.role-date-missing" in sql
        assert "sum(case when invoice_date is null then 1 else 0 end)" in sql
        assert f"where missing_rows * 100 > total_rows * {MISSING_THRESHOLD_PERCENT}" in sql

    def test_a_timestamp_role_is_checked_on_its_date_key(self):
        sql = date_check_tests("invoicing", _calendar(_POSTED))[
            f"{DATE_CHECKS_DIR}/invoicing/invoicing__posteddate__date_in_calendar.sql"
        ]
        assert "where posted_at_date < cast(" in sql
        assert "fact_payment.posted_at_date" in sql

    @pytest.mark.parametrize("calendar", [None, _calendar(_INVOICE, approved=False)])
    def test_no_approved_calendar_means_no_tests(self, calendar):
        assert date_check_tests("invoicing", calendar) == {}

    def test_the_product_is_read_back_from_the_path(self):
        assert product_of(f"{DATE_CHECKS_DIR}/invoicing/x.sql") == "invoicing"
        assert product_of(f"{DATE_CHECKS_DIR}/x.sql") is None
        assert product_of("tests/quality/x.sql") is None


class TestEngineRangeMacro:
    def test_the_macro_ships_and_checks_the_lower_bound_as_a_date(self):
        text = (_MACROS / "kairos_date_tests.sql").read_text(encoding="utf-8")
        assert "{% macro test_kairos_date_in_engine_range(model, column_name) %}" in text
        assert "cast({{ column_name }} as date) < cast('1899-12-30' as date)" in text


@pytest.fixture(scope="module")
def hub(tmp_path_factory) -> Path:
    work = tmp_path_factory.mktemp("date-checks")
    baseline.emit(work)
    return work / "hub"


class TestEmit:
    def _folder(self, hub: Path) -> Path:
        return publish_root(hub) / "medallion" / "dbt" / DATE_CHECKS_DIR

    def test_compile_emit_writes_each_products_tests(self, hub):
        folder = self._folder(hub)
        assert sorted(path.name for path in (folder / "invoicing").glob("*.sql")) == [
            "invoicing__duedate__date_in_calendar.sql",
            "invoicing__duedate__date_missing.sql",
            "invoicing__invoicedate__date_in_calendar.sql",
            "invoicing__invoicedate__date_missing.sql",
            "invoicing__paymentdate__date_in_calendar.sql",
            "invoicing__paymentdate__date_missing.sql",
            "invoicing__posteddate__date_in_calendar.sql",
            "invoicing__posteddate__date_missing.sql",
        ]
        assert len(list((folder / "invoicing-external").glob("*.sql"))) == 2

    def test_a_product_without_a_calendar_gets_none(self, hub):
        assert not (self._folder(hub) / "customers").exists()

    def test_the_domain_schema_carries_the_engine_range_test(self, hub):
        schema = (
            publish_root(hub)
            / "medallion"
            / "dbt"
            / "models"
            / "gold"
            / "billing"
            / "_billing__gold_models.yml"
        ).read_text(encoding="utf-8")
        assert "- kairos_date_in_engine_range" in schema
