# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Graph-free renderers for the dimensional Power BI Gold profile."""

from __future__ import annotations

import json
import re
from datetime import date

import yaml

from .bpa_profile import ignore_annotation, is_bpa_rule
from .calendar_columns import (
    CALENDAR_COLUMNS,
    HOLIDAY_TABLE,
    HOLIDAY_TABLE_COLUMNS,
    HOLIDAY_SEED_CODE_COLUMN,
    HOLIDAY_SEED_DATE_COLUMN,
    holiday_seed_name,
    known_date_rows,
)
from .capabilities import physical_canonical_type
from .gold_assert import assert_gold_semantics
from .gold_connection import (
    UNRESOLVED_DATABRICKS_HOSTNAME,
    UNRESOLVED_DATABRICKS_HTTP_PATH,
    UNRESOLVED_ONELAKE_URL,
    GoldDatabricksConnectionSpec,
    GoldDirectLakeConnectionSpec,
    GoldDirectLakeEnvironmentSpec,
)
from .gold_security.security_render import (
    security_report,
    security_table_names,
    security_tables,
    security_tmdl,
)
from .gold_specs import (
    GoldColumnSpec,
    date_key_source,
    DimensionalGoldSpec,
    GoldCalculationGroupSpec,
    GoldCalendarSpec,
    GoldMeasureSpec,
    GoldParameterSpec,
    GoldPhysicalPlan,
    GoldPhysicalTablePlan,
    GoldTableSpec,
)
from .gold_tmdl import (
    _DIRECT_LAKE_EXPRESSION_NAME,
    _dax_column,
    _dax_string,
    _guid,
    _partition,
    _quoted,
    _tmdl_text,
)
from .policy_specs import (
    CanonicalTypeKind,
    CanonicalTypeSpec,
    GoldTableRole,
    ParameterKind,
    SilverColumnRole,
)
from ..shared import er_edge, mermaid_frontmatter, mermaid_provenance_comment


# PBIP wrapper schemas. The projector is the single, authoritative source of
# these files (DD-206 #12 item 10): normalization used to run a second time at
# Power BI deploy time, in a dataplatform-side script that mutated the
# extracted package (stripping "///" doc comments and rewriting partition
# keywords by text-sniffing). That script is gone -- everything it backfilled
# is emitted correctly here, at hub Gold emission, so the dataplatform side can
# stay read-only (extract -> verify -> deploy).
_PLATFORM_SCHEMA = (
    "https://developer.microsoft.com/json-schemas/fabric/gitIntegration/"
    "platformProperties/2.0.0/schema.json"
)
_PBISM_SCHEMA = (
    "https://developer.microsoft.com/json-schemas/fabric/item/semanticModel/"
    "definitionProperties/1.0.0/schema.json"
)
# The published family is /fabric/pbip/..., not /fabric/item/... (#623). The
# `item` form 404s, and Power BI Desktop rejects the project before reading the
# report or the model:
#   Expected '$schema' property in '<Model>.pbip' to follow patterns:
#   ^https://developer.microsoft.com/json-schemas/fabric/pbip/pbipProperties/1\.[0-9]+\.[0-9]+/schema\.json$
_PBIP_SCHEMA = (
    "https://developer.microsoft.com/json-schemas/fabric/pbip/pbipProperties/1.0.0/schema.json"
)
_PBIR_SCHEMA = (
    "https://developer.microsoft.com/json-schemas/fabric/item/report/"
    "definitionProperties/1.0.0/schema.json"
)

# Every PBIR entry point is schema-stamped (#623): each of these schemas lists
# `$schema` in `required` and sets `additionalProperties: false`, so an unstamped
# file is invalid and an extra key is too -- the field sets below are exact, not
# illustrative.
#
# report/2.0.0 rather than 1.0.0 deliberately: 1.0.0 *requires* `layoutOptimization`
# while 2.0.0 removed the property entirely, so the version stamp and that field
# have to move together. 2.0.0 is what current Desktop exports.
_REPORT_SCHEMA = (
    "https://developer.microsoft.com/json-schemas/fabric/item/report/"
    "definition/report/2.0.0/schema.json"
)
_REPORT_VERSION_SCHEMA = (
    "https://developer.microsoft.com/json-schemas/fabric/item/report/"
    "definition/versionMetadata/1.0.0/schema.json"
)
_PAGES_SCHEMA = (
    "https://developer.microsoft.com/json-schemas/fabric/item/report/"
    "definition/pagesMetadata/1.0.0/schema.json"
)
_PAGE_SCHEMA = (
    "https://developer.microsoft.com/json-schemas/fabric/item/report/"
    "definition/page/1.0.0/schema.json"
)

#: The base theme, complete per the schema's ``ThemeMetadata`` (#623). ``name``
#: alone was emitted before, but all three fields are required and
#: ``additionalProperties`` is false, so a partial theme fails validation. A
#: built-in monthly-release theme is ``SharedResources`` (the schema's own wording:
#: "base monthly release themes shipped with Power BI"). ``reportVersionAtImport``
#: is a free string -- the Power BI report version the theme was added at -- pinned
#: here so re-projection stays byte-identical.
_BASE_THEME = {
    "name": "CY24SU10",
    "reportVersionAtImport": "5.55",
    "type": "SharedResources",
}

#: Report definition version. The versionMetadata schema constrains this to
#: ``major.minor.0`` (``^[1-9][0-9]*\.(0|[1-9][0-9]*)\.0$``), so the bare "4.0"
#: this used to emit could never validate (#623).
_REPORT_DEFINITION_VERSION = "2.0.0"

#: The calculation-group table's name. Quoted wherever it is referenced, because TMDL
#: requires single quotes around a name containing a space.
_TIME_INTELLIGENCE_TABLE = "Time Intelligence"

# fabric-cicd reads exactly this file from the root of the ``repository_directory``
# it is pointed at (``fabric_cicd.constants.PARAMETER_FILE_NAME``), so the artifact
# is emitted at the root of the Gold output — above the per-domain
# ``<Model>.SemanticModel`` folder, which fabric-cicd discovers recursively.
#: Hub-wide root artifact: fabric-cicd reads exactly one per `repository_directory`,
#: so every domain's Gold emit writes this same shared path. Public because
#: `cli/emit_gold.py` must declare it mergeable by the identical string (issue #664).
PARAMETER_ARTIFACT_PATH = "parameter.yml"


def _json(payload: object) -> str:
    return json.dumps(payload, indent=2, sort_keys=True) + "\n"


#: ``(kind, emitted target) -> rule IDs`` for the authored BPA exceptions (DD-238).
BpaIgnoreIndex = dict[tuple[str, str], tuple[str, ...]]


def _bpa_ignore_index(spec: DimensionalGoldSpec) -> BpaIgnoreIndex:
    index: dict[tuple[str, str], list[str]] = {}
    # Only BPA rules become the TMDL annotation: a catalogued practice (DD-240) is not a
    # rule Tabular Editor or Semantic Link Labs knows.
    for item in spec.bpa_ignores:
        if not is_bpa_rule(item.rule_id):
            continue
        index.setdefault((item.kind, item.target), []).append(item.rule_id)
    return {key: tuple(value) for key, value in index.items()}


def _dbt_table_sql(table: GoldTableSpec, physical: GoldPhysicalTablePlan) -> str:
    config = [
        f"materialized={_quoted(physical.materialization)}",
        f"schema={_quoted(table.schema_name)}",
    ]
    if physical.unique_key:
        keys = ", ".join(_quoted(item) for item in physical.unique_key)
        config.append(f"unique_key=[{keys}]")
        config.append("incremental_strategy='merge'")
    if physical.materialization == "incremental":
        # dbt's default ignores a new column on an incremental table: the Delta table
        # keeps its old columns while the semantic model declares the new one, and the
        # Direct Lake refresh fails far from the cause (DD-268's date keys are such
        # columns). Failing the build names the table to full-refresh.
        config.append("on_schema_change='fail'")
    lines = [
        "{{ config(",
        "    " + ",\n    ".join(config),
        ") }}",
        "",
        f"-- Gold profile: dimensional-powerbi-v1/{table.source_version}",
        f"-- Explicit role: {table.role.value}",
        f"-- Actual Silver source: {table.source_model}",
    ]
    if table.fact_grain:
        lines.append(f"-- Fact grain: {table.fact_grain}")
        lines.append(f"-- Fact type: {table.fact_type.value if table.fact_type else ''}")
    if table.bridge_grain:
        lines.append(f"-- Bridge grain: {table.bridge_grain}")
        lines.append(f"-- Allocation: {table.bridge_allocation}")
    lines.extend(
        [
            "",
            "with silver_source as (",
            f"    select * from {{{{ ref('{table.source_model}') }}}}",
            ")",
            "",
            "select",
        ]
    )
    for index, column in enumerate(table.columns):
        suffix = "," if index < len(table.columns) - 1 else ""
        lines.append(f"    {column.expression or column.source_name} as {column.name}{suffix}")
    lines.append("from silver_source")
    conditions: list[str] = []
    if physical.current_filter:
        conditions.append(physical.current_filter)
    if physical.materialization == "incremental" and physical.updated_at:
        operator = "where" if not conditions else "and"
        conditions.append(
            "{% if is_incremental() %}\n"
            f"{operator} {physical.updated_at} >= (\n"
            f"    select coalesce(max({physical.updated_at}), "
            "cast('1900-01-01' as timestamp)) from {{ this }}\n"
            ")\n"
            "{% endif %}"
        )
    if conditions:
        first = conditions[0]
        if first.startswith("{%"):
            lines.append(first)
        else:
            lines.append(f"where {first}")
            lines.extend(conditions[1:])
    return "\n".join(lines) + "\n"


def _dbt_current_sql(table: GoldTableSpec, physical: GoldPhysicalTablePlan) -> str:
    return (
        "{{ config(materialized='view', schema='"
        + table.schema_name
        + "') }}\n\n"
        + f"select * from {{{{ ref('{table.name}') }}}}\n"
        + "where is_current = 1\n"
    )


def _is_holiday_sql(
    holiday_source: str, boolean_type: str, false_literal: str, databricks: bool
) -> str:
    """The ``is_holiday`` select item for the calendar's holiday source.

    ``seed:<name>`` reads the hub seed joined in ``_holiday_join_sql``; ``none-...`` is FALSE
    on every day; any other source is NULL, because the generator cannot read it.
    """
    if holiday_seed_name(holiday_source) is not None:
        true_literal = "true" if databricks else f"cast(1 as {boolean_type})"
        return (
            f"    case when holiday.{HOLIDAY_SEED_DATE_COLUMN} is not null "
            f"then {true_literal} else {false_literal} end as is_holiday"
        )
    if holiday_source.startswith("none-"):
        return f"    {false_literal} as is_holiday"
    return f"    cast(null as {boolean_type}) as is_holiday"


def _holiday_join_sql(holiday_source: str, calendar_code: str = "") -> list[str]:
    """The join to a ``seed:<name>`` holiday source, or nothing for any other source.

    The seed's dates are made distinct first, so a date listed twice (two holidays on one
    day, or one holiday entered twice) cannot duplicate a calendar row. Only the profile's
    calendar code is read (DD-268 §6): the seed holds every locality's holidays.
    """
    seed = holiday_seed_name(holiday_source)
    if seed is None:
        return []
    column = HOLIDAY_SEED_DATE_COLUMN
    return [
        "left join (",
        f"    select distinct cast({column} as date) as {column}",
        f"    from {{{{ ref('{seed}') }}}}",
        f"    where {HOLIDAY_SEED_CODE_COLUMN} = '{calendar_code}'",
        ") as holiday",
        f"    on holiday.{column} = cast(date_day as date)",
    ]


