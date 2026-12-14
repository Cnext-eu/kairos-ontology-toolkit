# DD-268: The calendar holds what is true everywhere, and local time, holidays and today are declared

**Status:** Proposed
**Date:** 2026-12-12
**Affects:** `core/projections/dbt/calendar_columns.py`, `gold_shape.py`, `gold_render.py`,
`policy_normalize.py`, `scaffold/kairos-ext.ttl` and its SHACL shapes, the dbt macros the Gold
project ships, the `semantic-model` practices, the how-to
[Choose a relationship pattern](../../guide/how-to/choose-a-relationship-pattern.md). Amends the
calendar contract of [DD-113](dd-113-governed-semantic-model-lifecycle.md) and the precedence
rule of [DD-262](dd-262-report-parameters-and-calculation-groups-are-authored-in-the-hub.md).
**Issue:** #1109, #1175, #1176, #1206, #1208 (also #1240)

### Context

`dim_date` is generated from the calendar profile, one row per day. Six open issues ask for
changes to it, and a production hub with 24 date roles shows what those issues have in common.
Each one is a place where the model assumes something about dates that nobody declared:

- **A timestamp is assumed to be a day (#1109).** A role may bind a timestamp column, and the
  relationship joins it straight to the day-level `full_date`. Rows with a time of day match
  no date. On one fact that was 99.3% of the rows. Nothing warns.
- **Every date is assumed to be plausible.** One value outside the range the Power BI engine
  supports made every query on its column fail. Mistyped years inside that range (1952, a
  shipment 13 years overdue) distort every axis, minimum and duration.
- **Every row is assumed to have a date.** On one fact a third of the rows have no date in the
  role that finance reports filter by, so they leave every period view. No check counts them.
- **"Today" is assumed to be the clock.** Ageing and overdue columns are computed with
  `getdate()` in authored models, in six models of one hub. Each model reads the clock when it
  runs, in the warehouse's zone, and no report can show which day the figures are as of.
- **Time Intelligence is assumed to run last (#1175).** It has precedence 0 and authored
  groups have at least 1, so an authored date-basis group removes the calendar filter before
  Time Intelligence shifts it. Prior-year items then return the current period.
- **One holiday list is assumed to fit everyone (#1208).** `is_holiday` is one flag on a
  calendar every country shares.

A hub cannot add calendar columns or calculation items, so missing labels (#1206) and a missing
previous-quarter item (#1176) are repeated per report as calculated columns and measures. In
Direct Lake a report cannot add a calculated column at all.

Power BI gives no help with any of this. It has one date-time type without a zone, converts
nothing, and anchors relative-date filters on UTC. What the model needs must arrive as columns.

**Evidence base.** The observations above come from one hub: logistics, Fabric with Direct
Lake, a calendar in UTC. Sections 1 to 3 follow from how the Power BI engine matches
relationships and what range it accepts, so they hold for any Power BI model. Sections 4 to 6
generalise from that one hub. Their defaults are choices, and section 7 says how a hub sets
them differently.

### Decision

**1. `dim_date` holds only what is true of a day everywhere.** One row per day, Gregorian and
ISO-week attributes. Anything that differs by country, site or legal entity is reference data
keyed by a locality code, never a column on `dim_date` (section 6).

**2. A business timestamp gets a date-typed key.** Every business timestamp column of a Gold
table gets a hidden companion `<column>_date` beside it: the stored value's own day, a plain
cast. Audit and history timestamps (`_loaded_at`) get none. The key is built by the domain,
not by the product, because the domain builds the table dbt runs and a product only selects
from it ([DD-266](dd-266-semantic-model-assets-are-authored-per-gold-product-not-per-domain.md)). A
timestamp column the domain excludes gets no key, and a key whose name the table already uses
fails the compile (`gold.timestamp-date-key-collision`).

A calendar role bound to a timestamp relates through its key; the timestamp column is
unchanged and stays visible. A role on an audit timestamp fails
(`calendar.timestamp-role-without-date-key`), and authored DAX that names the timestamp in
`USERELATIONSHIP`, `TREATAS` or `CROSSFILTER` against `dim_date` fails with a pointer to the
key (`calendar.dax-names-timestamp-role`). A `goldPrimaryRelationship` that names the
timestamp keeps working: it is read as the key.

The key is the day the value was stored in. That is the business day when sources store local
time, and when they store UTC and the calendar is in UTC. When the calendar zone is not UTC,
a role on a timestamp is reported (`calendar.timestamp-day-is-stored-day`, advisory): a UTC
timestamp's stored day is then not the calendar's day. Declaring a timestamp as UTC and
converting it is not built yet (see "Not decided here").

**3. Role dates are checked.** Three checks, rendered as dbt tests, so they run on the hub's
data in its own build:

| Code | Level | Where | Fires when |
|---|---|---|---|
| `calendar.role-date-outside-engine-range` | error | Every business date and timestamp column of a domain Gold table | A value is outside the range Power BI supports |
| `calendar.role-date-outside-calendar` | warning | Each role column of a product | A value is outside the approved calendar range |
| `calendar.role-date-missing` | warning | Each role column of a product | More than 10% of the rows have no date |

The engine-range check sits on the domain table because a single value outside the range
breaks every query on that column, whatever product selects it. The other two depend on the
product's calendar and roles, so the product step writes them. The 10% threshold is fixed for
now; a role that is sparse by design, such as a payment date, warns on every build until a
per-role threshold exists (see "Not decided here").

What to do with a bad value stays a hub decision: null it in staging, correct it at the source,
or author a fallback date. The model never invents a date; rows without one show as blank.

**4. One as-of date per build.** The Gold project ships a macro, `kairos_as_of_date`, that
returns the run's start time (`run_started_at`) as a date in the calendar's zone. The zone is
converted in Jinja, not in SQL, so any IANA zone name works the same on every adapter, and the
compile rejects an unknown zone (`calendar.invalid-time-zone`) instead of every dbt build.
`dim_date` gains `day_offset`: whole days from the as-of date, 0 on that day. It gives reports
a visible "data as of" day and a relative-date filter that does not anchor on UTC.

Columns relative to today belong in Gold, computed from `day_offset` or declared as an as-of
column ([DD-269](dd-269-a-domain-computes-days-and-buckets-against-the-as-of-date-in-gold.md)),
not in a model that feeds Silver: a Silver record should not change without a source change.
Contract lint
reports a clock read in any authored model (`dbt-contract.clock-read`, warning) and points
there.

**5. Calendar columns, hierarchies and items.** Additions for every hub:

- Columns: `day_of_week` (ISO, Monday 1), `weekday_name` sorted by it, `year_month`
  (`yyyy-MM`), `month_start_date`, `iso_year`.
- Hierarchies: Year, Quarter, Month, Day; and ISO Year, Week, Day. Direct Lake creates no
  automatic date hierarchy, so without these a date field cannot be drilled.
- Time Intelligence: a `PQ` item, appended so existing ordinals do not move.
- Time Intelligence is applied first: its precedence is one above the highest authored group.
  A date-basis group is documented with
  `TREATAS(VALUES('dim_date'[full_date]), 'fact'[role_date])`; filtering between the minimum
  and maximum selected date is wrong for a selection with gaps, such as all Mondays.
- A profile whose fiscal year does not start in January is reported
  (`calendar.fiscal-year-not-applied`, warning): year-to-date and quarter-to-date items follow
  the calendar year.
- A known-dates test on `dim_date` checks the generated columns on dates that are easy to get
  wrong (a leap day, ISO week 53, a day whose ISO year is not its calendar year). It runs in
  the hub's build, the only place the calendar SQL is executed on the real platform.

New date SQL uses dbt's cross-database macros (`dateadd`, `datediff`, `date_trunc`, `cast`).
A branch per adapter is kept only where dbt has none: ISO weekday, week and year (Fabric
depends on the session's first day of the week), and day and month names.

**6. A holiday list is hub reference data, not a calendar setting.** Which days count as
holidays for business-day logic is a business convention: public, regional, port and company
closures, per country or region, changed by government decisions rather than toolkit releases.
The hub models its holiday list like any other reference list
([DD-257](dd-257-a-reference-list-is-shipped-loaded-by-the-hub-or-owned-by-a-source-and-its-extensions.md),
[DD-260](dd-260-a-generated-seed-lives-in-the-reference-seed-folder-and-is-regenerated-where-it-lives.md)):
a seed with a class and a binding, published through that binding as every hub seed is. A
working-day measure reads it and picks the locality. `dim_date` stays the same for every
reader: `holidaySource` records the hub's policy, `is_holiday` is false for a `none-...` value
and empty for any other, and the toolkit generates no holiday join. A `seed:` value fails the
compile (`calendar.holiday-seed-retired`) rather than silently leaving `is_holiday` empty.

**7. The toolkit owns what the engine requires; the hub owns business conventions.** What a
hub can set:

| A hub wants | It sets |
|---|---|
| A different range, language or time zone | The calendar profile |
| Its own holiday list | A reference list with its binding (section 6) |
| Its own period comparisons | An authored calculation group (DD-262) |
| No date key beside a timestamp | Exclude the timestamp from the Gold table |
| Fiscal, 4-4-5 or company periods, Sunday-start weeks, its own labels, columns from an enterprise calendar it already has | A calendar extension table |

A **calendar extension table** is a hub seed or contracted model that the profile names. It
has one row per day, keyed by date, and its other columns are appended to `dim_date`. The
toolkit keeps the day grain, the date key, the date-table marking and the checks of section 3.
Rules:

- the key is unique and date-typed; a day the table does not list gets empty values;
- a column name the generated calendar already uses is refused;
- a table that ends before the calendar does is reported;
- period comparisons over its columns are authored calculation groups. The generated Time
  Intelligence group stays on the Gregorian calendar.

This is the route for every convention the toolkit does not generate. Without it each one is
a toolkit change request, and `dim_date` grows a column per client. The extension table is
decided here and built when the first hub needs it. Until then the conventions in its row
are not available.

### Where this departs from standard practice

Most of this record is established dimensional modelling: one shared date dimension, date
keys on facts, calculation groups for period comparisons, holidays as reference data, no clock
reads in measures. It departs in two places, on purpose:

- **No "unknown date" row.** Kimball gives a missing date a placeholder member instead of an
  empty key. With a date-typed key the placeholder has to be a real date, such as 1900-01-01,
  and it then enters every minimum, axis and period comparison. Power BI already shows
  unmatched rows as blank, so the row adds a hazard and no information.
- **One date key per role, not two.** For an organisation in several time zones the standard
  answer is two keys per event, the UTC day and the local day. Section 2 gives one, the stored
  day, because no hub has needed both. A second key is an addition, not a redesign.

The stored-day key, the column list, the warning threshold and the Time Intelligence order
are this record's judgment, not a cited standard.

### Consequences

- **Results change for two kinds of model.** A fact with a timestamp role gains rows in every
  date-filtered view, which is the fix. A product with an authored calculation group that
  wraps Time Intelligence gets shifted periods where it got the current one. Both need a
  changelog note, and the second an upgrade note.
- **Existing hubs keep working.** The date key, the columns, the hierarchies, `PQ` and
  `day_offset` are additions. A role's relationship moves to the new key; a report that reads
  the timestamp column still finds it.
- **Incremental Gold tables need one full refresh** to receive the new key columns. Gold
  incremental models now fail on a schema change instead of silently keeping the old columns.
- **A sentinel date outside the engine range fails the deploy build.** That value already
  broke every query on its column; the check moves the failure from the report to the build.
- **`dim_date` now changes every build**, because of `day_offset`. Its emitted SQL does not.
- **New warnings on first compile.** A hub with dates outside its calendar or with sparse role
  dates sees them. They describe rows that were already missing from its reports.
- **Hand-made date columns beside a timestamp can go.** They exist only as a workaround.

### Not decided here

Each waits for a hub that needs it; none is blocked by this record.

- **A role copy of a dimension (#1240).** One hub needs origin beside destination as an active
  dimension, because row-level security filters only through an active relationship. The same
  mechanism would give a date role its own table. It needs a check on Fabric (two model tables
  over one Delta table; a view would make Direct Lake fall back to DirectQuery) and its own
  record. Time Intelligence stays on the shared `dim_date`.
- **Declaring a timestamp as UTC and converting it** to the calendar's day. Fabric names zones
  the Windows way and Databricks the IANA way, so it needs a zone-name map. Until a hub with a
  non-UTC calendar and UTC sources needs it, the advisory of section 2 marks the gap.
- **A timestamp in the zone of its own location** (departure in the origin port's day). Needs a
  zone per location and a zone-name map as reference data.
- **A per-role threshold** for missing and out-of-calendar dates.
- **A per-product order for Time Intelligence.** No authored group has needed to run
  before it; a product term can set it when one does.
- **Working days:** weekend patterns per country, a day-per-calendar table, lead times in
  working days, over the hub's holiday list of section 6.
- **Generated fiscal periods, week-based and rolling items, sequence columns.** A hub that
  needs fiscal or other periods before then supplies them through the extension table of
  section 7.
- **Translations** of object names, and labels in more than one language.

### Rejected

- **A holiday seed the calendar reads** (`holidaySource "seed:<name>"` with
  `holidayCalendarCode`, shipped in 5.38.0 and removed before any hub used it). The generated
  `dim_date` `ref()`ed hub data that no binding declared, so the seed was not published with the
  generated project and needed a publication path of its own; it also marked one locality for
  every product. A country table on top of it (#1261) would have kept the same holidays in a
  second seed.

- **A column per locality or language** (`is_holiday_be`, `month_name_nl`). It grows with every
  country and makes a shared calendar mean something different per reader.
- **`TODAY()` in a measure.** A measure cannot be an axis, a slicer or a page filter, and in
  the service it is UTC.
- **A fallback or placeholder date for a row without one.** It moves the row into a period it
  does not belong to and hides that the date is missing. See "Where this departs from standard
  practice".
- **A hub-declared replacement for `dim_date`.** A hub's own calendar table would have to
  guarantee the day grain, the gap-free range and the date-table marking that the built-in
  time functions need. The extension table gives a hub its columns and leaves those guarantees
  with the toolkit.
- **Rejecting timestamp roles.** It would force a date-only Silver property beside every
  timestamp, which pushes a physical concern into the ontology.
- **A separate date table per role by default.** It multiplies tables and near-identical
  fields, and two facts can no longer share one axis. On the hub above, seven inactive roles
  were removed because nothing used them.

### To verify before acceptance

- The engine-range bounds the check uses (1899-12-30 to 9999-12-31) against what Power BI and
  Direct Lake accept.
- On Databricks: `cast(timestamp as date)` uses the session time zone, so the stored-day key
  holds only when `spark.sql.session.timeZone` is UTC. Confirm, and say so in the dataplatform
  guide.
- On Fabric: what its clock functions return, for the clock-read advice.
- In the service: that a date-typed column with a month format string shows month names in the
  viewer's language.
- That a hierarchy on a Direct Lake table behaves as on an import table.
