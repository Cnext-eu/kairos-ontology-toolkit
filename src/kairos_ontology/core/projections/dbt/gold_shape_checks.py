# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Model-shape checks over a shaped data product (DD-240, issue #996).

The BPA checks in ``gold_bpa_checks`` judge objects one at a time. These judge how the
tables fit together, against a Kimball dimensional design: facts reference dimensions
only, dimensions do not chain, every fact has a date, snapshots are summed the way a
snapshot can be, one product serves one business process. Each finding is a catalogued
practice (``practices/semantic-model``).

They run only on the whole product. On a single-domain compile the other domains' tables
are missing, so a route may look ambiguous, or a table unconnected, only because half the
model is absent; ``compile --check`` therefore runs them in a product pass after the
domains compile, and ``emit-gold`` runs them on the product it emits.

Every finding is a warning or an advisory, never blocking: each is a design question with
a legitimate "yes, deliberately" answer, recorded as a ``kairos-ext:practiceException``.
"""

from __future__ import annotations

import re
from collections import deque

from .bpa_profile import BpaIgnore
from .gold_bpa_checks import _DAX_BRACKET, GoldAdvisory, _scannable
from .gold_specs import (
    GoldCalculationGroupSpec,
    GoldCalendarRoleSpec,
    GoldContractError,
    GoldMeasureSpec,
    GoldRelationshipSpec,
    GoldTableSpec,
)
from .policy_specs import BridgeCardinality, CanonicalTypeKind, FactType, GoldTableRole

_RULE = "DD-240-practices"

AMBIGUOUS_PATH = "semantic-model.ambiguous-path"
FACT_TO_FACT = "semantic-model.fact-to-fact"
SNOWFLAKE_CHAIN = "semantic-model.snowflake-chain"
ROLE_PLAYING = "semantic-model.role-playing-dimension"
STAR_SCHEMA = "semantic-model.star-schema"
FACT_HAS_DATE = "semantic-model.every-fact-has-a-date"
SNAPSHOT_SHAPE = "semantic-model.snapshot-fact-shape"
SEMI_ADDITIVE = "semantic-model.semi-additive-snapshot-measure"
MEASURE_ON_FACT = "semantic-model.measures-live-on-facts"
BRIDGE_ALLOCATION = "semantic-model.bridge-allocation"
BRIDGE_WEIGHT = "semantic-model.bridge-weight-used"
CONFORMED = "semantic-model.conformed-dimension"
CONNECTED = "semantic-model.connected-tables"
ONE_PROCESS = "semantic-model.product-is-one-process"
NAME_ROLE = "semantic-model.table-name-matches-role"
DIMENSION_KEY = "semantic-model.dimension-key-without-dimension"
TIMESTAMP_DAY = "semantic-model.timestamp-role-is-the-stored-day"
FISCAL_YEAR = "semantic-model.fiscal-year-not-applied"
CURRENCY_SAFE = "semantic-model.currency-safe-measure"
CURRENCY_DECLARED = "semantic-model.amount-currency-declared"

#: Practice -> the diagnostic code that reports it.
CODES = {
    AMBIGUOUS_PATH: "gold.ambiguous-path",
    FACT_TO_FACT: "gold.fact-to-fact",
    SNOWFLAKE_CHAIN: "gold.snowflake-chain",
    ROLE_PLAYING: "gold.role-playing-dimension",
    STAR_SCHEMA: "gold.star-schema",
    FACT_HAS_DATE: "gold.fact-without-date",
    SNAPSHOT_SHAPE: "gold.snapshot-shape",
    SEMI_ADDITIVE: "gold.semi-additive-sum",
    MEASURE_ON_FACT: "gold.measure-on-dimension",
    BRIDGE_ALLOCATION: "gold.bridge-unweighted",
    BRIDGE_WEIGHT: "gold.bridge-weight-unused",
    CONFORMED: "gold.duplicate-dimension",
    CONNECTED: "gold.unconnected-table",
    ONE_PROCESS: "gold.product-spans-processes",
    NAME_ROLE: "gold.table-name-role",
    DIMENSION_KEY: "gold.dimension-key-without-dimension",
    TIMESTAMP_DAY: "calendar.timestamp-day-is-stored-day",
    FISCAL_YEAR: "calendar.fiscal-year-not-applied",
    CURRENCY_SAFE: "gold.mixed-currency-sum",
    CURRENCY_DECLARED: "gold.amount-currency-undeclared",
}

#: ``USERELATIONSHIP(a[x], b[y])``, either argument order, table optionally quoted.
_REF = r"(?:'(?P<{0}t>(?:[^']|'')+)'|(?P<{0}u>[A-Za-z_][A-Za-z0-9_]*))\s*\[(?P<{0}c>[^\]]+)\]"
_USERELATIONSHIP = re.compile(
    r"USERELATIONSHIP\s*\(\s*" + _REF.format("a") + r"\s*,\s*" + _REF.format("b") + r"\s*\)",
    re.IGNORECASE,
)
#: ``CROSSFILTER(a[x], b[y], <direction>)``: like USERELATIONSHIP, it names a relationship
#: the model must hold, and only changes how that relationship filters (#1205).
_CROSSFILTER = re.compile(
    r"CROSSFILTER\s*\(\s*" + _REF.format("a") + r"\s*,\s*" + _REF.format("b") + r"\s*,",
    re.IGNORECASE,
)
#: ``TREATAS(VALUES(a[x]), b[y])`` (or ``DISTINCT``): a virtual relationship. It names a
#: relationship endpoint only when ``a[x] -> b[y]`` is a relationship of the model -- the
#: RLS-safe way to apply an inactive role (#1205). Any other pair is a filter path the
#: model does not have, and its columns stay values the measure reads.
_TREATAS = re.compile(
    r"TREATAS\s*\(\s*(?:VALUES|DISTINCT)\s*\(\s*"
    + _REF.format("a")
    + r"\s*\)\s*,\s*"
    + _REF.format("b")
    + r"\s*\)",
    re.IGNORECASE,
)


def _pair(match: re.Match[str]) -> frozenset[tuple[str, str]]:
    ends = []
    for side in ("a", "b"):
        table = match.group(f"{side}t") or match.group(f"{side}u") or ""
        ends.append((table.replace("''", "'").casefold(), match.group(f"{side}c").casefold()))
    return frozenset(ends)


def modelled_edges(
    relationships: tuple[GoldRelationshipSpec, ...],
) -> set[frozenset[tuple[str, str]]]:
    """Every relationship of the model as ``{(table, column), (table, column)}``."""
    return {
        frozenset(
            {
                (item.source_table.casefold(), item.source_column.casefold()),
                (item.target_table.casefold(), item.target_column.casefold()),
            }
        )
        for item in relationships
    }


def relationship_references(
    scannable: str, modelled: set[frozenset[tuple[str, str]]]
) -> list[tuple[re.Match[str], frozenset[tuple[str, str]]]]:
    """The calls in *scannable* that name a relationship rather than read a value.

    USERELATIONSHIP and CROSSFILTER always do: Power BI refuses either over a pair the
    model does not relate. TREATAS does only over a pair that *modelled* holds.
    """
    found = [
        (match, _pair(match))
        for pattern in (_USERELATIONSHIP, _CROSSFILTER)
        for match in pattern.finditer(scannable)
    ]
    found.extend(
        (match, pair)
        for match in _TREATAS.finditer(scannable)
        if (pair := _pair(match)) in modelled
    )
    return found
_SUM = re.compile(r"\bSUMX?\s*\(", re.IGNORECASE)
#: What makes a snapshot measure semi-additive over time: it takes one date's value.
_SEMI_ADDITIVE = re.compile(
    r"\b(LASTNONBLANK|LASTNONBLANKVALUE|FIRSTNONBLANK|FIRSTNONBLANKVALUE|LASTDATE|"
    r"FIRSTDATE|CLOSINGBALANCE\w*|OPENINGBALANCE\w*|ENDOFMONTH|ENDOFQUARTER|ENDOFYEAR|"
    r"MAX|MIN)\s*\(",
    re.IGNORECASE,
)
#: Every aggregation whose result mixes the currencies of the values it reads. Counts are
#: left out: how many amounts there are does not depend on their currency.
_AGGREGATION = re.compile(
    r"\b(?:(?:SUM|AVERAGE|MIN|MAX|MEDIAN|PRODUCT|GEOMEAN)X?|AVERAGEA|MINA|MAXA|"
    r"PERCENTILEX?\.(?:INC|EXC)|(?:STDEV|VAR)X?\.[SP]|TOTAL[YQM]TD|"
    r"(?:CLOSING|OPENING)BALANCE(?:MONTH|QUARTER|YEAR))\s*\(",
    re.IGNORECASE,
)
#: A parenthesis, or a quoted table or bracketed name whose parentheses are not calls.
_CALL_TOKEN = re.compile(r"'(?:[^']|'')*'|\[[^\]]*\]|[()]")
_COUNT = re.compile(r"\b(COUNTROWS|DISTINCTCOUNT\w*|COUNTX?|COUNTA|COUNTBLANK)\s*\(", re.IGNORECASE)
_NAME_PREFIX = {
    GoldTableRole.FACT: ("fact_", "fct_"),
    GoldTableRole.DIMENSION: ("dim_",),
    GoldTableRole.BRIDGE: ("bridge_", "brg_"),
}


def edge_label(item: GoldRelationshipSpec) -> str:
    """The ``Table.column -> Table.column`` form an exception names an edge by."""
    return f"{item.source_table}.{item.source_column} -> {item.target_table}.{item.target_column}"


def active_route(
    relationships: tuple[GoldRelationshipSpec, ...],
    start: str,
    end: str,
    *,
    directed: bool = False,
) -> list[str]:
    """The tables on the shortest active path from *start* to *end*, or ``[]`` when none.

    *directed* follows filter direction only -- one side to many side, and back where an
    edge filters both ways -- which is the route a filter on *start* actually takes. The
    undirected search finds how two tables are connected at all.
    """
    neighbours: dict[str, list[str]] = {}
    for item in relationships:
        if item.is_active:
            neighbours.setdefault(item.target_table, []).append(item.source_table)
            if not directed or item.bidirectional:
                neighbours.setdefault(item.source_table, []).append(item.target_table)
    previous: dict[str, str] = {start: start}
    queue = deque([start])
    while queue:
        node = queue.popleft()
        if node == end:
            path = [end]
            while path[-1] != start:
                path.append(previous[path[-1]])
            return path[::-1]
        for other in sorted(neighbours.get(node, ())):
            if other not in previous:
                previous[other] = node
                queue.append(other)
    return []


def second_route(
    relationships: tuple[GoldRelationshipSpec, ...], item: GoldRelationshipSpec
) -> tuple[list[str], list[str]] | None:
    """Why *item* is ambiguous: the active filter route it duplicates, and its own.

    Returns ``(existing, added)``, two routes between the same two tables: one over the
    active edges, one that would cross *item*. The origin is not always *item*'s own one
    side -- in ``fact -> job -> branch`` next to ``fact -> branch``, it is ``branch``
    that would reach ``fact`` twice, not ``job`` (#1012). None when no active route
    explains it, which a caller reports generically.
    """
    arcs = [(item.target_table, item.source_table)]
    if item.bidirectional:
        arcs.append((item.source_table, item.target_table))
    tables = sorted(
        {other.source_table for other in relationships}
        | {other.target_table for other in relationships}
    )
    for tail, head in arcs:
        origins = [
            name
            for name in tables
            if name == tail or active_route(relationships, name, tail, directed=True)
        ]
        ends = [
            name
            for name in tables
            if name == head or active_route(relationships, head, name, directed=True)
        ]
        for origin in origins:
            for end in ends:
                existing = (
                    active_route(relationships, origin, end, directed=True) if origin != end else []
                )
                if origin != end and not existing:
                    continue
                into = active_route(relationships, origin, tail, directed=True) or [tail]
                out = active_route(relationships, head, end, directed=True) or [head]
                return existing or [origin], into + out
    return None


def dax_sources(
    measures: tuple[GoldMeasureSpec, ...],
    calculation_groups: tuple[GoldCalculationGroupSpec, ...] = (),
) -> list[tuple[str, str]]:
    """``(label, DAX)`` of every emitted measure and every calculation item.

    A calculation item rewrites every measure it is applied to, so a relationship it
    activates is activated in each of them: the checks over measure DAX must read it too.
    """
    sources = [
        (f"measure {measure.measure_id!r}", measure.expression)
        for measure in measures
        if measure.emitted
    ]
    sources.extend(
        (f"calculation item '{group.display_name}'[{item.name}]", item.expression)
        for group in calculation_groups
        for item in group.items
    )
    return sources


def timestamp_role_references(
    roles: tuple[GoldCalendarRoleSpec, ...],
    calendar_table: str,
    calendar_column: str,
    measures: tuple[GoldMeasureSpec, ...],
    calculation_groups: tuple[GoldCalculationGroupSpec, ...] = (),
) -> list[tuple[str, GoldCalendarRoleSpec]]:
    """Every DAX source that relates a timestamp role's timestamp to the calendar (DD-268).

    A role on a timestamp relates through the timestamp's date key, so USERELATIONSHIP or
    CROSSFILTER over the timestamp names a relationship the model does not hold, and a
    TREATAS onto it matches no day. Returns ``(label, role)`` per offending reference.
    """
    moved = {
        frozenset(
            {
                (role.table_name.casefold(), role.authored_column.casefold()),
                (calendar_table.casefold(), calendar_column.casefold()),
            }
        ): role
        for role in roles
        if role.authored_column
    }
    if not moved:
        return []
    found: list[tuple[str, GoldCalendarRoleSpec]] = []
    for label, expression in dax_sources(measures, calculation_groups):
        scannable = _scannable(expression)
        for pattern in (_USERELATIONSHIP, _CROSSFILTER, _TREATAS):
            for match in pattern.finditer(scannable):
                if (role := moved.get(_pair(match))) is not None:
                    found.append((label, role))
    return found


def activations(
    measures: tuple[GoldMeasureSpec, ...],
    calculation_groups: tuple[GoldCalculationGroupSpec, ...] = (),
) -> dict[frozenset[tuple[str, str]], list[str]]:
    """Every ``{(table, column), (table, column)}`` named in USERELATIONSHIP, with the
    measures and calculation items that name it."""
    found: dict[frozenset[tuple[str, str]], list[str]] = {}
    for label, expression in dax_sources(measures, calculation_groups):
        for match in _USERELATIONSHIP.finditer(_scannable(expression)):
            found.setdefault(_pair(match), []).append(label)
    return found


def activated_edges(
    measures: tuple[GoldMeasureSpec, ...],
    calculation_groups: tuple[GoldCalculationGroupSpec, ...] = (),
) -> set[frozenset[tuple[str, str]]]:
    """Every relationship a measure or calculation item names in USERELATIONSHIP."""
    return set(activations(measures, calculation_groups))


def used_edges(
    measures: tuple[GoldMeasureSpec, ...],
    relationships: tuple[GoldRelationshipSpec, ...],
    calculation_groups: tuple[GoldCalculationGroupSpec, ...] = (),
) -> set[frozenset[tuple[str, str]]]:
    """Every relationship a measure or calculation item applies: by USERELATIONSHIP, or
    by TREATAS over it.

    Not :func:`activated_edges`: the RLS conflict is USERELATIONSHIP's alone, and TREATAS
    is the rewrite that avoids it (#1205). An inactive role a TREATAS measure applies is
    a role the design uses, so the inactive-role advisory has nothing to ask.
    """
    edges = activated_edges(measures, calculation_groups)
    modelled = modelled_edges(relationships)
    for _, expression in dax_sources(measures, calculation_groups):
        for match in _TREATAS.finditer(_scannable(expression)):
            if (pair := _pair(match)) in modelled:
                edges.add(pair)
    return edges


def _is_activated(item: GoldRelationshipSpec, activated) -> bool:
    return (
        frozenset(
            {
                (item.source_table.casefold(), item.source_column.casefold()),
                (item.target_table.casefold(), item.target_column.casefold()),
            }
        )
        in activated
    )


def _column_references(
    scannable: str, measure: GoldMeasureSpec
) -> list[tuple[int, tuple[str, str]]]:
    """``(position, (table, column))``, casefolded, for each column *scannable* names.

    A name without its table is a column only when the measure declares it as one.
    """
    declared = {column.casefold(): table for table, column in measure.column_dependencies}
    found = []
    for match in _DAX_BRACKET.finditer(scannable):
        name = match.group("name").casefold()
        table = (match.group("table") or "").strip("'").replace("''", "'")
        table = table or declared.get(name, "")
        if table:
            found.append((match.start(), (table.casefold(), name)))
    return found


def aggregated_columns(measure: GoldMeasureSpec) -> set[tuple[str, str]]:
    """The columns *measure*'s own DAX names inside an aggregation call, casefolded.

    A column only read by a measure it references is not here: that measure is judged itself.
    """
    scannable = _scannable(measure.expression)
    spans = []
    for call in _AGGREGATION.finditer(scannable):
        depth, end = 1, len(scannable)
        for token in _CALL_TOKEN.finditer(scannable, call.end()):
            depth += {"(": 1, ")": -1}.get(token.group(), 0)
            if depth == 0:
                end = token.start()
                break
        spans.append((call.end(), end))
    return {
        column
        for position, column in _column_references(scannable, measure)
        if any(start <= position < end for start, end in spans)
    }


def _currency_aware(
    measure: GoldMeasureSpec,
    table: str,
    currency_column: str,
    relationships: tuple[GoldRelationshipSpec, ...],
) -> bool:
    """Whether *measure*'s own DAX reads the currency column or the dimension it joins.

    A call that only names a relationship reads neither. A dimension joined by an inactive
    relationship counts when the measure applies that relationship.
    """
    scannable = _scannable(measure.expression)
    applied: set[frozenset[tuple[str, str]]] = set()
    for match, pair in relationship_references(scannable, modelled_edges(relationships)):
        if not match.group().upper().startswith("CROSSFILTER"):
            applied.add(pair)
        blank = " " * (match.end() - match.start())
        scannable = scannable[: match.start()] + blank + scannable[match.end() :]
    currency = (table.casefold(), currency_column.casefold())
    dimensions = {
        item.target_table.casefold()
        for item in relationships
        if (item.source_table.casefold(), item.source_column.casefold()) == currency
        and (item.is_active or _is_activated(item, applied))
    }
    return any(
        column == currency or column[0] in dimensions
        for _, column in _column_references(scannable, measure)
    )


def _local_name(uri: str) -> str:
    return re.split(r"[#/]", uri)[-1] or uri


def _excuse(practice_id: str, kind: str, target: str) -> str:
    return (
        f'or record kairos-ext:practiceException "{practice_id} on {kind}'
        + (f" {target}" if target else "")
        + ': <reason>"'
    )


def check_model_shape(
    tables: tuple[GoldTableSpec, ...],
    relationships: tuple[GoldRelationshipSpec, ...],
    exceptions: tuple[BpaIgnore, ...],
    *,
    dimension_keys: tuple[tuple[str, str, str, str], ...] = (),
    absent_keys: tuple[tuple[str, str, str, str], ...] = (),
    measures: tuple[GoldMeasureSpec, ...] = (),
    calendar_table: str = "",
    calculation_groups: tuple[GoldCalculationGroupSpec, ...] = (),
    calendar_time_zone: str = "",
    timestamp_roles: frozenset[str] = frozenset(),
    fiscal_year_start_month: int = 1,
) -> tuple[GoldAdvisory, ...]:
    """Return the shape findings; fail an exception to a shape rule that excuses nothing.

    *calendar_table* names the calendar dimension when the product emits one
    (``dim_date``); it is not among *tables*.

    *dimension_keys* and *absent_keys* are the product's dead foreign keys, each
    ``(property_uri, source_table, column, target_class)``, split by whether a domain of
    the product binds the target class (#1142). Only the first breaks
    ``dimension-key-without-dimension``. An exception to it on a key of the second kind
    is deferred, not unused: a shared domain's exception is read by every product it is
    in, and in a product without the target's domain the question does not arise.
    """
    role = {table.name: table.role for table in tables}
    if calendar_table:
        role[calendar_table] = GoldTableRole.DIMENSION
    by_name = {table.name: table for table in tables}
    excused = {
        (item.rule_id, item.kind, item.target.casefold())
        for item in exceptions
        if item.rule_id in CODES
    }
    used: set[tuple[str, str, str]] = set()
    findings: list[GoldAdvisory] = []

    def report(practice_id: str, kind: str, target: str, resource: str, message: str) -> None:
        key = (practice_id, kind, target.casefold())
        if key in excused:
            used.add(key)
            return
        findings.append(
            GoldAdvisory(
                CODES[practice_id], message + " " + _excuse(practice_id, kind, target), resource
            )
        )

    def on_edge(practice_id: str, item: GoldRelationshipSpec, message: str) -> None:
        resource = by_name[item.source_table].resource_uri if item.source_table in by_name else ""
        report(practice_id, "relationship", edge_label(item), resource, message)

    def on_table(practice_id: str, name: str, message: str) -> None:
        resource = by_name[name].resource_uri if name in by_name else ""
        report(practice_id, "table", name, resource, message)

    def is_(name: str, kind: GoldTableRole) -> bool:
        return role.get(name) is kind

    # --- Timestamp roles on a calendar outside UTC (DD-268) -----------------------------
    # A role on a timestamp relates through the day the value was stored in. With a UTC
    # calendar that is the calendar's day for UTC and local sources alike; otherwise a UTC
    # source's stored day is not the calendar's day, and nothing converts it yet.
    if calendar_table and timestamp_roles and calendar_time_zone.upper() != "UTC":
        for item in relationships:
            if item.target_table == calendar_table and item.role_name in timestamp_roles:
                on_edge(
                    TIMESTAMP_DAY,
                    item,
                    (
                        f"calendar role {item.role_name!r} binds a timestamp and relates "
                        f"through {item.source_table}.{item.source_column}, the day the "
                        f"value was stored in; the calendar is in {calendar_time_zone}, so "
                        "that is its day only if the source stores local time. If the "
                        "source stores UTC, rows near midnight land on the wrong day,"
                    ),
                )

    # An as-of days column on a timestamp counts from the same stored day (DD-269, #1278):
    # the as-of date is the calendar's day, the timestamp's day may be UTC's.
    if calendar_time_zone and calendar_time_zone.upper() != "UTC":
        for table in tables:
            for column in table.columns:
                if column.stored_day_of:
                    on_table(
                        TIMESTAMP_DAY,
                        table.name,
                        (
                            f"as-of column {table.name}.{column.name} counts days from "
                            f"{column.stored_day_of}, a timestamp, by the day it was stored "
                            f"in; the as-of date is the day in {calendar_time_zone}, so that "
                            "is the right day only if the source stores local time. If it "
                            "stores UTC, rows near midnight are one day off,"
                        ),
                    )

    # --- A fiscal year the generated calendar does not apply (DD-268 §5) -------------
    if calendar_table and fiscal_year_start_month != 1:
        on_table(
            FISCAL_YEAR,
            calendar_table,
            (
                f"the calendar's fiscal year starts in month {fiscal_year_start_month}, but "
                f"{calendar_table} and the Time Intelligence group follow the calendar year: "
                "YTD and QTD reset in January. Supply fiscal periods through a calculation "
                "group of your own,"
            ),
        )

    # --- Deactivated edges -----------------------------------------------------------
    activated = used_edges(measures, relationships, calculation_groups)
    for item in relationships:
        if item.inactive_reason != "ambiguous-path" or _is_activated(item, activated):
            # A measure that activates the edge is the design answering the question
            # (DD-240 amends DD-226's rejection of INACTIVE_RELATIONSHIPS_...).
            continue
        pair = (item.source_table, item.target_table)
        siblings = [
            other for other in relationships if (other.source_table, other.target_table) == pair
        ]
        active_sibling = next((other for other in siblings if other.is_active), None)
        if active_sibling is not None:
            on_edge(
                ROLE_PLAYING,
                item,
                (
                    f"{edge_label(item)} is an inactive role of {item.target_table}: "
                    f"{edge_label(active_sibling)} is the active one, so this role filters "
                    "nothing unless a measure calls USERELATIONSHIP. Decide per role between "
                    f"a USERELATIONSHIP measure and a separate copy of {item.target_table},"
                ),
            )
            continue
        routes = second_route(relationships, item)
        if routes is not None and routes[0][0] == item.target_table:
            already = f"{item.target_table} already filters {routes[0][-1]} through "
            via = " -> ".join(routes[0])
        elif routes is not None:
            already = (
                f"a filter on {routes[0][0]} would reach {routes[0][-1]} twice, "
                f"through {' -> '.join(routes[1])} and through "
            )
            via = " -> ".join(routes[0])
        else:
            already = f"{item.target_table} already reaches {item.source_table} through "
            via = "another active path"
        role_note = (
            f" None of the {len(siblings)} edges from {item.source_table} to "
            f"{item.target_table} is active."
            if len(siblings) > 1
            else ""
        )
        on_edge(
            AMBIGUOUS_PATH,
            item,
            (
                f"{edge_label(item)} is inactive (ambiguous-path): {already}{via}, and no measure "
                f"activates it with USERELATIONSHIP, so it filters nothing.{role_note} Keep "
                "it active with kairos-ext:goldPrimaryRelationship, remove the redundant "
                "route with kairos-ext:goldExcludeRelationship, add a USERELATIONSHIP "
                "measure,"
            ),
        )

    # --- Star schema -----------------------------------------------------------------
    for item in relationships:
        if is_(item.source_table, GoldTableRole.FACT) and is_(
            item.target_table, GoldTableRole.FACT
        ):
            on_edge(
                FACT_TO_FACT,
                item,
                (
                    f"{edge_label(item)} relates two facts; a fact should reference "
                    "dimensions only, or its totals change with the grain of the other "
                    "fact. Share a dimension instead, model the header as a dimension,"
                ),
            )

    direct: dict[str, set[str]] = {}
    for item in relationships:
        if is_(item.source_table, GoldTableRole.FACT):
            direct.setdefault(item.source_table, set()).add(item.target_table)
    for item in relationships:
        if not (
            is_(item.source_table, GoldTableRole.DIMENSION)
            and is_(item.target_table, GoldTableRole.DIMENSION)
        ):
            continue
        facts = sorted(
            fact
            for fact, reached in direct.items()
            if item.source_table in reached and item.target_table in reached
        )
        if facts:
            on_edge(
                SNOWFLAKE_CHAIN,
                item,
                (
                    f"{edge_label(item)} chains {item.source_table} into "
                    f"{item.target_table}, which {', '.join(facts)} also reference(s) "
                    f"directly, so a filter on {item.target_table} has two routes into the "
                    "fact and one is deactivated. Flatten the chain, drop the direct edge,"
                ),
            )
        else:
            on_edge(
                STAR_SCHEMA,
                item,
                (
                    f"{edge_label(item)} snowflakes {item.source_table} into "
                    f"{item.target_table}. A star schema denormalises the outrigger's "
                    f"attributes into {item.source_table}, so a report filters one table "
                    "per question. Flatten it, or keep it as a deliberate outrigger"
                ),
            )

    # --- Facts: dates and snapshots ----------------------------------------------------
    date_roles: dict[str, int] = {}
    if calendar_table:
        for item in relationships:
            if item.target_table == calendar_table:
                date_roles[item.source_table] = date_roles.get(item.source_table, 0) + 1
    for table in tables:
        if table.role is not GoldTableRole.FACT:
            continue
        roles = date_roles.get(table.name, 0)
        if calendar_table and roles == 0:
            on_table(
                FACT_HAS_DATE,
                table.name,
                (
                    f"{table.name} has no relationship to {calendar_table}; every fact "
                    "records when something happened, and without a date role it cannot "
                    "be sliced by time or used with time intelligence. Bind a role-playing "
                    "date in the calendar policy,"
                ),
            )
        if table.fact_type is FactType.PERIODIC_SNAPSHOT and not calendar_table:
            on_table(
                SNAPSHOT_SHAPE,
                table.name,
                (
                    f"{table.name} is a periodic snapshot but the product has no calendar; "
                    "a snapshot is read one snapshot date at a time. Approve a calendar and "
                    "bind the snapshot date,"
                ),
            )
        if table.fact_type is FactType.ACCUMULATING_SNAPSHOT and calendar_table and roles < 2:
            on_table(
                SNAPSHOT_SHAPE,
                table.name,
                (
                    f"{table.name} is an accumulating snapshot with {roles} date role(s); "
                    "it tracks a process through milestones, so each milestone date is a "
                    "role of the calendar. Bind every milestone date,"
                ),
            )

    # --- Measures --------------------------------------------------------------------
    snapshots = {
        table.name
        for table in tables
        if table.role is GoldTableRole.FACT and table.fact_type is FactType.PERIODIC_SNAPSHOT
    }
    columns = {
        (table.name.casefold(), column.name.casefold()): (table.name, column)
        for table in tables
        for column in table.columns
    }
    for measure in measures:
        if not measure.emitted:
            continue
        expression = _scannable(measure.expression)
        # --- Currencies (#1310, DD-275) ---
        aggregated = [columns[key] for key in sorted(aggregated_columns(measure)) if key in columns]
        mixed = [
            (table, column)
            for table, column in aggregated
            if column.currency_column
            and not _currency_aware(measure, table, column.currency_column, relationships)
        ]
        if mixed:
            report(
                CURRENCY_SAFE,
                "measure",
                measure.measure_id,
                measure.resource_uri,
                (
                    f"measure {measure.measure_id!r} aggregates "
                    + ", ".join(
                        f"{table}[{column.name}] (currency in {table}[{column.currency_column}])"
                        for table, column in mixed
                    )
                    + " and reads neither that currency nor its dimension, so rows in "
                    "different currencies add up to one wrong figure. Show it for one currency "
                    "only (HASONEVALUE), or aggregate an amount in one reporting currency,"
                ),
            )
        numbers = [
            (table, column)
            for table, column in aggregated
            if column.canonical_type.kind in (CanonicalTypeKind.DECIMAL, CanonicalTypeKind.FLOAT64)
        ]
        # One declared amount is enough: the others may be a quantity or a rate.
        if (
            measure.data_type == "currency"
            and numbers
            and not any(column.currency_column or column.currency_code for _, column in aggregated)
        ):
            report(
                CURRENCY_DECLARED,
                "measure",
                measure.measure_id,
                measure.resource_uri,
                (
                    f"measure {measure.measure_id!r} is typed currency and aggregates "
                    + ", ".join(f"{table}[{column.name}]" for table, column in numbers)
                    + ", with no declared currency, so nothing can tell whether it mixes "
                    "currencies. Declare the amount with kairos-ext:goldAmountCurrency in the "
                    "domain's Gold extension,"
                ),
            )
        reads = {table for table, _ in measure.column_dependencies} | {measure.home_table}
        if reads & snapshots and _SUM.search(expression) and not _SEMI_ADDITIVE.search(expression):
            report(
                SEMI_ADDITIVE,
                "measure",
                measure.measure_id,
                measure.resource_uri,
                (
                    f"measure {measure.measure_id!r} sums the periodic snapshot "
                    f"{', '.join(sorted(reads & snapshots))}. A balance summed across "
                    "snapshot dates counts it once per date; take one date's value "
                    "(LASTNONBLANK, CLOSINGBALANCEMONTH) over time. If the table records events rather "
                    'than balances, declare kairos-ext:factType "transaction" instead,'
                ),
            )
        if (
            is_(measure.home_table, GoldTableRole.DIMENSION)
            and measure.home_table != calendar_table
            and not _COUNT.search(expression)
        ):
            report(
                MEASURE_ON_FACT,
                "measure",
                measure.measure_id,
                measure.resource_uri,
                (
                    f"measure {measure.measure_id!r} lives on the dimension "
                    f"{measure.home_table}. Numbers that are aggregated belong on a fact at "
                    "a declared grain; a dimension carries descriptions, and counts of its "
                    "rows. Move the measure to the fact it aggregates,"
                ),
            )

    # --- Bridges ---------------------------------------------------------------------
    weights_read = {
        (table.casefold(), column.casefold())
        for measure in measures
        if measure.emitted
        for table, column in measure.column_dependencies
    }
    for table in tables:
        if table.role is not GoldTableRole.BRIDGE:
            continue
        if table.bridge_weight_column:
            if (table.name.casefold(), table.bridge_weight_column.casefold()) not in weights_read:
                on_table(
                    BRIDGE_WEIGHT,
                    table.name,
                    (
                        f"{table.name} declares the weight column "
                        f"{table.bridge_weight_column!r}, but no measure reads it, so totals "
                        "across the bridge are not allocated. Weight the measures that cross "
                        "it,"
                    ),
                )
        elif table.bridge_cardinality is BridgeCardinality.MANY_TO_MANY:
            on_table(
                BRIDGE_ALLOCATION,
                table.name,
                (
                    f"{table.name} is a many-to-many bridge with no weight column "
                    f"(allocation: {table.bridge_allocation or 'none stated'}). A total "
                    "across it counts a fact row once per endpoint, so the grand total is "
                    "not the sum of its rows. Add a weight, or confirm that is intended,"
                ),
            )

    # --- Conformed and connected -----------------------------------------------------
    first_by_class: dict[str, str] = {}
    first_by_model: dict[str, str] = {}
    for table in tables:
        if table.role is not GoldTableRole.DIMENSION:
            continue
        twin = first_by_class.get(table.resource_uri) or first_by_model.get(table.source_model)
        if twin is not None:
            on_table(
                CONFORMED,
                table.name,
                (
                    f"{table.name} and {twin} are built from the same "
                    + ("class" if first_by_class.get(table.resource_uri) else "Silver model")
                    + "; a product carries one conformed dimension per concept, or a filter "
                    "on one leaves the facts joined to the other unfiltered. Declare the "
                    "owning domain shared (gold.shared_domains) and reuse one table,"
                ),
            )
            continue
        first_by_class.setdefault(table.resource_uri, table.name)
        first_by_model.setdefault(table.source_model, table.name)

    neighbours: dict[str, set[str]] = {name: set() for name in role}
    for item in relationships:
        neighbours.setdefault(item.source_table, set()).add(item.target_table)
        neighbours.setdefault(item.target_table, set()).add(item.source_table)
    reached: set[str] = set()
    queue = deque(sorted(name for name in role if is_(name, GoldTableRole.FACT)))
    reached.update(queue)
    while queue:
        for other in sorted(neighbours.get(queue.popleft(), ())):
            if other not in reached:
                reached.add(other)
                queue.append(other)
    has_fact = any(item is GoldTableRole.FACT for item in role.values())
    for name in sorted(role):
        if is_(name, GoldTableRole.FACT) and not neighbours.get(name):
            on_table(
                CONNECTED,
                name,
                (
                    f"{name} has no relationships, so no dimension filters it; a fact is "
                    "analysed through its dimensions. Bind its foreign keys,"
                ),
            )
        elif has_fact and name not in reached:
            on_table(
                CONNECTED,
                name,
                (
                    f"{name} reaches no fact, so selecting it filters nothing in this "
                    "product. Relate it to a fact, or leave it out of the product,"
                ),
            )

    # --- One business process per product ---------------------------------------------
    # A fact with no relationships is already reported as unconnected; counting it as
    # a process of its own would only repeat that.
    facts = sorted(name for name in role if is_(name, GoldTableRole.FACT) and neighbours.get(name))
    shared_dims: dict[str, set[str]] = {
        fact: {
            target
            for target in direct.get(fact, set())
            if is_(target, GoldTableRole.DIMENSION) and target != calendar_table
        }
        for fact in facts
    }
    parent = {fact: fact for fact in facts}

    def find(node: str) -> str:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    for index, left in enumerate(facts):
        for right in facts[index + 1 :]:
            if shared_dims[left] & shared_dims[right]:
                parent[find(left)] = find(right)
    groups: dict[str, list[str]] = {}
    for fact in facts:
        groups.setdefault(find(fact), []).append(fact)
    if len(groups) > 1:
        described = "; ".join(
            ", ".join(members) for members in sorted(groups.values(), key=lambda item: item[0])
        )
        report(
            ONE_PROCESS,
            "model",
            "",
            "",
            (
                f"the facts fall into {len(groups)} groups that share no dimension other "
                f"than the calendar ({described}). Kimball's bus matrix gives each business "
                "process its own product joined by conformed dimensions; facts that share "
                "none cannot be analysed together. Split the product, or conform a dimension,"
            ),
        )

    # --- Dead dimension keys (#1142) ---------------------------------------------------
    roles: dict[tuple[str, str], int] = {}
    for _property, source_table, _column, target_class in dimension_keys:
        roles[(source_table, target_class)] = roles.get((source_table, target_class), 0) + 1
    for _property, source_table, column, target_class in dimension_keys:
        name = _local_name(target_class)
        role_note = (
            f" {source_table} references {name} in {roles[(source_table, target_class)]} "
            f"roles, so the dimension also raises {ROLE_PLAYING}."
            if roles[(source_table, target_class)] > 1
            else ""
        )
        report(
            DIMENSION_KEY,
            "column",
            f"{source_table}.{column}",
            by_name[source_table].resource_uri if source_table in by_name else "",
            (
                f"{source_table}.{column} is a key to {name}, which a domain of this product "
                "binds in Silver but no Gold table carries, so nothing joins it and reports "
                f"slice on raw codes instead of a conformed dimension.{role_note} Add the "
                f"dimension (kairos-ext:goldTableName on {name}), remove the key "
                f'(kairos-ext:goldExcludeColumn "{source_table}.{column}"),'
            ),
        )
    for _property, source_table, column, _target in absent_keys:
        key = (DIMENSION_KEY, "column", f"{source_table}.{column}".casefold())
        if key in excused:
            used.add(key)

    # --- Naming ------------------------------------------------------------------------
    for table in tables:
        own = _NAME_PREFIX.get(table.role, ())
        others = [
            prefix
            for other_role, prefixes in _NAME_PREFIX.items()
            if other_role is not table.role
            for prefix in prefixes
        ]
        name = table.name.casefold()
        if any(name.startswith(prefix) for prefix in others) and not any(
            name.startswith(prefix) for prefix in own
        ):
            on_table(
                NAME_ROLE,
                table.name,
                (
                    f"{table.name} is a {table.role.value} whose name says otherwise; report "
                    "authors read the prefix to tell facts from dimensions. Rename it with "
                    "kairos-ext:goldTableName,"
                ),
            )

    stale = sorted(
        (
            item
            for item in exceptions
            if item.rule_id in CODES
            and (item.rule_id, item.kind, item.target.casefold()) not in used
        ),
        key=lambda item: (item.rule_id, item.kind, item.target),
    )
    if stale:
        item = stale[0]
        raise GoldContractError(
            "gold.bpa-ignore-unused",
            (
                f"practiceException {item.source!r} excuses a finding the compiler does not "
                f"make: {item.kind} {item.target!r} does not break {item.rule_id}. Remove "
                "it, so the exception cannot outlive the reason it was written"
            ),
            rule_id=_RULE,
        )
    return tuple(findings)


def bus_matrix(
    tables: tuple[GoldTableSpec, ...],
    relationships: tuple[GoldRelationshipSpec, ...],
    *,
    calendar_table: str = "",
) -> str:
    """Render the product's Kimball bus matrix: one row per fact, one column per dimension.

    A cell counts the fact's relationships to that dimension -- more than one is a
    role-playing dimension -- with ``*`` when none of them is active. Deterministic.
    """
    role = {table.name: table.role for table in tables}
    if calendar_table:
        role[calendar_table] = GoldTableRole.DIMENSION
    facts = sorted(name for name, kind in role.items() if kind is GoldTableRole.FACT)
    dimensions = sorted(name for name, kind in role.items() if kind is GoldTableRole.DIMENSION)
    if not facts or not dimensions:
        return ""
    cells: dict[tuple[str, str], list[GoldRelationshipSpec]] = {}
    for item in relationships:
        if item.source_table in facts and item.target_table in dimensions:
            cells.setdefault((item.source_table, item.target_table), []).append(item)
    lines = [
        "| Fact | " + " | ".join(f"`{name}`" for name in dimensions) + " |",
        "|---|" + "---|" * len(dimensions),
    ]
    for fact in facts:
        row = []
        for dimension in dimensions:
            edges = cells.get((fact, dimension), [])
            if not edges:
                row.append("")
                continue
            mark = "✓" if len(edges) == 1 else f"✓×{len(edges)}"
            row.append(mark + ("" if any(edge.is_active for edge in edges) else " *"))
        lines.append(f"| `{fact}` | " + " | ".join(row) + " |")
    shared = [
        name for name in dimensions if sum(1 for fact in facts if cells.get((fact, name))) > 1
    ]
    return "\n".join(
        [
            *lines,
            "",
            "✓ one relationship · ✓×N a role-playing dimension (N roles) · * no active "
            "relationship: the dimension does not filter that fact.",
            "",
            "Conformed across facts: "
            + (", ".join(f"`{name}`" for name in shared) if shared else "none"),
        ]
    )