def _holiday_coverage_tests(calendar: GoldCalendarSpec) -> list[dict]:
    """DD-268 §6: warn when the holiday seed lists no date in the calendar's last year.

    Every later year would read "no holiday", so a seed nobody extended shows in the build
    instead of as a wrong working-day count. Nothing for a calendar without a seed.
    """
    seed = holiday_seed_name(calendar.holiday_source)
    if seed is None:
        return []
    return [
        {
            "kairos_holiday_seed_covers_calendar": {
                "arguments": {
                    "seed": seed,
                    "calendar_code": calendar.holiday_calendar_code,
                    "last_year_start": f"{calendar.end_date[:4]}-01-01",
                },
                "config": {"severity": "warn"},
            }
        }
    ]


#: Physical widths of the country holiday table's text columns on Fabric. Databricks
#: ``string`` has none.
_HOLIDAY_TABLE_WIDTHS = {"country_code": 2, "holiday_name": 200, "source": 400}


def _dbt_holiday_table_sql(calendar: GoldCalendarSpec, adapter: str) -> str:
    """Render ``dim_public_holiday``: the hub seed of ``holidayTableSource``, typed.

    One row per country and holiday. ``country_code`` is trimmed and upper-cased so a
    lower-case seed row cannot read as a second country.
    """
    databricks = adapter == "databricks"

    def text(column: str, expression: str) -> str:
        width = _HOLIDAY_TABLE_WIDTHS[column]
        kind = "string" if databricks else f"varchar({width})"
        return f"    cast({expression} as {kind}) as {column}"

    return "\n".join(
        [
            "{{ config(materialized='table', schema='gold_shared') }}",
            "",
            "-- Public holidays per country (holidayTableSource). dim_date stays country-neutral;",
            "-- a business-day measure picks the country from this table.",
            "select",
            text("country_code", "upper(trim(country_code))") + ",",
            "    cast(holiday_date as date) as holiday_date,",
            text("holiday_name", "holiday_name") + ",",
            text("source", "source"),
            f"from {{{{ ref('{calendar.holiday_table_seed}') }}}}",
            "",
        ]
    )


def _holiday_table_model(calendar: GoldCalendarSpec) -> dict:
    """The ``_shared__gold_models.yml`` entry of ``dim_public_holiday`` and its tests.

    Unlike the calendar's warnings these fail the build: a country whose list misses a
    calendar year counts every day of that year as a working day, silently.
    """
    return {
        "name": HOLIDAY_TABLE,
        "description": (
            "Public holidays per country, one row per country and holiday, from the hub "
            f"seed {calendar.holiday_table_seed!r}. dim_date stays country-neutral."
        ),
        "meta": {
            "calendar_profile": calendar.resource_uri,
            "holiday_seed": calendar.holiday_table_seed,
        },
        "data_tests": [
            "kairos_holiday_table_unique",
            {
                "kairos_holiday_table_covers_calendar": {
                    "arguments": {
                        "first_year": int(calendar.start_date[:4]),
                        "last_year": int(calendar.end_date[:4]),
                    },
                }
            },
        ],
        "columns": [
            {
                "name": column.name,
                "description": column.description,
                "data_tests": [
                    "not_null",
                    *(["kairos_country_code_format"] if column.name == "country_code" else []),
                ],
            }
            for column in HOLIDAY_TABLE_COLUMNS
        ],
    }


def _dbt_calendar_sql(calendar: GoldCalendarSpec, adapter: str) -> str:
    """Render the governed calendar model for one adapter (#776).

    Adapter-branched, because not one of the four constructs this model needs has a single
    spelling both adapters accept:

    * ``dbt_utils.date_spine`` expands with a trailing ``ORDER BY``, and dbt-fabric's table
      materialization creates a view as an intermediate step -- T-SQL rejects ``ORDER BY``
      in a view without ``TOP``, so the model failed even though it declares
      ``materialized="table"``.
    * ``EXTRACT`` is not a T-SQL function; ``DATEPART`` is the spelling.
    * ``CAST(<date> AS VARCHAR)`` uses style 0 on T-SQL and yields ``Sep 09 2026``, so the
      ``replace(..., "-", "")`` that built the key removed nothing and the outer cast to
      ``bigint`` failed. On Databricks the same expression is invalid for the opposite
      reason -- ``varchar`` needs a length. ``date_key`` was broken on both adapters.
    * Fabric has no ``boolean``; the type is ``bit``.

    This is the same ``physical.adapter`` branch ``_ddl`` below already applies to this
    exact table -- which is how the DDL came to say ``is_holiday BIT`` while the dbt model
    said ``cast(null as boolean)``.
    """
    databricks = adapter == "databricks"
    start = _quoted(calendar.start_date)
    end = _quoted(calendar.end_date)
    if databricks:
        spine = [
            "with date_spine as (",
            "    {{ dbt_utils.date_spine(",
            "        datepart='day',",
            f'        start_date="cast({start} as date)",',
            f'        end_date="dateadd(day, 1, cast({end} as date))"',
            "    ) }}",
            ")",
        ]
    else:
        # The bounds are already `date.fromisoformat`-parsed and ordered upstream in
        # `policy_normalize`, so neither call can raise here. `date_spine`'s end is
        # exclusive and the Databricks branch adds a day to it, so the authored range is
        # inclusive of both bounds; `generate_series` is inclusive, hence `span.days`.
        span = date.fromisoformat(calendar.end_date) - date.fromisoformat(calendar.start_date)
        spine = [
            "with date_spine as (",
            f"    select dateadd(day, value, cast({start} as date)) as date_day",
            f"    from generate_series(0, {span.days})",
            ")",
        ]
    date_key = (
        "cast(date_format(date_day, 'yyyyMMdd') as bigint)"
        if databricks
        else "cast(convert(varchar(8), date_day, 112) as bigint)"
    )

    def _part(unit: str) -> str:
        return f"extract({unit} from date_day)" if databricks else f"datepart({unit}, date_day)"

    boolean_type = physical_canonical_type(
        adapter, CanonicalTypeSpec(CanonicalTypeKind.BOOLEAN)
    ).lower()
    false_literal = "false" if databricks else f"cast(0 as {boolean_type})"
    return "\n".join(
        [
            "{{ config(materialized='table', schema='gold_shared') }}",
            "",
            "-- Approved governed calendar; no date bounds are inferred.",
            *spine,
            "select",
            f"    {date_key} as date_key,",
            "    cast(date_day as date) as full_date,",
            f"    {_part('year')} as year_number,",
            f"    {_part('quarter')} as quarter_number,",
            f"    {_part('month')} as month_number,",
            # Month name needs a dialect function rather than a date part, and the macro
            # already dispatches it (DATENAME on T-SQL, DATE_FORMAT on Spark).
            '    {{ kairos_month_name("date_day") }} as month_name,',
            (
                "    date_format(date_day, 'yyyy-MM') as year_month,"
                if databricks
                # Style 23 is yyyy-mm-dd; varchar(7) keeps the year and month.
                else "    convert(varchar(7), date_day, 23) as year_month,"
            ),
            # dbt's cross-database macro (DD-268): dbt-fabric and Spark spell it differently.
            "    cast({{ dbt.date_trunc('month', 'date_day') }} as date) as month_start_date,",
            f"    {_part('day')} as day_of_month,",
            # ISO day of the week, Monday = 1 (#1206). Spark's dayofweek counts from Sunday;
            # T-SQL's weekday part depends on @@DATEFIRST, so it counts from 1900-01-01, a
            # Monday, as week_start_date below does.
            (
                "    ((dayofweek(date_day) + 5) % 7) + 1 as day_of_week,"
                if databricks
                else "    (((datediff(day, cast('19000101' as date), date_day) % 7) + 7) % 7) + 1"
                " as day_of_week,"
            ),
            (
                "    date_format(date_day, 'EEEE') as weekday_name,"
                if databricks
                else "    cast(datename(weekday, date_day) as varchar(30)) as weekday_name,"
            ),
            # ISO 8601 weeks, the only convention a profile may declare (#833). Spark's
            # weekofyear is ISO; T-SQL's plain `week` part is not, so it needs iso_week.
            (
                "    weekofyear(date_day) as week_number,"
                if databricks
                else "    datepart(iso_week, date_day) as week_number,"
            ),
            (
                "    cast(date_trunc('WEEK', date_day) as date) as week_start_date,"
                if databricks
                # 1900-01-01 was a Monday; the double modulo keeps earlier dates positive
                # and, unlike `datepart(weekday, ...)`, does not depend on @@DATEFIRST.
                else "    cast(dateadd(day, -(((datediff(day, cast('19000101' as date), "
                "date_day) % 7) + 7) % 7), date_day) as date) as week_start_date,"
            ),
            # The ISO year is the year of the week's Thursday, three days after its Monday:
            # 2021-01-03 is in week 53 of 2020. Built on week_start_date's expression, so
            # it does not depend on @@DATEFIRST either.
            (
                "    year(date_add(cast(date_trunc('WEEK', date_day) as date), 3)) as iso_year,"
                if databricks
                else "    year(dateadd(day, 3 - (((datediff(day, cast('19000101' as date), "
                "date_day) % 7) + 7) % 7), date_day)) as iso_year,"
            ),
            # DD-268 §4: days from the build's as-of date, in the calendar's zone. The SQL
            # is the same every build; the value is rendered when dbt runs.
            "    {{ dbt.datediff(kairos_as_of_date("
            f"{_quoted(calendar.time_zone)}), 'date_day', 'day') }}}} as day_offset,",
            f"    {calendar.fiscal_year_start_month} as fiscal_year_start_month,",
            f"    {_quoted(calendar.week_pattern)} as week_pattern,",
            f"    {_quoted(calendar.locale)} as calendar_locale,",
            f"    {_quoted(calendar.time_zone)} as calendar_time_zone,",
            f"    {_quoted(calendar.period_closure)} as period_closure_policy,",
            _is_holiday_sql(calendar.holiday_source, boolean_type, false_literal, databricks),
            "from date_spine",
            *_holiday_join_sql(calendar.holiday_source, calendar.holiday_calendar_code),
            "",
        ]
    )


#: DD-268 §3, `calendar.role-date-outside-engine-range`: the generic test in
#: `kairos_date_tests.sql`. It fails the build, because one value outside the range the
#: Power BI engine represents breaks every query on the column, whatever product reads it.
ENGINE_RANGE_TEST = "kairos_date_in_engine_range"


def _is_business_date(column: GoldColumnSpec) -> bool:
    """Whether *column* is a business date or timestamp the engine-range test covers.

    A timestamp's date key is left out: it is the timestamp's own day, so the timestamp's
    test covers it. Technical columns (audit, history) are written by the pipeline.
    """
    return (
        column.canonical_type.kind in {CanonicalTypeKind.DATE, CanonicalTypeKind.TIMESTAMP}
        and column.role == SilverColumnRole.BUSINESS.value
        and not date_key_source(column)
    )


def _schema_yaml(
    spec: DimensionalGoldSpec,
    physical: GoldPhysicalPlan,
) -> str:
    physical_by_name = {item.name: item for item in physical.tables}
    models: list[dict] = []
    for table in spec.tables:
        plan = physical_by_name[table.name]
        dated = {column.name for column in table.columns if _is_business_date(column)}
        columns = []
        for column in plan.columns:
            tests: list[str] = []
            if not column.nullable:
                tests.append("not_null")
            if column.name == plan.primary_key:
                tests.append("unique")
            if column.name in dated:
                tests.append(ENGINE_RANGE_TEST)
            columns.append(
                {
                    "name": column.name,
                    "description": column.comment or column.name,
                    "data_type": column.physical_type,
                    "tests": tests,
                }
            )
        models.append(
            {
                "name": table.name,
                "description": (
                    f"{table.role.value} product table sourced from "
                    f"{table.source_model}@{table.source_version}"
                ),
                "meta": {
                    "gold_profile": spec.profile.value,
                    "gold_profile_version": spec.profile_version,
                    "table_role": table.role.value,
                    "source_model": table.source_model,
                    "source_version": table.source_version,
                },
                "columns": columns,
            }
        )
    return yaml.safe_dump(
        {"version": 2, "models": models},
        sort_keys=False,
        allow_unicode=True,
    )


