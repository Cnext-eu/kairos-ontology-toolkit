# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""The one declaration of what ``dim_date`` contains (#747).

The calendar is synthesized at render time rather than shaped from a Silver model, so it
is not a ``GoldTableSpec`` and nothing that walks ``spec.tables`` can see it. Its column
list was consequently restated in seven places, and they disagreed: the dbt model and the
DDL built eleven columns while the TMDL, the dbt ``schema.yml``, the ERD, the
measure-dependency allowlist and the insight-coverage allowlist each knew about two.

The visible symptom was insight coverage reporting every date-sliced insight as
unanswerable — 6 of 9 on one hub, because essentially every legacy report compares a
period against a prior period — while naming a column that demonstrably existed in the
warehouse. But coverage was telling the truth about Power BI: with only ``date_key`` and
``full_date`` in the TMDL, ``dim_date.month_number`` really was absent from the semantic
model. The defect was the emitter under-declaring the table, not only the checker
under-resolving it.

The dbt model SQL and the TMDL table read this tuple, and the SQL builder is checked
against these names by test so the two cannot drift apart again. The DDL
(``gold_render._ddl``) still lists its columns by hand: keep it in step when adding one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


#: The ``weekPattern`` values the generated calendar implements (#833). Both name ISO 8601
#: weeks: Monday is the first day, and week 1 is the week holding the year's first
#: Thursday. ``iso-8601-monday`` states the week-start day explicitly and means the same.
#: A convention outside this set is rejected when the profile is normalized, because
#: echoing it onto every row beside an ISO ``week_number`` would declare one convention
#: and implement another.
ISO_WEEK_PATTERNS: frozenset[str] = frozenset({"iso-8601", "iso-8601-monday"})

#: A ``holidaySource`` of ``seed:<name>`` fills ``is_holiday`` from a hub dbt seed of that
#: name: TRUE on every ``holiday_date`` the seed lists, FALSE on every other day. A value
#: starting ``none-`` declares no holidays (FALSE everywhere); any other value names a
#: source the generator cannot read, and ``is_holiday`` stays NULL.
HOLIDAY_SEED_PREFIX: str = "seed:"

#: The column of the holiday seed the calendar reads.
HOLIDAY_SEED_DATE_COLUMN: str = "holiday_date"

#: The seed column naming each holiday's locality (DD-268 §6); the profile's
#: ``holidayCalendarCode`` selects one.
HOLIDAY_SEED_CODE_COLUMN: str = "calendar_code"

_SEED_NAME = re.compile(r"[a-z][a-z0-9_]*")


def holiday_seed_name(holiday_source: str, term: str = "holidaySource") -> str | None:
    """The seed a ``seed:<name>`` holiday source names, or None for any other source.

    Raises ValueError when the value starts with ``seed:`` but the name is not a dbt seed
    name (lower case letters, digits and underscores, starting with a letter): it is
    rendered into ``ref()``, so it must be checked rather than quoted. *term* names the
    authored property in that message.
    """
    if not holiday_source.startswith(HOLIDAY_SEED_PREFIX):
        return None
    name = holiday_source[len(HOLIDAY_SEED_PREFIX) :].strip()
    if not _SEED_NAME.fullmatch(name):
        raise ValueError(
            f"{term} {holiday_source!r} must name a dbt seed after 'seed:' "
            "(lower case letters, digits and underscores, starting with a letter)"
        )
    return name


#: The country holiday table (``holidayTableSource``): one row per country and holiday,
#: read from a hub seed, beside a country-neutral ``dim_date``. ``is_holiday`` marks one
#: locality for every product; this table keeps every country, and a business-day measure
#: picks the country it needs (``NETWORKDAYS`` takes it as its holiday table).
HOLIDAY_TABLE: str = "dim_public_holiday"


@dataclass(frozen=True, slots=True)
class HolidayTableColumn:
    """One column of the country holiday table, and of the seed it reads."""

    name: str
    #: Canonical kind, as on ``CalendarColumn``.
    kind: str
    description: str


#: Ordered as the generated ``select`` emits them. The seed must carry every one of them:
#: the compile reads its header row and fails on a missing column, not the dbt build.
HOLIDAY_TABLE_COLUMNS: tuple[HolidayTableColumn, ...] = (
    HolidayTableColumn(
        "country_code",
        "string",
        "ISO 3166-1 alpha-2 code of the country the holiday applies to, upper case.",
    ),
    HolidayTableColumn("holiday_date", "date", "The day of the holiday."),
    HolidayTableColumn("holiday_name", "string", "The holiday's name."),
    HolidayTableColumn(
        "source",
        "string",
        "The official source of the country's dates, and whether regional days are included.",
    ),
)

#: The bare column names of the holiday table, for the checks that resolve an authored
#: ``dim_public_holiday.<column>`` reference.
HOLIDAY_TABLE_COLUMN_NAMES: frozenset[str] = frozenset(
    item.name for item in HOLIDAY_TABLE_COLUMNS
)


@dataclass(frozen=True, slots=True)
class CalendarColumn:
    """One column of the generated calendar dimension."""

    name: str
    #: Canonical kind, resolved per adapter at each emission site rather than stored as a
    #: dialect string: the DDL needs ``VARCHAR(128)``/``STRING`` and the TMDL needs
    #: ``String``, and hard-coding either here would just move the duplication.
    kind: str
    description: str
    #: False for the governance columns, which carry the profile's declared policy on
    #: every row rather than a property of the date.
    is_date_attribute: bool = True
    #: The warehouse primary key: the DDL, the ERD and the dbt tests key on it.
    is_key: bool = False
    nullable: bool = False
    #: The semantic model's key (DD-238). Power BI and the BPA rules recognise a date
    #: table by a DateTime ``isKey`` column in a ``dataCategory: Time`` table, and every
    #: role relationship already joins ``full_date``, so this -- not the Int64
    #: ``date_key`` -- is what the TMDL marks.
    marks_date_table: bool = False
    #: The column a text column sorts by in the semantic model, so ``month_name`` reads
    #: January..December rather than alphabetically.
    sort_by: str = ""


