# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""The built-in Time Intelligence calculation group: its names and its items.

Kept apart from the renderer because the shaper needs them too: a measure may apply one of
these items, and its name is checked when the product is shaped (#1303, DD-273).
"""

from __future__ import annotations

#: The id a measure declares to apply an item of this group. Reserved for authored groups.
TIME_INTELLIGENCE_ID = "time-intelligence"
#: The group's table name. Quoted wherever it is referenced, because TMDL requires single
#: quotes around a name containing a space.
TIME_INTELLIGENCE_TABLE = "Time Intelligence"
#: The column a viewer picks an item from, and the one a measure filters to apply an item.
TIME_INTELLIGENCE_COLUMN = "Time Calculation"

#: The time-intelligence calculation items, in the order a report author reads them. The
#: ordinal is emitted explicitly and drives `sortByColumn: Ordinal`, so the group sorts
#: chronologically instead of alphabetically (which would read Current, MTD, QTD, YTD).
#
#: #1098: every number needs a comparison, and a confirmed insight names one (`prior
#: month`). The comparison items apply to every measure, so a hub does not author N near-
#: identical "X PM" measures. Where a visual needs one as a measure, such as the input of a
#: colour rule, the measure applies the item (#1303, DD-273). The percentage items carry their own format string; the others keep the measure's.
_PRIOR_MONTH = "CALCULATE(SELECTEDMEASURE(), DATEADD('dim_date'[full_date], -1, MONTH))"
_PRIOR_YEAR = "CALCULATE(SELECTEDMEASURE(), DATEADD('dim_date'[full_date], -1, YEAR))"
_PRIOR_QUARTER = "CALCULATE(SELECTEDMEASURE(), DATEADD('dim_date'[full_date], -1, QUARTER))"
_TWO_YEARS_AGO = "CALCULATE(SELECTEDMEASURE(), DATEADD('dim_date'[full_date], -2, YEAR))"
TIME_INTELLIGENCE_ITEMS: tuple[tuple[str, str, str], ...] = (
    ("Current", "SELECTEDMEASURE()", ""),
    ("YTD", "CALCULATE(SELECTEDMEASURE(), DATESYTD('dim_date'[full_date]))", ""),
    ("QTD", "CALCULATE(SELECTEDMEASURE(), DATESQTD('dim_date'[full_date]))", ""),
    ("MTD", "CALCULATE(SELECTEDMEASURE(), DATESMTD('dim_date'[full_date]))", ""),
    ("PM", _PRIOR_MONTH, ""),
    ("PY", _PRIOR_YEAR, ""),
    (
        "MoM %",
        f"VAR _current = SELECTEDMEASURE() VAR _prior = {_PRIOR_MONTH} "
        "RETURN DIVIDE(_current - _prior, ABS(_prior))",
        "0.0%",
    ),
    (
        "YoY %",
        f"VAR _current = SELECTEDMEASURE() VAR _prior = {_PRIOR_YEAR} "
        "RETURN DIVIDE(_current - _prior, ABS(_prior))",
        "0.0%",
    ),
    # #1110: appended, so the ordinals of the items above never change. Legacy reports
    # show a three-year trend ("two years ago"), a quarter-on-quarter change and the
    # absolute year-on-year difference ("KG Difference YoY"); a hub cannot author those
    # per measure for the same home-table reason as the items above (#1172).
    ("PY-2", _TWO_YEARS_AGO, ""),
    (
        "QoQ %",
        f"VAR _current = SELECTEDMEASURE() VAR _prior = {_PRIOR_QUARTER} "
        "RETURN DIVIDE(_current - _prior, ABS(_prior))",
        "0.0%",
    ),
    (
        "YoY Δ",
        f"VAR _current = SELECTEDMEASURE() VAR _prior = {_PRIOR_YEAR} "
        "RETURN IF(NOT ISBLANK(_current) || NOT ISBLANK(_prior), _current - _prior)",
        "",
    ),
    # #1176, DD-268 §5: appended, so no ordinal above moves.
    ("PQ", _PRIOR_QUARTER, ""),
)