def _exposures_yaml(
    spec: DimensionalGoldSpec,
    physical: GoldPhysicalPlan,
) -> str:
    """Render one dbt ``exposures.yml`` declaring this domain's Power BI report (#630).

    Without a declared ``exposures:`` entry, dbt's lineage graph (``dbt docs
    generate``) stops at the last dbt model and never shows the downstream Power BI
    report/dataset that actually consumes it. One dashboard exposure is emitted per
    Gold domain here -- matching the one Power BI semantic model/report
    :func:`render_powerbi_artifacts` emits per domain -- ``depends_on`` every Gold
    model (plus the shared calendar, when approved) that report is built from.

    ``name``, ``description``, and ``depends_on`` are derived from the actual Gold
    physical plan. ``owner``, ``maturity``, and ``url`` have no authored source in
    kairos.yaml today (issue #630 deliberately keeps this additive rather than
    inventing a new authoring surface), so those three are sensible, deterministic
    placeholders: ``maturity: "medium"``, an owner e-mail on the non-routable
    ``.invalid`` TLD (RFC 2606) naming it clearly as a placeholder, and a
    deterministic (but not a real, navigable) ``app.powerbi.com`` URL keyed off the
    domain name via the same :func:`_guid` helper used for TMDL ``lineageTag``\\ s.
    """
    domain = spec.ontology_name
    model_name = "".join(item.capitalize() for item in domain.replace("-", "_").split("_"))
    depends_on = sorted(f"ref('{table.name}')" for table in spec.tables)
    if spec.calendar is not None and spec.calendar.approved:
        depends_on = sorted({*depends_on, "ref('dim_date')"})
    exposure = {
        "name": f"{domain}_gold_powerbi_report",
        "label": f"{model_name} (Power BI)",
        "type": "dashboard",
        "maturity": "medium",
        "url": f"https://app.powerbi.com/groups/me/reports/{_guid(f'{domain}.report')}",
        "description": (
            f"Power BI {spec.profile.value}/{spec.profile_version} report for the "
            f"{domain} Gold domain, built from {len(spec.tables)} Gold model(s) on "
            f"the {physical.adapter} adapter."
        ),
        "depends_on": depends_on,
        "owner": {
            "name": f"{domain} Gold owner",
            "email": f"{domain}-gold-owner@example.invalid",
        },
    }
    return yaml.safe_dump(
        {"version": 2, "exposures": [exposure]},
        sort_keys=False,
        allow_unicode=True,
    )


def gold_dbt_artifact_paths(spec, physical) -> set[str]:
    """Return every dbt path :func:`render_gold_dbt_artifacts` will produce.

    The compiler intersects rendered artifacts with ``_planned_artifact_paths``, so a
    Gold model that renders but is not planned is silently dropped before anything is
    written -- which is exactly why ``compile --emit`` never wrote the Gold dbt models
    the medallion ``dbt_project.yml`` was already configured to host (issue #665).
    Deriving both the planned set and the render-completeness check from this one
    function is what stops the two from drifting apart again.
    """
    paths = {physical.dbt_schema_artifact_path, physical.exposures_artifact_path}
    for table in physical.tables:
        paths.add(f"models/gold/{spec.ontology_name}/{table.name}.sql")
        if table.dual_current_name:
            paths.add(f"models/gold/{spec.ontology_name}/{table.dual_current_name}.sql")
    if spec.calendar is not None and spec.calendar.approved:
        paths.update(
            {
                "models/gold/shared/dim_date.sql",
                "models/gold/shared/_shared__gold_models.yml",
            }
        )
        if spec.calendar.holiday_table_seed:
            paths.add(f"models/gold/shared/{HOLIDAY_TABLE}.sql")
    return paths


def render_gold_dbt_artifacts(
    spec: DimensionalGoldSpec,
    physical: GoldPhysicalPlan,
) -> dict[str, str]:
    """Render governed dimensional dbt models from typed Gold plans."""
    physical_by_name = {item.name: item for item in physical.tables}
    artifacts: dict[str, str] = {}
    for table in spec.tables:
        plan = physical_by_name[table.name]
        path = f"models/gold/{spec.ontology_name}/{table.name}.sql"
        artifacts[path] = _dbt_table_sql(table, plan)
        if plan.dual_current_name:
            artifacts[f"models/gold/{spec.ontology_name}/{plan.dual_current_name}.sql"] = (
                _dbt_current_sql(table, plan)
            )
    if spec.calendar is not None and spec.calendar.approved:
        artifacts["models/gold/shared/dim_date.sql"] = _dbt_calendar_sql(
            spec.calendar, physical.adapter
        )
        if spec.calendar.holiday_table_seed:
            artifacts[f"models/gold/shared/{HOLIDAY_TABLE}.sql"] = _dbt_holiday_table_sql(
                spec.calendar, physical.adapter
            )
        artifacts["models/gold/shared/_shared__gold_models.yml"] = yaml.safe_dump(
            {
                "version": 2,
                "models": [
                    {
                        "name": "dim_date",
                        "description": "Approved governed calendar dimension.",
                        "meta": {
                            "calendar_profile": spec.calendar.resource_uri,
                            "calendar_approved": True,
                            "calendar_start": spec.calendar.start_date,
                            "calendar_end": spec.calendar.end_date,
                        },
                        # DD-268 §5. A warning: the toolkit runs no dbt, so a hub build is
                        # the first place this SQL is executed, and a defect in it should
                        # show without stopping every deploy.
                        "data_tests": [
                            {
                                "kairos_calendar_known_dates": {
                                    "arguments": {"expected": known_date_rows()},
                                    "config": {"severity": "warn"},
                                }
                            },
                            *_holiday_coverage_tests(spec.calendar),
                        ],
                        "columns": [
                            {
                                "name": column.name,
                                "description": column.description,
                                **(
                                    {"tests": ["not_null", "unique"]}
                                    if column.is_key or column.name == "full_date"
                                    else {}
                                    if column.nullable
                                    else {"tests": ["not_null"]}
                                ),
                            }
                            for column in CALENDAR_COLUMNS
                        ],
                    },
                    *(
                        [_holiday_table_model(spec.calendar)]
                        if spec.calendar.holiday_table_seed
                        else []
                    ),
                ],
            },
            sort_keys=False,
            allow_unicode=True,
        )
    artifacts[physical.dbt_schema_artifact_path] = _schema_yaml(spec, physical)
    artifacts[physical.exposures_artifact_path] = _exposures_yaml(spec, physical)
    return dict(sorted(artifacts.items()))


def _ddl(
    spec: DimensionalGoldSpec,
    physical: GoldPhysicalPlan,
) -> str:
    table_by_name = {item.name: item for item in spec.tables}
    lines = [
        f"-- Gold data product: {spec.profile.value}/{spec.profile_version}",
        f"-- Adapter: {physical.adapter}/{physical.adapter_version}",
        "-- Roles, grains, and source bindings are authored; none are inferred.",
        # One per distinct table schema, not one for the product: a multi-domain product
        # spans a `gold_<domain>` schema per participating domain (#744), and the physical
        # tables stay owned by the domain that binds them.
        *(
            f"CREATE SCHEMA IF NOT EXISTS {name};"
            for name in sorted({item.schema_name for item in physical.tables} or {spec.schema_name})
        ),
        "",
    ]
    for table in physical.tables:
        logical = table_by_name[table.name]
        lines.extend(
            [
                f"-- {logical.role.value.upper()}: {logical.name}",
                f"-- Silver: {logical.source_model}@{logical.source_version}",
            ]
        )
        if logical.shared:
            # The issue's explicit ask (#829): a reader of the DDL must be able to tell
            # where a table is built. Still declared rather than omitted -- the DDL
            # documents the shape this product reads, as it already does for dim_date --
            # but never presented as something this product's emit creates.
            # DD-266: a shared fact domain is read by several products too, so the comment
            # names what the table is rather than assuming a dimension.
            kind = (
                "Conformed dimension"
                if logical.role.value == "dimension"
                else f"Shared {logical.role.value}"
            )
            lines.append(
                f"-- {kind} owned by domain {logical.owner_domain!r}; "
                "built once there, read here."
            )
        if logical.fact_grain:
            lines.append(f"-- Grain: {logical.fact_grain}")
            lines.append(f"-- Fact type: {logical.fact_type.value}")
        if logical.bridge_grain:
            lines.append(f"-- Grain: {logical.bridge_grain}")
            lines.append(f"-- Allocation: {logical.bridge_allocation}")
        lines.append(f"CREATE TABLE {table.schema_name}.{table.name} (")
        for index, column in enumerate(table.columns):
            suffix = "," if index < len(table.columns) - 1 else ""
            nullable = "NULL" if column.nullable else "NOT NULL"
            lines.append(f"    {column.name} {column.physical_type} {nullable}{suffix}")
        close = ") USING DELTA;" if physical.adapter == "databricks" else ");"
        lines.extend([close, ""])
        if table.dual_current_name:
            lines.extend(
                [
                    (
                        f"CREATE VIEW {table.schema_name}.{table.dual_current_name} "
                        f"AS SELECT * FROM {table.schema_name}.{table.name}"
                    ),
                    "WHERE is_current = 1;",
                    "",
                ]
            )
    if spec.calendar is not None and spec.calendar.approved:
        text_type = "STRING" if physical.adapter == "databricks" else "VARCHAR(128)"
        boolean_type = "BOOLEAN" if physical.adapter == "databricks" else "BIT"
        calendar_close = ") USING DELTA;" if physical.adapter == "databricks" else ");"
        lines.extend(
            [
                "-- Approved calendar profile; population is generated by dbt.",
                "CREATE TABLE gold_shared.dim_date (",
                "    date_key BIGINT NOT NULL,",
                "    full_date DATE NOT NULL,",
                "    year_number INT NOT NULL,",
                "    quarter_number INT NOT NULL,",
                "    month_number INT NOT NULL,",
                f"    month_name {text_type} NOT NULL,",
                f"    year_month {text_type} NOT NULL,",
                "    month_start_date DATE NOT NULL,",
                "    day_of_month INT NOT NULL,",
                "    day_of_week INT NOT NULL,",
                f"    weekday_name {text_type} NOT NULL,",
                "    week_number INT NOT NULL,",
                "    week_start_date DATE NOT NULL,",
                "    iso_year INT NOT NULL,",
                "    day_offset INT NOT NULL,",
                "    fiscal_year_start_month INT NOT NULL,",
                f"    week_pattern {text_type} NOT NULL,",
                f"    calendar_locale {text_type} NOT NULL,",
                f"    calendar_time_zone {text_type} NOT NULL,",
                f"    period_closure_policy {text_type} NOT NULL,",
                f"    is_holiday {boolean_type} NULL",
                calendar_close,
                "",
            ]
        )
    return "\n".join(lines)


def _erd(spec: DimensionalGoldSpec, physical: GoldPhysicalPlan) -> str:
    physical_by_name = {item.name: item for item in physical.tables}
    lines = [
        *mermaid_frontmatter(),
        "erDiagram",
        mermaid_provenance_comment(),
        (
            f"    %% Gold product {spec.profile.value}/{spec.profile_version}; "
            f"adapter={physical.adapter}"
        ),
    ]
    for table in spec.tables:
        plan = physical_by_name[table.name]
        lines.append(f"    {table.name.upper()} {{")
        for column in plan.columns:
            marker = " PK" if column.name == plan.primary_key else ""
            lines.append(f"        {column.physical_type} {column.name}{marker}")
        lines.append("    }")
    if spec.calendar is not None and spec.calendar.approved:
        lines.extend(
            [
                "    DIM_DATE {",
                *(
                    f"        {_CALENDAR_ERD_TYPES[column.kind]} {column.name}"
                    f"{' PK' if column.is_key else ''}"
                    for column in CALENDAR_COLUMNS
                ),
                "    }",
            ]
        )
    # Calendar role edges live in `spec.relationships` since #792; they used to be
    # appended by a second loop over `spec.calendar.roles`, which would double-emit
    # them now. An inactive relationship is still real and stays on the diagram.
    #
    # Both ends come from the product (DD-241): the parent end from whether the fact's key
    # column may be null, the child end from the relationship's own cardinality -- the
    # same value the TMDL relationship is rendered from. A calendar role relates through a
    # column of its fact like any other edge: the bound date, or a timestamp's date key
    # (DD-268), which is as nullable as the timestamp.
    nullable = {
        (table.name, column.name): column.nullable
        for table in spec.tables
        for column in table.columns
    }
    for relationship in spec.relationships:
        label = relationship.role_name or relationship.name
        suffix = "" if relationship.is_active else " (inactive)"
        edge = er_edge(
            parent_required=not nullable.get(
                (relationship.source_table, relationship.source_column), True
            ),
            one_to_one=relationship.cardinality == "one-to-one",
        )
        lines.append(
            f"    {relationship.target_table.upper()} {edge} "
            f"{relationship.source_table.upper()} : "
            f'"{label}{suffix}"'
        )
    return "\n".join(lines) + "\n"