#: Ordered exactly as the generated ``select`` emits them, which is also the order the DDL
#: declares and the order a reader of the TMDL sees.
CALENDAR_COLUMNS: tuple[CalendarColumn, ...] = (
    CalendarColumn("date_key", "int64", "YYYYMMDD date key.", is_key=True),
    CalendarColumn("full_date", "date", "Calendar date.", marks_date_table=True),
    CalendarColumn("year_number", "int32", "Calendar year."),
    CalendarColumn("quarter_number", "int32", "Calendar quarter, 1-4."),
    CalendarColumn("month_number", "int32", "Calendar month, 1-12."),
    CalendarColumn(
        "month_name",
        "string",
        # The calendar locale does not reach the SQL (DD-268): the warehouse names the
        # month in its own session language, English unless the hub changed it.
        "Full month name, in the warehouse's language (English by default).",
        sort_by="month_number",
    ),
    # Text that sorts chronologically, so a visual axis or slicer needs no sort column (#1206).
    CalendarColumn("year_month", "string", "Year and month as yyyy-MM, e.g. 2026-12."),
    CalendarColumn(
        "month_start_date",
        "date",
        "First day of the month; a date-typed month for axes and month-level relationships.",
    ),
    CalendarColumn("day_of_month", "int32", "Day of the month, 1-31."),
    CalendarColumn(
        "day_of_week",
        "int32",
        "ISO 8601 day of the week, 1 (Monday) to 7 (Sunday).",
    ),
    CalendarColumn(
        "weekday_name",
        "string",
        "Full weekday name, in the warehouse's language (English by default).",
        sort_by="day_of_week",
    ),
    CalendarColumn("week_number", "int32", "ISO 8601 week of the year, 1-53."),
    CalendarColumn(
        "week_start_date",
        "date",
        "Monday that starts the ISO week; sorts and groups weeks across a year boundary.",
    ),
    CalendarColumn(
        "iso_year",
        "int32",
        "ISO 8601 week-numbering year: the year of the week's Thursday. Pairs with week_number.",
    ),
    CalendarColumn(
        "day_offset",
        "int32",
        "Whole days from the build's as-of date: 0 on that day, -1 the day before. "
        "Filter relative dates on it rather than on TODAY(), which is UTC in the service.",
    ),
    CalendarColumn(
        "fiscal_year_start_month",
        "int32",
        "Declared fiscal year start month, from the calendar profile.",
        is_date_attribute=False,
    ),
    CalendarColumn(
        "week_pattern",
        "string",
        "Declared week-numbering convention, from the calendar profile.",
        is_date_attribute=False,
    ),
    CalendarColumn(
        "calendar_locale",
        "string",
        "Declared locale, from the calendar profile.",
        is_date_attribute=False,
    ),
    CalendarColumn(
        "calendar_time_zone",
        "string",
        "Declared time zone, from the calendar profile.",
        is_date_attribute=False,
    ),
    CalendarColumn(
        "period_closure_policy",
        "string",
        "Declared period-closure policy, from the calendar profile.",
        is_date_attribute=False,
    ),
    CalendarColumn(
        "is_holiday",
        "boolean",
        "Whether the date is a holiday: true on a date the holiday seed lists, false when "
        "the profile declares no holidays, null when no holiday source is configured.",
        nullable=True,
    ),
)

#: The bare column name of every calendar column, for the checks that resolve an authored
#: ``dim_date.<column>`` reference against what the product carries; callers prefix the
#: table themselves.
CALENDAR_COLUMN_NAMES: frozenset[str] = frozenset(item.name for item in CALENDAR_COLUMNS)

#: The one column the semantic model keys ``dim_date`` on, and so the one every calendar
#: role relationship must join (DD-238).
CALENDAR_DATE_TABLE_KEY: str = next(item.name for item in CALENDAR_COLUMNS if item.marks_date_table)


#: Dates the generated calendar SQL is easy to get wrong on (DD-268 §5): a leap day, ISO
#: week 53, a Sunday at the end of an ISO year, a Monday that starts week 1, and a
#: December day whose ISO year is the next one. The toolkit runs no dbt, so the hub's own
#: build is where `dim_date` is first computed; the known-dates test checks it there.
KNOWN_DATES: tuple[str, ...] = (
    "2018-12-31",
    "2020-12-31",
    "2021-01-03",
    "2021-01-04",
    "2024-02-29",
    "2026-01-01",
)

#: The columns the known-dates test compares, each derived in Python from the date alone.
KNOWN_DATE_COLUMNS: tuple[str, ...] = (
    "year_month",
    "month_start_date",
    "day_of_week",
    "week_number",
    "week_start_date",
    "iso_year",
)


def known_date_rows() -> list[dict[str, object]]:
    """The expected calendar values for each of `KNOWN_DATES`, from Python's ISO calendar."""
    from datetime import date, timedelta

    rows: list[dict[str, object]] = []
    for text in KNOWN_DATES:
        day = date.fromisoformat(text)
        iso = day.isocalendar()
        rows.append(
            {
                "full_date": text,
                "year_month": f"{day.year:04d}-{day.month:02d}",
                "month_start_date": day.replace(day=1).isoformat(),
                "day_of_week": iso.weekday,
                "week_number": iso.week,
                "week_start_date": (day - timedelta(days=iso.weekday - 1)).isoformat(),
                "iso_year": iso.year,
            }
        )
    return rows
