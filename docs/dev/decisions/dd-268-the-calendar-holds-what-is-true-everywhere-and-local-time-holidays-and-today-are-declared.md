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

**2. A timestamp role gets a date-typed key.** For a role bound to a timestamp column, Gold
emits `<column>_date`, relates it to `dim_date.full_date` and hides it. The timestamp column
is unchanged. Inactive roles get the same key. A role bound to a date column is unchanged.

The role declares what the timestamp means:

| Meaning | Date key |
|---|---|
| `local` (default) | The stored value's own day: a plain cast |
| `utc` | The day in the calendar's declared time zone |

`local` is the default because it is what a plain cast gives and what hubs that already cast
by hand have. When the calendar zone is not UTC, an undeclared timestamp role is reported
(`calendar.role-zone-undeclared`, advisory): that is the only case where the two differ. The
toolkit resolves the zone name per adapter at compile time; no seed is needed for one zone.

**3. Role dates are checked.** Three diagnostics, rendered as dbt tests on each role column:

| Code | Level | Fires when |
|---|---|---|
| `calendar.role-date-outside-engine-range` | error | A value is outside the range Power BI supports |
| `calendar.role-date-outside-calendar` | warning | A value is outside the approved calendar range |
| `calendar.role-date-missing` | warning | The share of rows without a date exceeds a threshold |

What to do with a bad value stays a hub decision: null it in staging, correct it at the source,
or author a fallback date. The model never invents a date; rows without one show as blank.

**4. One as-of date per build.** The Gold project ships a macro that returns the run's start
time as a date in the calendar's zone. `dim_date` gains `day_offset`: whole days from the as-of
date, 0 on that day. It gives reports a visible "data as of" day and a relative-date filter
that does not anchor on UTC. Authored models use the macro for ageing and overdue columns, and
contract lint reports a direct clock read in an authored model (advisory). Columns relative to
today belong in Gold, not in a model that feeds Silver: a Silver record should not change
without a source change.

**5. Calendar columns, hierarchies and items.** Additions for every hub:

- Columns: `day_of_week` (ISO, Monday 1), `weekday_name` sorted by it, `year_month`
  (`yyyy-MM`), `month_start_date`, `iso_year`.
- Hierarchies: Year, Quarter, Month, Day; and ISO Year, Week, Day. Direct Lake creates no
  automatic date hierarchy, so without these a date field cannot be drilled.
- Time Intelligence: a `PQ` item, appended so existing ordinals do not move.
- Time Intelligence is applied first: its precedence is one above the highest authored group.
  A product may set it explicitly. A date-basis group is documented with
  `TREATAS(VALUES('dim_date'[full_date]), 'fact'[role_date])`; filtering between the minimum
  and maximum selected date is wrong for a selection with gaps, such as all Mondays.
- A profile whose fiscal year does not start in January is reported
  (`calendar.fiscal-year-not-applied`, warning): year-to-date and quarter-to-date items follow
  the calendar year.

**6. A holiday list is local reference data.** `holidaySource "seed:<name>"` names a hub seed
with `holiday_date` and `calendar_code` columns; `holiday_name` is optional. The profile names
one default calendar code, and `dim_date.is_holiday` is true on that code's dates. The seed
follows the reference-seed rules of [DD-257](dd-257-a-reference-list-is-shipped-loaded-by-the-hub-or-owned-by-a-source-and-its-extensions.md)
and [DD-260](dd-260-a-generated-seed-lives-in-the-reference-seed-folder-and-is-regenerated-where-it-lives.md).
A seed that ends before the calendar does is reported, because later years would read "no
holiday". `calendar_code` is required from the start: adding it later would break every hub's
seed.

**7. The toolkit owns what the engine requires; the hub owns business conventions.** What a
hub can set:

| A hub wants | It sets |
|---|---|
| A different range, language or time zone | The calendar profile |
| UTC or local per timestamp | The role (section 2) |
| Its own holiday list | A seed and a default calendar code (section 6) |
| A different order for Time Intelligence | The product (section 5) |
| Its own period comparisons | An authored calculation group (DD-262) |
| A different tolerance for missing or out-of-calendar dates | A threshold on the role; the engine-range error has none |
| Fiscal, 4-4-5 or company periods, Sunday-start weeks, its own labels, columns from an enterprise calendar it already has | A calendar extension table |

A **calendar extension table** is a hub seed or contracted model that the profile names. It
has one row per day, keyed by date, and its other columns are appended to `dim_date`. The
toolkit keeps the day grain, the date key, the date-table marking and the checks of section 3.
Rules:

- the key is unique and date-typed; a day the table does not list gets empty values;
- a column name the generated calendar already uses is refused;
- a table that ends before the calendar does is reported, as for holidays;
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
  answer is two keys per event, the UTC day and the local day. Section 2 gives one, chosen by
  declaration, because no hub has needed both. A second key is an addition, not a redesign.

The `local` default, the column list, the warning thresholds and the Time Intelligence order
are this record's judgment, not a cited standard.

### Consequences

- **Results change for two kinds of model.** A fact with a timestamp role gains rows in every
  date-filtered view, which is the fix. A product with an authored calculation group that
  wraps Time Intelligence gets shifted periods where it got the current one. Both need a
  changelog note, and the second an upgrade note.
- **Existing hubs keep working.** The date key, the columns, the hierarchies, `PQ` and
  `day_offset` are additions. A role's relationship moves to the new key; a report that reads
  the timestamp column still finds it.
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
- **A timestamp in the zone of its own location** (departure in the origin port's day). Needs a
  zone per location and a zone-name map as reference data.
- **Working days:** weekend patterns per country, a day-per-calendar table, lead times in
  working days. The `calendar_code` on the holiday seed is the hook.
- **Generated fiscal periods, week-based and rolling items, sequence columns.** A hub that
  needs fiscal or other periods before then supplies them through the extension table of
  section 7.
- **Translations** of object names, and labels in more than one language.

### Rejected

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

- On Fabric: the zone conversion the warehouse supports and the zone names it takes, and what
  its clock functions return.
- In the service: that a date-typed column with a month format string shows month names in the
  viewer's language.
- That a hierarchy on a Direct Lake table behaves as on an import table.