def _platform(display_name: str, *, artifact_type: str = "SemanticModel") -> str:
    """Render a Fabric item's Git-integration descriptor.

    ``logicalId`` is derived from the item's own name *and* type (#623), so the
    report and the semantic model get distinct, deterministic ids. They previously
    both carried the all-zero placeholder: schema-valid (the schema constrains
    logicalId to a string and nothing more), but it makes two items in the same
    project indistinguishable to anything keying on it, and re-emission cannot be
    told apart from a genuinely new item.
    """
    return _json(
        {
            "$schema": _PLATFORM_SCHEMA,
            "config": {
                "logicalId": _guid(f"{display_name}.{artifact_type}"),
                "version": "2.0",
            },
            "metadata": {"displayName": display_name, "type": artifact_type},
        }
    )


def _pbism() -> str:
    """Semantic-model definition marker (``definition.pbism``)."""
    return _json({"$schema": _PBISM_SCHEMA, "version": "4.2", "settings": {}})


def _pbip(model_name: str) -> str:
    """Top-level Power BI project file.

    Power BI Desktop opens a *report*, not a semantic model, so the project
    file points at the sibling ``.Report`` folder; that report in turn binds to
    the semantic model by relative path (see :func:`_pbir`).
    """
    return _json(
        {
            "$schema": _PBIP_SCHEMA,
            "version": "1.0",
            "artifacts": [{"report": {"path": f"{model_name}.Report"}}],
            "settings": {"enableAutoRecovery": True},
        }
    )


def _pbir(model_name: str) -> str:
    """Report definition properties binding the report to the local model."""
    return _json(
        {
            "$schema": _PBIR_SCHEMA,
            "version": "4.0",
            "datasetReference": {"byPath": {"path": f"../{model_name}.SemanticModel"}},
        }
    )


def _blank_report(model_name: str) -> dict[str, str]:
    """A single-blank-page PBIR report definition.

    Kairos generates the semantic model, not the visuals — this exists only so
    the project is openable, giving an author an empty canvas already bound to
    the generated model. Blank on purpose (DD-236, #830): the insight brief is the
    report deliverable, and pages belong to the BI engineer's own report item.
    Deterministic page name so re-projection is a no-op.
    """
    page = _guid(f"{model_name}.Report/page")
    return {
        # No `layoutOptimization`: report/2.0.0 dropped the property and forbids
        # extras, so carrying it over from 1.0.0 would invalidate the file.
        "definition/report.json": _json(
            {
                "$schema": _REPORT_SCHEMA,
                "themeCollection": {"baseTheme": _BASE_THEME},
            }
        ),
        "definition/version.json": _json(
            {
                "$schema": _REPORT_VERSION_SCHEMA,
                "version": _REPORT_DEFINITION_VERSION,
            }
        ),
        "definition/pages/pages.json": _json(
            {
                "$schema": _PAGES_SCHEMA,
                "pageOrder": [page],
                "activePageName": page,
            },
        ),
        f"definition/pages/{page}/page.json": _json(
            {
                "$schema": _PAGE_SCHEMA,
                "name": page,
                "displayName": "Page 1",
                "displayOption": "FitToPage",
                "height": 720,
                "width": 1280,
            }
        ),
    }


def _model_tmdl(spec: DimensionalGoldSpec, physical: GoldPhysicalPlan) -> str:
    locale = (
        spec.calendar.locale if spec.calendar is not None and spec.calendar.approved else "en-US"
    )
    time_enabled = int(spec.calendar is not None and spec.calendar.approved)
    has_calendar = spec.calendar is not None and spec.calendar.approved
    return "\n".join(
        [
            "model Model",
            f"\tculture: {locale}",
            "\tdefaultPowerBIDataSourceVersion: powerBI_V3",
            f"\tsourceQueryCulture: {locale}",
            # #791. The engine refuses to create *any* calculation group unless the model
            # discourages implicit measures, so this is coupled to what gates emitting a
            # group at all -- the calendar, or an authored group (#1113) -- not an
            # independent preference.
            *(("\tdiscourageImplicitMeasures",) if has_calendar or spec.calculation_groups else ()),
            "\tdataAccessOptions",
            "\t\tlegacyRedirects",
            "\t\treturnErrorValuesAsNull",
            "",
            f'\tannotation Kairos_GoldProfile = "{spec.profile.value}"',
            f'\tannotation Kairos_GoldProfileVersion = "{spec.profile_version}"',
            f'\tannotation Kairos_Adapter = "{physical.adapter}"',
            f"\tannotation __PBI_TimeIntelligenceEnabled = {time_enabled}",
            *ignore_annotation(_bpa_ignore_index(spec).get(("model", ""), ()), indent="\t"),
            "",
            *(f"ref table {table.name}" for table in spec.tables),
            # A calculation group is a table and needs its own `ref` for the engine to
            # discover `calculationGroups/time-intelligence.tmdl`, exactly as #619 found
            # for the ordinary tables.
            *(
                ("ref table dim_date", f"ref table '{_TIME_INTELLIGENCE_TABLE}'")
                if has_calendar
                else ()
            ),
            *(
                (f"ref table {HOLIDAY_TABLE}",)
                if has_calendar and spec.calendar.holiday_table_seed
                else ()
            ),
            # #1113: parameters and authored calculation groups are tables too.
            *(f"ref table {_tmdl_name(item.table_name)}" for item in spec.parameters),
            *(f"ref table {_tmdl_name(item.display_name)}" for item in spec.calculation_groups),
            # DD-263: hidden grant tables and security lookup copies.
            *(f"ref table {name}" for name in security_table_names(spec)),
            *(
                (f"ref expression '{_DIRECT_LAKE_EXPRESSION_NAME}'",)
                if physical.semantic_mode == "directLake"
                else ()
            ),
            "",
        ]
    )


def _direct_lake_expression_tmdl(connection: GoldDirectLakeConnectionSpec | None) -> str:
    """Render the shared OneLake named expression every Direct Lake partition needs.

    Direct Lake mode has no per-table connection string -- every partition resolves
    its data through this one M expression's `AzureStorage.DataLake` call, pointed
    at the released environment's workspace/lakehouse (#619 Bug 4). A hub that declares
    no connection gets the unresolved placeholder, which the deploy rewrites (DD-255).
    """
    onelake_url = _onelake_url(connection.default) if connection else UNRESOLVED_ONELAKE_URL
    return "\n".join(
        [
            f"expression '{_DIRECT_LAKE_EXPRESSION_NAME}' =",
            "\t\tlet",
            f'\t\t\tSource = AzureStorage.DataLake("{onelake_url}", [HierarchicalNavigation=true])',
            "\t\tin",
            "\t\t\tSource",
            f"\tlineageTag: {_guid(_DIRECT_LAKE_EXPRESSION_NAME)}",
            "\tannotation PBI_ResultType = Table",
            "",
        ]
    )


def _onelake_url(environment: GoldDirectLakeEnvironmentSpec) -> str:
    """Return one environment's OneLake root, as it appears verbatim in the TMDL.

    Single source of truth for the string fabric-cicd has to find and replace: the
    named expression and the deploy-time parameterisation must agree byte for byte,
    or the rewrite silently misses and the model stays pointed at the old workspace.
    """
    return (
        f"https://onelake.dfs.fabric.microsoft.com/{environment.workspace_id}/"
        f"{environment.item_id}"
    )


def _direct_lake_parameter_yaml(connection: GoldDirectLakeConnectionSpec | None) -> str:
    """Render the deploy-time parameterisation for a Direct Lake semantic model.

    Direct Lake resolves every partition through one named expression whose OneLake
    URL embeds a specific workspace and lakehouse, so without this the emitted model
    is pinned to whichever environment was default at emit time and cannot be
    promoted (#623). `GoldDirectLakeConnectionSpec` already documents itself as
    "every environment a released Direct Lake semantic model may be promoted into";
    this is what makes that true.

    One entry, on the whole URL rather than on the two GUIDs separately: fabric-cicd
    performs a literal substring replacement over every file of an in-scope item, and
    a bare GUID can also appear in a lineageTag or annotation, where rewriting it
    would be wrong.

    Without a connection (DD-255) the entry finds the unresolved placeholder and declares
    no environment: `apply-gold-connection --from-dbt-target` adds the one being deployed.
    """
    if connection is None:
        find_value, replace_value = UNRESOLVED_ONELAKE_URL, {}
    else:
        find_value = _onelake_url(connection.default)
        replace_value = {item.name: _onelake_url(item) for item in connection.environments}
    entries = [
        {
            "find_value": find_value,
            "replace_value": replace_value,
            "item_type": "SemanticModel",
        }
    ]
    header = _parameter_header(
        "the OneLake binding of this Direct Lake semantic model",
        connection.default_environment if connection else None,
    )
    return header + yaml.safe_dump(
        {"find_replace": entries},
        sort_keys=False,
        default_flow_style=False,
        allow_unicode=True,
    )


def _parameter_header(subject: str, default_environment: str | None) -> str:
    """Shared preamble for both parameterisation files."""
    if default_environment is None:
        origin = [
            f"# fabric-cicd deploy-time parameterisation for {subject}.",
            "# The hub declares no environment (DD-255): the TMDL carries an unresolved",
            "# placeholder, and the dataplatform's deploy adds each environment from its",
            "# dbt target (`apply-gold-connection --from-dbt-target`).",
        ]
    else:
        origin = [
            f"# fabric-cicd deploy-time parameterisation for {subject},",
            "# authored in kairos.yaml. The emitted TMDL carries the "
            f"{default_environment} values.",
        ]
    return "\n".join(
        [
            "# Generated by the Kairos Gold projector - do not edit.",
            *origin,
            "# Keep this file at the root of the fabric-cicd repository_directory.",
            "",
        ]
    )


def _parameter_yaml(connection: GoldDatabricksConnectionSpec | None) -> str:
    """Render the fabric-cicd deploy-time parameterisation for the connection.

    ``fabric_cicd.FabricWorkspace(environment=...)`` selects one key from each
    ``replace_value`` mapping and applies a literal substring replacement over every
    file of an in-scope item (``fabric_cicd.fabric_workspace._replace_parameters``).
    ``find_value`` is therefore the default environment's value as it appears in the
    emitted TMDL, and each ``replace_value`` key is a target environment. An
    environment absent from the mapping is skipped, which is why the default
    environment's values must be deployable as emitted.
    """
    if connection is None:
        # DD-255: the hub declares no environment; the deploy adds the target's.
        entries = [
            {"find_value": value, "replace_value": {}, "item_type": "SemanticModel"}
            for value in (UNRESOLVED_DATABRICKS_HOSTNAME, UNRESOLVED_DATABRICKS_HTTP_PATH)
        ]
        return _parameter_header(
            "the Databricks directQuery partitions of this semantic model", None
        ) + yaml.safe_dump(
            {"find_replace": entries},
            sort_keys=False,
            default_flow_style=False,
            allow_unicode=True,
        )
    entries = [
        {
            "find_value": getattr(connection.default, field),
            "replace_value": {item.name: getattr(item, field) for item in connection.environments},
            "item_type": "SemanticModel",
        }
        for field in ("server_hostname", "http_path")
    ]
    header = "\n".join(
        [
            "# Generated by the Kairos Gold projector - do not edit.",
            "# fabric-cicd deploy-time parameterisation for the Databricks directQuery",
            "# partitions of this semantic model, authored in kairos.yaml under",
            "# gold.databricks_connection. The emitted TMDL carries the "
            f"{connection.default_environment} values.",
            "# Keep this file at the root of the fabric-cicd repository_directory.",
            "",
        ]
    )
    return header + yaml.safe_dump(
        {"find_replace": entries},
        sort_keys=False,
        default_flow_style=False,
        allow_unicode=True,
    )


#: `measureDataType` -> TMDL `dataType` (DD-238). Currency is a fixed decimal and a
#: percentage a double; the format string, not the type, is what shows the symbol.
_MEASURE_TMDL_TYPES = {
    "string": "string",
    "boolean": "boolean",
    "int64": "int64",
    "decimal": "decimal",
    "currency": "decimal",
    "double": "double",
    "percentage": "double",
    "datetime": "dateTime",
}


def _measure_header(measure: GoldMeasureSpec) -> list[str]:
    """Render `measure '<name>' = <DAX>`, fencing a multi-line expression (DD-238).

    Written inline, a multi-line expression put its second line at an indent TMDL reads
    as a property, so the model failed to parse or parsed wrongly. A ``` fence keeps the
    body verbatim. A single-line expression stays inline, byte-identical.
    """
    name = measure.name.replace("'", "''")
    expression = measure.expression.replace("\r\n", "\n").strip("\n")
    if "\n" not in expression:
        return [f"\tmeasure '{name}' = {expression}"]
    body = [f"\t\t\t{line}" if line.strip() else "" for line in expression.split("\n")]
    return [f"\tmeasure '{name}' = ```", *body, "\t\t\t```"]


def _expression_property(keyword: str, expression: str, *, depth: int) -> list[str]:
    """Render ``<keyword> = <DAX>`` at *depth* tabs, fencing a multi-line expression.

    An expression property runs until the next line at its own depth or shallower, so
    the caller must make it the object's last property.
    """
    indent = "\t" * depth
    text = expression.replace("\r\n", "\n").strip("\n")
    if "\n" not in text:
        return [f"{indent}{keyword} = {text}"]
    body = [f"{indent}\t\t{line}" if line.strip() else "" for line in text.split("\n")]
    return [f"{indent}{keyword} = ```", *body, f"{indent}\t\t```"]


def _measure_lines(measure: GoldMeasureSpec, table_name: str, ignores: BpaIgnoreIndex) -> list[str]:
    return [
        f"\t/// {_tmdl_text(measure.definition)}",
        *_measure_header(measure),
        *(
            [f"\t\tdataType: {_MEASURE_TMDL_TYPES[measure.data_type]}"]
            if measure.data_type in _MEASURE_TMDL_TYPES
            else []
        ),
        f"\t\tformatString: {measure.format_string}",
        f"\t\tdisplayFolder: {measure.folder}",
        f"\t\tlineageTag: {_guid(f'{table_name}.{measure.measure_id}')}",
        f'\t\tannotation Kairos_Lifecycle = "{measure.lifecycle.value}"',
        "\t\tannotation Kairos_DataValidatedByProjection = false",
        *ignore_annotation(ignores.get(("measure", measure.measure_id), ()), indent="\t\t"),
        # #1113: a dynamic format string. Last, because it is an expression property.
        *(
            _expression_property(
                "formatStringDefinition", measure.format_string_expression, depth=2
            )
            if measure.format_string_expression
            else []
        ),
        "",
    ]


def _table_tmdl(
    table: GoldTableSpec,
    physical: GoldPhysicalTablePlan,
    product: GoldPhysicalPlan,
    measures: tuple[GoldMeasureSpec, ...],
    connection: GoldDatabricksConnectionSpec | None,
    *,
    ignores: BpaIgnoreIndex | None = None,
) -> str:
    ignores = ignores or {}
    lines = [
        f"table {table.name}",
        f"\tlineageTag: {_guid(table.name)}",
        f'\tannotation Kairos_TableRole = "{table.role.value}"',
        f'\tannotation Kairos_SilverBinding = "{table.source_model}@{table.source_version}"',
        *ignore_annotation(ignores.get(("table", table.name), ()), indent="\t"),
        "",
    ]
    for measure in measures:
        lines.extend(_measure_lines(measure, table.name, ignores))
    for column in physical.columns:
        # `isKey` only where the key is provably unique: a dimension or bridge whose
        # primary key is the Silver surrogate. `_primary_key` falls back to "first
        # non-nullable column, else first column", which on a fact can land on a repeated
        # value -- and Power BI rejects a non-unique `isKey` at refresh, not at
        # validation, so that failure surfaces in the workspace rather than in CI.
        is_key = (
            column.name == physical.primary_key
            and column.role == "surrogate-join-key"
            and table.role in {GoldTableRole.DIMENSION, GoldTableRole.BRIDGE}
        )
        # The ontology's `rdfs:comment`, carried through Silver as the column
        # description. Descriptions are the ontology's best asset for a report author --
        # they surface in Desktop's field-list tooltip -- and they already reached the
        # physical plan; only the emit was missing (#744).
        if column.comment:
            lines.append(f"\t/// {_tmdl_text(column.comment)}")
        lines.extend(
            [
                f"\tcolumn {column.name}",
                f"\t\tdataType: {column.tmdl_type}",
                *(["\t\tisKey"] if is_key else []),
                *(["\t\tisHidden"] if column.hidden else []),
                f"\t\tlineageTag: {_guid(f'{table.name}.{column.name}')}",
                f"\t\tsourceColumn: {column.name}",
                "\t\tsummarizeBy: none",
                *ignore_annotation(
                    ignores.get(("column", f"{table.name}.{column.name}"), ()), indent="\t\t"
                ),
                "",
            ]
        )
    lines.extend(_partition(table.name, table.schema_name, product, connection))
    return "\n".join(lines)


#: Canonical calendar kind -> TMDL dataType. Kept here rather than on CalendarColumn
#: because the DDL and the ERD need different spellings of the same kind.
_CALENDAR_TMDL_TYPES = {
    "int64": "Int64",
    "int32": "Int64",
    "date": "DateTime",
    "string": "String",
    "boolean": "Boolean",
}

#: Same kinds, in the Mermaid erDiagram spellings the rest of the ERD already uses.
_CALENDAR_ERD_TYPES = {
    "int64": "BIGINT",
    "int32": "INT",
    "date": "DATE",
    "string": "VARCHAR",
    "boolean": "BOOLEAN",
}


def _date_tmdl(
    calendar: GoldCalendarSpec,
    product: GoldPhysicalPlan,
    connection: GoldDatabricksConnectionSpec | None,
    *,
    ignores: BpaIgnoreIndex | None = None,
) -> str:
    ignores = ignores or {}
    lines = [
        "table dim_date",
        f"\tlineageTag: {_guid('dim_date')}",
        "\tdataCategory: Time",
        f'\tannotation Kairos_CalendarApproval = "{"approved" if calendar.approved else "draft"}"',
        f'\tannotation Kairos_CalendarBounds = "{calendar.start_date}/{calendar.end_date}"',
        *ignore_annotation(ignores.get(("table", "dim_date"), ()), indent="\t"),
        "",
    ]
    # Every declared calendar column, not the two this table used to expose. With only
    # `date_key` and `full_date` here, `dim_date.month_number` was genuinely absent from
    # the semantic model, so insight coverage was right to reject it -- the emitter was
    # under-declaring the table, not the checker under-resolving it (#747).
    for column in CALENDAR_COLUMNS:
        # A TMDL description precedes the object it describes, at the object's own
        # indent -- the same shape `_table_tmdl` renders. Placed after `sourceColumn:`
        # inside the body it is an unparseable line: the TOM serializer rejects the
        # whole model ("Unexpected line type: Empty!") and Fabric cannot load it.
        lines.append(f"\t/// {column.description}")
        lines.append(f"\tcolumn {column.name}")
        lines.append(f"\t\tdataType: {_CALENDAR_TMDL_TYPES[column.kind]}")
        # DD-238: the key is the DateTime column the role relationships join, which is
        # what makes this a date table. On `date_key` (Int64) it was not one.
        if column.marks_date_table:
            lines.append("\t\tisKey")
        # Seeded like every other table's columns, so a calendar column is the same
        # object across emits rather than a new one each time.
        lines.append(f"\t\tlineageTag: {_guid(f'dim_date.{column.name}')}")
        lines.append(f"\t\tsourceColumn: {column.name}")
        if column.sort_by:
            lines.append(f"\t\tsortByColumn: {column.sort_by}")
        # Year and month numbers are attributes, not quantities: summed, they are noise.
        lines.append("\t\tsummarizeBy: none")
        lines.extend(
            ignore_annotation(
                ignores.get(("column", f"dim_date.{column.name}"), ()), indent="\t\t"
            )
        )
        lines.append("")
    lines.extend(_calendar_hierarchies())
    lines.extend(_partition("dim_date", "gold_shared", product, connection))
    return "\n".join(lines)


def _holiday_table_tmdl(
    product: GoldPhysicalPlan,
    connection: GoldDatabricksConnectionSpec | None,
    *,
    ignores: BpaIgnoreIndex | None = None,
) -> str:
    """The country holiday table: no relationships, by design.

    A relationship to ``dim_date`` would make it a snowflake of the calendar and filter
    nothing a business-day measure needs; the measure names the country and reads the
    dates itself, as ``NETWORKDAYS``' holiday table.
    """
    ignores = ignores or {}
    lines = [
        f"table {HOLIDAY_TABLE}",
        f"\tlineageTag: {_guid(HOLIDAY_TABLE)}",
        *ignore_annotation(ignores.get(("table", HOLIDAY_TABLE), ()), indent="\t"),
        "",
    ]
    for column in HOLIDAY_TABLE_COLUMNS:
        lines.append(f"\t/// {column.description}")
        lines.append(f"\tcolumn {column.name}")
        lines.append(f"\t\tdataType: {_CALENDAR_TMDL_TYPES[column.kind]}")
        lines.append(f"\t\tlineageTag: {_guid(f'{HOLIDAY_TABLE}.{column.name}')}")
        lines.append(f"\t\tsourceColumn: {column.name}")
        lines.append("\t\tsummarizeBy: none")
        lines.extend(
            ignore_annotation(
                ignores.get(("column", f"{HOLIDAY_TABLE}.{column.name}"), ()), indent="\t\t"
            )
        )
        lines.append("")
    lines.extend(_partition(HOLIDAY_TABLE, "gold_shared", product, connection))
    return "\n".join(lines)


#: The drill paths of `dim_date` (DD-268 §5). Direct Lake creates no automatic date
#: hierarchy, so without these a date field cannot be drilled from year to day. Names are
#: base-language, like the calendar's names.
CALENDAR_HIERARCHIES: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    (
        "Calendar",
        (
            ("Year", "year_number"),
            ("Quarter", "quarter_number"),
            ("Month", "month_name"),
            ("Day", "day_of_month"),
        ),
    ),
    (
        "ISO Week",
        (("ISO Year", "iso_year"), ("Week", "week_number"), ("Date", "full_date")),
    ),
)


def _calendar_hierarchies() -> list[str]:
    lines: list[str] = []
    for name, levels in CALENDAR_HIERARCHIES:
        lines.append(f"\thierarchy {_tmdl_name(name)}")
        lines.append(f"\t\tlineageTag: {_guid(f'dim_date.hierarchy.{name}')}")
        lines.append("")
        for level, column in levels:
            lines.append(f"\t\tlevel {_tmdl_name(level)}")
            lines.append(f"\t\t\tlineageTag: {_guid(f'dim_date.hierarchy.{name}.{level}')}")
            lines.append(f"\t\t\tcolumn: {column}")
            lines.append("")
    return lines


#: A bidirectional edge is a recorded DD-238 decision -- the bridge default or an authored
#: `goldRelationshipCrossFilter` -- so the rule asking a human to check it has been met.
_CHECKED_BIDIRECTIONAL = ("CHECK_IF_BI-DIRECTIONAL_AND_MANY-TO-MANY_RELATIONSHIPS_ARE_VALID",)


def _cardinality_lines(cardinality: str) -> list[str]:
    """Render an edge's cardinality where it departs from TOM's many-to-one default."""
    source, _, target = cardinality.partition("-to-")
    lines = []
    if source == "one":
        lines.append("\tfromCardinality: one")
    if target == "many":
        lines.append("\ttoCardinality: many")
    return lines


def _relationships_tmdl(spec: DimensionalGoldSpec) -> str:
    """Render the shaped relationship set.

    Pure rendering since #792: the calendar role edges used to be invented here,
    which kept them out of `spec.relationships` and so out of reach of anything
    reasoning over the graph. `guid_seed` preserves their original names, because in
    Fabric a renamed relationship is a new object, not an edit.
    """
    ignores = _bpa_ignore_index(spec)
    lines: list[str] = []
    for relationship in spec.relationships:
        seed = relationship.guid_seed or (relationship.name + relationship.source_table)
        edge = (
            f"{relationship.source_table}.{relationship.source_column} -> "
            f"{relationship.target_table}.{relationship.target_column}"
        )
        lines.extend(
            [
                f"relationship {_guid(seed)}",
                # Only the surplus paths are annotated, so a model that never had an
                # ambiguity keeps exactly the bytes it had before.
                *([] if relationship.is_active else ["\tisActive: false"]),
                # TOM defaults are many-to-one and single direction; only a departure is
                # written, so a model without bridges keeps exactly its bytes (DD-238).
                *_cardinality_lines(relationship.cardinality),
                *(
                    ["\tcrossFilteringBehavior: bothDirections"]
                    if relationship.bidirectional
                    else []
                ),
                (f"\tfromColumn: {relationship.source_table}.{relationship.source_column}"),
                (f"\ttoColumn: {relationship.target_table}.{relationship.target_column}"),
                *ignore_annotation(
                    (
                        *ignores.get(("relationship", edge), ()),
                        *(_CHECKED_BIDIRECTIONAL if relationship.bidirectional else ()),
                    ),
                    indent="\t",
                ),
                "",
            ]
        )
    return "\n".join(lines)


def _perspectives_tmdl(spec: DimensionalGoldSpec) -> str:
    """Render each perspective with its tables' columns and measures as members.

    A bare `perspectiveTable` carries no member, and Tabular Editor's Best Practice
    Analyzer -- run against the acme model for DD-238 -- reported the perspective as
    having no objects at all (PERSPECTIVES_WITH_NO_OBJECTS). Desktop writes perspectives
    the same explicit way, so a perspective now lists every column and emitted measure of
    each table it declares.
    """
    columns = {table.name: [column.name for column in table.columns] for table in spec.tables}
    measures: dict[str, list[str]] = {}
    for measure in spec.measures:
        if measure.emitted:
            measures.setdefault(measure.home_table, []).append(measure.name)
    lines: list[str] = []
    for name, tables in spec.perspectives:
        lines.extend(
            [
                f"perspective '{name}'",
                "\tannotation Kairos_SecurityBoundary = false",
                "",
            ]
        )
        for table in tables:
            lines.append(f"\tperspectiveTable {table}")
            lines.extend(f"\t\tperspectiveColumn {column}" for column in columns.get(table, ()))
            lines.extend(
                "\t\tperspectiveMeasure '{}'".format(measure.replace("'", "''"))
                for measure in measures.get(table, ())
            )
            lines.append("")
    return "\n".join(lines)


#: The time-intelligence calculation items, in the order a report author reads them. The
#: ordinal is emitted explicitly and drives `sortByColumn: Ordinal`, so the group sorts
#: chronologically instead of alphabetically (which would read Current, MTD, QTD, YTD).
#
#: #1098: every number needs a comparison, and a confirmed insight names one (`prior
#: month`). The comparison items apply to every measure, so a hub does not author N near-
#: identical "X PM" measures -- which it could not anyway: a measure naming
#: `dim_date[full_date]` in DATEADD counts the calendar as a second home table. The two
#: percentage items carry their own format string; the others keep the measure's.
_PRIOR_MONTH = "CALCULATE(SELECTEDMEASURE(), DATEADD('dim_date'[full_date], -1, MONTH))"
_PRIOR_YEAR = "CALCULATE(SELECTEDMEASURE(), DATEADD('dim_date'[full_date], -1, YEAR))"
_PRIOR_QUARTER = "CALCULATE(SELECTEDMEASURE(), DATEADD('dim_date'[full_date], -1, QUARTER))"
_TWO_YEARS_AGO = "CALCULATE(SELECTEDMEASURE(), DATEADD('dim_date'[full_date], -2, YEAR))"
_TIME_INTELLIGENCE_ITEMS: tuple[tuple[str, str, str], ...] = (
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


def time_intelligence_precedence(calculation_groups) -> int:
    """The precedence of the generated Time Intelligence group (#1175, DD-268 §5).

    One above the highest authored group, so Time Intelligence is applied first: its items
    shift the calendar filter, and an authored group (a date basis, say) then reads the
    shifted period. At precedence 0, below every authored group, a date-basis group that
    replaced the calendar filter ran before it, and prior-period items returned the
    current period. 0 when the product authors no group, which is the engine's default.
    """
    authored = [group.precedence for group in calculation_groups]
    return max(authored) + 1 if authored else 0


def _tmdl_name(name: str) -> str:
    """A TMDL object name, quoted when it is not a bare identifier."""
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        return name
    return "'" + name.replace("'", "''") + "'"


def _time_intelligence_tmdl(calendar: GoldCalendarSpec, precedence: int = 0) -> str:
    """Render the time-intelligence calculation group as a loadable TOM object.

    A calculation group is a table, and the engine enforces three things a bare list of
    `calculationItem`s does not satisfy (#790):

    * it carries **1-2 data columns** -- the name column the user picks from and the
      ordinal that sorts it. Emitting only the items produced a table with *zero*
      columns;
    * the name column sorts by the ordinal, so the items read chronologically;
    * it has a partition, of the `calculationGroup` source type.

    None of that is visible to the bundled gate: `tmdl_validate` only runs
    `TmdlSerializer.DeserializeDatabaseFromFolder`, and a column-less calculation group
    deserializes cleanly. The service rejects it at create time instead, with
    "The total number of data columns inside the calculation group table 'Time
    Intelligence' is 0, while calculation group table only supports 1 or 2 data columns."
    """
    lines = [
        f"table '{_TIME_INTELLIGENCE_TABLE}'",
        f"\tlineageTag: {_guid('time-intelligence')}",
        '\tannotation Kairos_CalendarProfile = "approved"',
        "",
        "\tcalculationGroup",
    ]
    if precedence:
        lines.append(f"\t\tprecedence: {precedence}")
    for ordinal, (name, expression, format_string) in enumerate(_TIME_INTELLIGENCE_ITEMS):
        lines.append(f"\t\tcalculationItem {_tmdl_name(name)} = {expression}")
        lines.append(f"\t\t\tordinal: {ordinal}")
        # An expression property runs until the next line at its own depth or shallower,
        # so it must be the item's last property: TOM rejected an `ordinal:` after it.
        if format_string:
            lines.append(f'\t\t\tformatStringDefinition = "{format_string}"')
        lines.append("")
    lines.extend(
        [
            "\tcolumn 'Time Calculation'",
            "\t\tdataType: string",
            f"\t\tlineageTag: {_guid('time-intelligence.name')}",
            "\t\tsourceColumn: Name",
            "\t\tsortByColumn: Ordinal",
            "\t\tsummarizeBy: none",
            "",
            "\tcolumn Ordinal",
            "\t\tdataType: int64",
            "\t\tformatString: 0",
            "\t\tisHidden",
            f"\t\tlineageTag: {_guid('time-intelligence.ordinal')}",
            "\t\tsourceColumn: Ordinal",
            "\t\tsummarizeBy: sum",
            "",
            f"\tpartition '{_TIME_INTELLIGENCE_TABLE}' = calculationGroup",
            "\t\tmode: import",
            "",
        ]
    )
    return "\n".join(lines)


#: The rules every parameter table is an exception to, recorded on the table itself
#: (#1113, DD-262). The exception is per shape, not "calculated tables allowed": a
#: parameter table is a constant the engine computes from its own DAX, reading no Direct
#: Lake data, and it is disconnected by design -- a relationship would filter it.
_PARAMETER_BPA_EXCEPTIONS = (
    "ENSURE_TABLES_HAVE_RELATIONSHIPS",
    "REDUCE_USAGE_OF_CALCULATED_TABLES",
)

#: What each parameter kind tells a report author, as its table's description.
_PARAMETER_DESCRIPTIONS = {
    ParameterKind.FIELD: "Field parameter: pick which field a visual shows.",
    ParameterKind.SELECTOR: "Selector: pick the option the measures that read it react to.",
    ParameterKind.RANGE: "Numeric parameter: pick the value the measures that read it use.",
}


def _calculated_column(
    name: str,
    data_type: str,
    source: str,
    seed: str,
    *,
    hidden: bool = False,
    sort_by: str = "",
    format_string: str = "",
    description: str = "",
    trailer: tuple[str, ...] = (),
) -> list[str]:
    """One column of a calculated table, in the property order TOM serializes."""
    return [
        *([f"\t/// {_tmdl_text(description)}"] if description else []),
        f"\tcolumn {_tmdl_name(name)}",
        f"\t\tdataType: {data_type}",
        *([f"\t\tformatString: {format_string}"] if format_string else []),
        *(["\t\tisHidden"] if hidden else []),
        "\t\tisDataTypeInferred",
        f"\t\tlineageTag: {_guid(seed)}",
        f"\t\tsourceColumn: [{source}]",
        *([f"\t\tsortByColumn: {_tmdl_name(sort_by)}"] if sort_by else []),
        "\t\tsummarizeBy: none",
        *(("", *trailer) if trailer else ()),
        "",
    ]


def _parameter_tmdl(
    parameter: GoldParameterSpec,
    measures: tuple[GoldMeasureSpec, ...],
    ignores: BpaIgnoreIndex,
) -> str:
    """Render one report parameter as a disconnected calculated table (#1113, DD-262).

    The shapes are the ones Power BI Desktop writes for the same parameter, read back
    through the TOM serializer: a field parameter carries the ``ParameterMetadata``
    extended property that makes Power BI treat it as one, and a range the what-if
    metadata plus its ``<name> Value`` measure. None of them relates to another table,
    and none reads model data, which is what lets Direct Lake accept them.
    """
    seed = f"parameter:{parameter.parameter_id}"
    name = parameter.display_name
    lines = [
        f"/// {_tmdl_text(_PARAMETER_DESCRIPTIONS[parameter.kind])}",
        f"table {_tmdl_name(name)}",
        f"\tlineageTag: {_guid(seed)}",
        f'\tannotation Kairos_ParameterKind = "{parameter.kind.value}"',
        *ignore_annotation(
            (*_PARAMETER_BPA_EXCEPTIONS, *ignores.get(("table", name), ())), indent="\t"
        ),
        "",
    ]
    if parameter.value_measure:
        fallback = (
            ""
            if not parameter.default
            else ", "
            + (
                _dax_string(parameter.default)
                if parameter.kind is ParameterKind.SELECTOR
                else parameter.default
            )
        )
        lines.extend(
            [
                f"\t/// The {name} the viewer picked, or the default when there is not one.",
                f"\tmeasure {_tmdl_name(parameter.value_measure)} = "
                f"SELECTEDVALUE({_dax_column(name, name)}{fallback})",
                # A selector's value is text, read by measures rather than shown, so it
                # is hidden instead of given a meaningless number format.
                *(
                    [f"\t\tformatString: {parameter.format_string}"]
                    if parameter.kind is ParameterKind.RANGE
                    else ["\t\tisHidden"]
                ),
                f"\t\tlineageTag: {_guid(f'{seed}.value')}",
                "",
            ]
        )
    for measure in measures:
        lines.extend(_measure_lines(measure, name, ignores))

    def column_ignores(column: str) -> tuple[str, ...]:
        return tuple(
            ignore_annotation(ignores.get(("column", f"{name}.{column}"), ()), indent="\t\t")
        )

    if parameter.kind is ParameterKind.FIELD:
        fields, order = parameter.fields_column, parameter.order_column
        lines.extend(
            _calculated_column(
                name,
                "string",
                "Value1",
                f"{seed}.name",
                sort_by=order,
                description="The field the visual shows.",
                trailer=(
                    "\t\trelatedColumnDetails",
                    f"\t\t\tgroupByColumn: {_tmdl_name(fields)}",
                    *column_ignores(name),
                ),
            )
        )
        lines.extend(
            _calculated_column(
                fields,
                "string",
                "Value2",
                f"{seed}.fields",
                hidden=True,
                sort_by=order,
                trailer=(
                    '\t\textendedProperty ParameterMetadata = {"version":3,"kind":2}',
                    *column_ignores(fields),
                ),
            )
        )
        lines.extend(
            _calculated_column(
                order, "int64", "Value3", f"{seed}.order", hidden=True, format_string="0"
            )
        )
        rows = [
            f"({_dax_string(item.label)}, NAMEOF({_dax_column(item.table, item.name)}), {ordinal})"
            for ordinal, item in enumerate(parameter.items)
        ]
        source = ["{", *(f"    {row}," for row in rows[:-1]), f"    {rows[-1]}", "}"]
    elif parameter.kind is ParameterKind.SELECTOR:
        order = parameter.order_column
        lines.extend(
            _calculated_column(
                name,
                "string",
                name,
                f"{seed}.name",
                sort_by=order,
                description="The option the measures react to.",
                trailer=column_ignores(name),
            )
        )
        lines.extend(
            _calculated_column(
                order, "int64", order, f"{seed}.order", hidden=True, format_string="0"
            )
        )
        rows = [
            f"{{{_dax_string(value)}, {ordinal}}}" for ordinal, value in enumerate(parameter.values)
        ]
        source = [
            "DATATABLE(",
            f"    {_dax_string(name)}, STRING,",
            f"    {_dax_string(order)}, INTEGER,",
            "    {",
            *(f"        {row}," for row in rows[:-1]),
            f"        {rows[-1]}",
            "    }",
            ")",
        ]
    else:
        lines.extend(
            _calculated_column(
                name,
                "int64" if parameter.whole_numbers else "double",
                "Value",
                f"{seed}.name",
                format_string=parameter.format_string,
                description="The value the measures use.",
                trailer=(
                    '\t\textendedProperty ParameterMetadata = {"version":0}',
                    *column_ignores(name),
                ),
            )
        )
        source = [f"GENERATESERIES({parameter.minimum}, {parameter.maximum}, {parameter.step})"]
    lines.extend([f"\tpartition {_tmdl_name(name)} = calculated", "\t\tmode: import"])
    if len(source) == 1:
        lines.append(f"\t\tsource = {source[0]}")
    else:
        lines.extend(["\t\tsource =", *(f"\t\t\t\t{line}" for line in source)])
    lines.append("")
    return "\n".join(lines)


def _calculation_group_tmdl(group: GoldCalculationGroupSpec) -> str:
    """Render an authored calculation group (#1113, DD-262).

    The same TOM shape as Time Intelligence -- one name column sorted by a hidden
    ordinal, and a ``calculationGroup`` partition -- plus the precedence the author chose.
    """
    seed = f"calculation-group:{group.group_id}"
    name = group.display_name
    lines = [
        f"table {_tmdl_name(name)}",
        f"\tlineageTag: {_guid(seed)}",
        f'\tannotation Kairos_CalculationGroup = "{group.group_id}"',
        "",
        "\tcalculationGroup",
        f"\t\tprecedence: {group.precedence}",
        "",
    ]
    for item in group.items:
        expression = item.expression.replace("\r\n", "\n").strip("\n")
        if "\n" in expression:
            lines.append(f"\t\tcalculationItem {_tmdl_name(item.name)} = ```")
            lines.extend(
                f"\t\t\t\t{line}" if line.strip() else "" for line in expression.split("\n")
            )
            lines.append("\t\t\t\t```")
        else:
            lines.append(f"\t\tcalculationItem {_tmdl_name(item.name)} = {expression}")
        lines.append(f"\t\t\tordinal: {item.ordinal}")
        # An expression property runs until the next line at its own depth or shallower,
        # so the format string, when there is one, is the item's last property.
        if item.format_string:
            lines.extend(
                _expression_property("formatStringDefinition", item.format_string, depth=3)
            )
        lines.append("")
    lines.extend(
        [
            f"\tcolumn {_tmdl_name(name)}",
            "\t\tdataType: string",
            f"\t\tlineageTag: {_guid(f'{seed}.name')}",
            "\t\tsourceColumn: Name",
            "\t\tsortByColumn: Ordinal",
            "\t\tsummarizeBy: none",
            "",
            "\tcolumn Ordinal",
            "\t\tdataType: int64",
            "\t\tformatString: 0",
            "\t\tisHidden",
            f"\t\tlineageTag: {_guid(f'{seed}.ordinal')}",
            "\t\tsourceColumn: Ordinal",
            "\t\tsummarizeBy: sum",
            "",
            f"\tpartition {_tmdl_name(name)} = calculationGroup",
            "\t\tmode: import",
            "",
        ]
    )
    return "\n".join(lines)


def _dax(spec: DimensionalGoldSpec) -> str:
    emitted = tuple(item for item in spec.measures if item.emitted)
    if not emitted:
        return ""
    lines = [
        f"// Gold measures: {spec.profile.value}/{spec.profile_version}",
        "// Lifecycle is authored governance; syntax rendering is not data validation.",
        "",
    ]
    for measure in emitted:
        lines.extend(
            [
                f"// Lifecycle: {measure.lifecycle.value}",
                f"// Home table: {measure.home_table}",
                f"[{measure.name}] = {measure.expression}",
                f"// Format: {measure.format_string}",
                "",
            ]
        )
    return "\n".join(lines)


def _parameter_report(parameter: GoldParameterSpec) -> dict:
    report: dict[str, object] = {
        "id": parameter.parameter_id,
        "name": parameter.display_name,
        "kind": parameter.kind.value,
        "bpa_exceptions": list(_PARAMETER_BPA_EXCEPTIONS),
    }
    if parameter.kind is ParameterKind.FIELD:
        report["items"] = [
            {"label": item.label, item.kind: f"{item.table}.{item.name}"}
            for item in parameter.items
        ]
    elif parameter.kind is ParameterKind.SELECTOR:
        report["values"] = list(parameter.values)
    else:
        report["range"] = [parameter.minimum, parameter.maximum, parameter.step]
    if parameter.default:
        report["default"] = parameter.default
    if parameter.value_measure:
        report["value_measure"] = parameter.value_measure
    return report


def _exceptions_report(key: str, items: list) -> dict:
    if not items:
        return {}
    return {
        key: [
            {
                "rule": item.rule_id,
                "object": item.kind,
                "target": item.target or None,
                "reason": item.reason,
            }
            for item in items
        ]
    }


def gold_product_report(
    spec: DimensionalGoldSpec,
    physical: GoldPhysicalPlan,
    *,
    silver_parity: dict | None = None,
) -> dict:
    return {
        "schema_version": "1.0",
        "profile": {
            "name": spec.profile.value,
            "version": spec.profile_version,
        },
        # Only for a product that actually spans domains (#744): adding a key to every
        # existing hub's report for a value it already knows would be churn, and a
        # single-domain product's one domain is its own name.
        **({"domains": list(spec.domains)} if len(spec.domains) > 1 else {}),
        # A foreign key whose join column exists but whose target table is not in this
        # product: a dead column in the model. Empty for every product that resolves.
        **(
            {
                "unresolved_relationships": [
                    {
                        "property": property_uri,
                        "source_table": source_table,
                        "target_class": target_class,
                    }
                    for property_uri, source_table, target_class in spec.unresolved_relationships
                ]
            }
            if spec.unresolved_relationships
            else {}
        ),
        # A bridge endpoint that is not a Gold table of this shaping. On a single-domain
        # compile that is expected -- the other endpoint belongs to another domain -- so
        # it is reported rather than raised (#763). At product level the union is real and
        # an endpoint outside it still fails closed.
        **(
            {
                "unresolved_bridges": [
                    {"bridge": bridge, "endpoint": endpoint}
                    for bridge, endpoint in spec.unresolved_bridges
                ]
            }
            if spec.unresolved_bridges
            else {}
        ),
        # Silver relationships this product leaves out by authored decision (#1012).
        **(
            {"excluded_relationships": list(spec.excluded_relationships)}
            if spec.excluded_relationships
            else {}
        ),
        # The relationships the projector deactivated to leave one filter path
        # between any two tables (#792). Reported because the choice is a modelling
        # decision the report depends on -- the active date role is the one time
        # intelligence follows -- and a silent pick would change a report's meaning
        # with no diff to review. Author `goldPrimaryRelationship` to decide it.
        **(
            {
                "deactivated_relationships": [
                    {
                        "name": item.name,
                        "role": item.role_name or None,
                        "reason": item.inactive_reason,
                        "from": f"{item.source_table}.{item.source_column}",
                        "to": f"{item.target_table}.{item.target_column}",
                    }
                    for item in spec.relationships
                    if not item.is_active
                ]
            }
            if any(not item.is_active for item in spec.relationships)
            else {}
        ),
        # Relationships the shaper refused to emit because their columns' types differ
        # (DD-238). Reported rather than silent: the fix is authoring -- a declared key or
        # a type change in Silver -- and the author needs to know the join is missing.
        **(
            {
                "dropped_relationships": [
                    {"from": source, "to": target, "reason": reason}
                    for source, target, reason in spec.dropped_relationships
                ]
            }
            if spec.dropped_relationships
            else {}
        ),
        # Edges that filter both ways, and why (DD-238). A bidirectional edge changes
        # which rows a slicer reaches, so it is listed for review like a deactivated one.
        **(
            {
                "bidirectional_relationships": [
                    {
                        "from": f"{item.source_table}.{item.source_column}",
                        "to": f"{item.target_table}.{item.target_column}",
                        "reason": item.cross_filter_reason,
                    }
                    for item in spec.relationships
                    if item.bidirectional
                ]
            }
            if any(item.bidirectional for item in spec.relationships)
            else {}
        ),
        # Many-to-many bridges left single-direction because no single endpoint is on the
        # fact side. A filter on either endpoint stops at the bridge until the author
        # declares a goldRelationshipCrossFilter.
        **(
            {"undecided_bridge_filters": list(spec.undecided_bridge_filters)}
            if spec.undecided_bridge_filters
            else {}
        ),
        # Authored BPA exceptions (DD-238), and exceptions to catalogued practices
        # (DD-240). Each is a registered claim with a reason (DD-234), so the report is
        # where a reviewer reads them back. Absent when there are none, so a hub that
        # authors none keeps its report bytes.
        **_exceptions_report(
            "bpa_exceptions", [item for item in spec.bpa_ignores if is_bpa_rule(item.rule_id)]
        ),
        **_exceptions_report(
            "practice_exceptions",
            [item for item in spec.bpa_ignores if not is_bpa_rule(item.rule_id)],
        ),
        "adapter": {
            "name": physical.adapter,
            "version": physical.adapter_version,
            "semantic_mode": physical.semantic_mode,
            "approved_deviations": list(physical.approved_deviations),
        },
        "silver_authority": {
            "registry_names": dict(spec.silver_registry_names),
            "registry_columns": {
                name: sorted(columns) for name, columns in spec.silver_registry_columns
            },
            "parity": silver_parity or {"status": "not-evaluated"},
        },
        "tables": [
            {
                "name": table.name,
                "role": table.role.value,
                "source_model": table.source_model,
                "source_version": table.source_version,
                "fact_grain": table.fact_grain or None,
                "fact_type": table.fact_type.value if table.fact_type else None,
                "incremental_policy": table.incremental_policy_ref or None,
                "correction_policy": (
                    table.correction.value if table.correction is not None else None
                ),
                "late_arrival_policy": (
                    table.late_arrival.value if table.late_arrival is not None else None
                ),
                "dimension_exposure": (
                    table.dimension_exposure.value if table.dimension_exposure is not None else None
                ),
                "version_binding": (
                    table.version_binding.value if table.version_binding is not None else None
                ),
                "bridge_grain": table.bridge_grain or None,
                "bridge_endpoints": list(table.bridge_endpoints or ()),
                "bridge_endpoint_bindings": [
                    {"endpoint": endpoint, "column": column}
                    for endpoint, column in table.bridge_endpoint_bindings
                ],
                "bridge_cardinality": (
                    table.bridge_cardinality.value if table.bridge_cardinality is not None else None
                ),
                "bridge_weight_column": table.bridge_weight_column or None,
                "bridge_allocation": table.bridge_allocation or None,
                "columns": [column.name for column in table.columns],
                # Where the table is actually built (#829). Only for a shared one: every
                # other table is built by this product's own emit, so a key saying so on
                # every existing hub's report would be churn for a value already implied.
                **(
                    {"materialized_by": {"domain": table.owner_domain, "shared": True}}
                    if table.shared
                    else {}
                ),
            }
            for table in spec.tables
        ],
        "measures": [
            {
                "id": measure.measure_id,
                **({"name": measure.display_name} if measure.display_name else {}),
                "lifecycle": measure.lifecycle.value,
                "emitted": measure.emitted,
                "home_table": measure.home_table or None,
                "column_dependencies": [
                    f"{table}.{column}" for table, column in measure.column_dependencies
                ],
                "measure_dependencies": list(measure.measure_dependencies),
                "data_type": measure.data_type or None,
                "format_string": measure.format_string or None,
                "folder": measure.folder or None,
                "owner_role": measure.owner_role or None,
                "tests": list(measure.tests),
                "evidence": list(measure.evidence),
                "data_validated_by_projection": False,
                **(
                    {"parameter_dependencies": list(measure.parameter_dependencies)}
                    if measure.parameter_dependencies
                    else {}
                ),
                **(
                    {"format_string_expression": measure.format_string_expression}
                    if measure.format_string_expression
                    else {}
                ),
            }
            for measure in spec.measures
        ],
        # #1113: present only when authored, so a product without any keeps its report.
        **(
            {"parameters": [_parameter_report(item) for item in spec.parameters]}
            if spec.parameters
            else {}
        ),
        **(
            {
                "calculation_groups": [
                    {
                        "id": group.group_id,
                        "name": group.display_name,
                        "precedence": group.precedence,
                        "items": [
                            {
                                "name": item.name,
                                "ordinal": item.ordinal,
                                "column_dependencies": [
                                    f"{table}.{column}"
                                    for table, column in item.column_dependencies
                                ],
                                **(
                                    {"format_string": item.format_string}
                                    if item.format_string
                                    else {}
                                ),
                            }
                            for item in group.items
                        ],
                    }
                    for group in spec.calculation_groups
                ]
            }
            if spec.calculation_groups
            else {}
        ),
        "calendar": (
            {
                "approved": spec.calendar.approved,
                "bounds": [spec.calendar.start_date, spec.calendar.end_date],
                "fiscal_year_start_month": spec.calendar.fiscal_year_start_month,
                "week_pattern": spec.calendar.week_pattern,
                "locale": spec.calendar.locale,
                "holiday_source": spec.calendar.holiday_source,
                "holiday_calendar_code": spec.calendar.holiday_calendar_code,
                "time_zone": spec.calendar.time_zone,
                "period_closure": spec.calendar.period_closure,
                "roles": [
                    {
                        "name": role.role_name,
                        "binding": f"{role.table_name}.{role.authored_column or role.column_name}",
                        **({"date_key": role.column_name} if role.authored_column else {}),
                    }
                    for role in spec.calendar.roles
                ],
                **(
                    {"contributing_profiles": list(spec.calendar.contributing_profiles)}
                    if spec.calendar.contributing_profiles
                    else {}
                ),
            }
            if spec.calendar is not None
            else None
        ),
        "security": (
            {
                "runtime_enforcement_claimed": False,
                **security_report(spec.security),
            }
            if spec.security is not None
            else None
        ),
        "perspectives": [
            {
                "name": name,
                "tables": list(tables),
                "security_boundary": False,
            }
            for name, tables in spec.perspectives
        ],
        "compile_status": "not-evaluated",
        "deployment_status": "not-evaluated",
    }


def render_powerbi_artifacts(
    spec: DimensionalGoldSpec,
    physical: GoldPhysicalPlan,
    *,
    silver_parity: dict | None = None,
    connection: GoldDatabricksConnectionSpec | None = None,
    direct_lake_connection: GoldDirectLakeConnectionSpec | None = None,
    display_name: str = "",
) -> dict[str, str]:
    """Render DDL, dbt, TMDL, DAX, ERD, and report artifacts.

    ``connection`` is the hub's authored ``gold.databricks_connection`` block, used by
    every non-Direct-Lake (``directQuery``) product, and ``direct_lake_connection`` the
    ``gold.direct_lake_connection`` block every Direct Lake product uses. Each names, per
    environment, what the model binds to: a Databricks SQL warehouse (issue #283), or the
    OneLake workspace and item behind the named expression (#619 Bugs 4/6).

    Both are optional (DD-255). Without one, the TMDL carries the unresolved placeholders
    of ``gold_connection`` and ``parameter.yml`` declares no environment, so the model
    deploys only through ``apply-gold-connection``, which fills the target environment
    from the dataplatform's dbt target and fails closed when nothing does. The hub then
    holds no environment IDs at all.
    """
    # `ontology_name` carries the *product* name (#744). A Gold-configured domain that no
    # declared product claims is its own product under its own name, so a hub that declares
    # nothing keeps exactly the paths and manifest names it had.
    #
    # Paths stay derived from the product name, never from the authored display name: a
    # display name is free text a client chooses for the workspace, and letting it name
    # folders would put spaces -- or a character illegal in a path -- into the emitted
    # tree, the release zip and the fabric-cicd `repository_directory`. The display name
    # reaches Fabric through `.platform`, which is what actually names the item there.
    domain = spec.ontology_name
    model_name = "".join(item.capitalize() for item in domain.replace("-", "_").split("_"))
    item_name = display_name or model_name
    prefix = f"{domain}/{model_name}.SemanticModel"
    definition = f"{prefix}/definition"
    report = f"{domain}/{model_name}.Report"
    physical_by_name = {item.name: item for item in physical.tables}
    ignores = _bpa_ignore_index(spec)
    artifacts: dict[str, str] = {
        physical.ddl_artifact_path: _ddl(spec, physical),
        physical.erd_artifact_path: _erd(spec, physical),
        physical.report_artifact_path: _json(
            gold_product_report(
                spec,
                physical,
                silver_parity=silver_parity,
            )
        ),
        f"{domain}/{model_name}.pbip": _pbip(model_name),
        f"{report}/.platform": _platform(item_name, artifact_type="Report"),
        f"{report}/definition.pbir": _pbir(model_name),
        f"{prefix}/.platform": _platform(item_name),
        f"{prefix}/definition.pbism": _pbism(),
        f"{definition}/database.tmdl": (
            "database\n\tcompatibilityLevel: 1702\n\tcompatibilityMode: powerBI\n\tlanguage: 1033\n"
        ),
        f"{definition}/model.tmdl": _model_tmdl(spec, physical),
        # Canonical Desktop/Fabric layout is a single file directly under
        # `definition/`, not a `relationships/` subfolder (#623).
        (f"{definition}/relationships.tmdl"): _relationships_tmdl(spec),
    }
    if physical.semantic_mode == "directLake":
        artifacts[f"{definition}/expressions/{_DIRECT_LAKE_EXPRESSION_NAME}.tmdl"] = (
            _direct_lake_expression_tmdl(direct_lake_connection)
        )
    for table in spec.tables:
        measures = tuple(
            item for item in spec.measures if item.emitted and item.home_table == table.name
        )
        artifacts[f"{definition}/tables/{table.name}.tmdl"] = _table_tmdl(
            table,
            physical_by_name[table.name],
            physical,
            measures,
            connection,
            ignores=ignores,
        )
    for name, content in security_tables(spec, physical, connection).items():
        artifacts[f"{definition}/tables/{name}.tmdl"] = content
    if spec.calendar is not None and spec.calendar.approved:
        artifacts[f"{definition}/tables/dim_date.tmdl"] = _date_tmdl(
            spec.calendar,
            physical,
            connection,
            ignores=ignores,
        )
        if spec.calendar.holiday_table_seed:
            artifacts[f"{definition}/tables/{HOLIDAY_TABLE}.tmdl"] = _holiday_table_tmdl(
                physical, connection, ignores=ignores
            )
        artifacts[f"{definition}/calculationGroups/time-intelligence.tmdl"] = (
            _time_intelligence_tmdl(
                spec.calendar, time_intelligence_precedence(spec.calculation_groups)
            )
        )
    # #1113, DD-262. Named by the authored id, never the display name: a display name is
    # free text, and the id is what the shaper checked against every table's file.
    for parameter in spec.parameters:
        artifacts[f"{definition}/tables/{parameter.parameter_id}.tmdl"] = _parameter_tmdl(
            parameter,
            tuple(
                item
                for item in spec.measures
                if item.emitted and item.home_table == parameter.table_name
            ),
            ignores,
        )
    for group in spec.calculation_groups:
        artifacts[f"{definition}/calculationGroups/{group.group_id}.tmdl"] = (
            _calculation_group_tmdl(group)
        )
    roles = security_tmdl(spec)
    if roles:
        artifacts[f"{definition}/roles/security.tmdl"] = roles
    perspectives = _perspectives_tmdl(spec)
    if perspectives:
        artifacts[f"{definition}/perspectives/perspectives.tmdl"] = perspectives
    for path, content in _blank_report(model_name).items():
        artifacts[f"{report}/{path}"] = content
    dax = _dax(spec)
    if dax:
        artifacts[f"{domain}/measures/{domain}-measures.dax"] = dax
    # The Gold dbt models are NOT re-emitted here. `powerbi/<domain>/dbt/` has no
    # `dbt_project.yml`, so dbt's `packages.yml` `subdirectory:` mechanism cannot install
    # it -- those copies could only ever be hand-copied downstream, and went stale
    # silently on the next emit (issue #665). They ship in the medallion package
    # instead, via `compile --emit`, refreshed by the same `bump-hub` cycle as Silver.
    # Both modes are promotable now (#623). Direct Lake used to get nothing, which
    # left its OneLake workspace/lakehouse GUIDs baked into the emitted M with no
    # deploy-time rewrite path -- one artifact could not move between Fabric
    # workspaces at all, which is the whole point of validating in a dev workspace.
    if physical.semantic_mode == "directLake":
        artifacts[PARAMETER_ARTIFACT_PATH] = _direct_lake_parameter_yaml(direct_lake_connection)
    else:
        artifacts[PARAMETER_ARTIFACT_PATH] = _parameter_yaml(connection)
    # The third gate (#790/#791). `pbip_validate` never reads TMDL and `tmdl_validate`
    # only proves it deserializes, so this is the only check that looks at what the
    # engine will actually refuse. It runs here rather than in either CLI so `emit-gold`
    # and `package-powerbi-release` both inherit it.
    assert_gold_semantics(artifacts)
    return dict(sorted(artifacts.items()))
