# Handle dates and time

**Skills:** `kairos-design-source`, `kairos-design-domain`, `kairos-design-mapping`,
`kairos-design-gold`, `kairos-design-data-product`

Power BI has one date-time type without a time zone, matches a relationship on the exact
value, and converts nothing. Every date question therefore has to be answered before the
data reaches the model. This page collects those answers from source to report
([DD-268](https://github.com/Cnext-eu/kairos-ontology-toolkit/blob/main/docs/dev/decisions/dd-268-the-calendar-holds-what-is-true-everywhere-and-local-time-holidays-and-today-are-declared.md)).

## 1. Profile every timestamp in the source

When you import a source, record three things per date or timestamp column in the source
ledger:

| Question | Why it matters |
|---|---|
| Does it store **UTC or local** wall-clock time? | The day a row lands on in the calendar is the day the value was stored in. |
| Does it hold **placeholder dates** such as `1900-01-01` or `9999-12-31`? | A placeholder enters every minimum, axis and period comparison. Treat it as cleansing in the binding, not as a date. |
| What **share of rows** has no value? | Rows without a date leave every period view of a role on that column. |

## 2. Choose the property type

- `xsd:date` for a business day: an invoice date, a due date, a booking date.
- `xsd:dateTime` only when the time of day matters: a gate-in moment, a posting time.

A `xsd:dateTime` property is a timestamp in Silver and Gold. It is not wrong for a
calendar role (section 3), but a date the business thinks of as a day should be a day.

## 3. A timestamp gets a date key in Gold

Every business timestamp column of a Gold table gets a hidden column beside it,
`<column>_date`: the day the value was stored in (`cast(<column> as date)`). Audit and
history timestamps such as `_loaded_at` get none. A timestamp you exclude with
`kairos-ext:goldExcludeColumn` gets none either.

A calendar role on a timestamp relates through that key:

```turtle
billing:BillingCalendar kairos-ext:rolePlayingDate "PostedDate=fact_payment.posted_at" .
```

relates `fact_payment.posted_at_date` to `dim_date.full_date`. The timestamp column stays
visible for reports that need the time of day.

- **DAX names the key.** `USERELATIONSHIP(fact_payment[posted_at_date], dim_date[full_date])`.
  A measure or calculation item that still names the timestamp fails the compile
  (`calendar.dax-names-timestamp-role`), with the key to use. Change the measure's
  `measureColumnDependency` too: list `fact_payment.posted_at_date`, and keep
  `fact_payment.posted_at` only if the expression still reads the timestamp itself, for
  example in `ISBLANK`.
- **`goldPrimaryRelationship` may name either.** `"fact_payment.posted_at -> dim_date.full_date"`
  is read as the key.
- **A role on an audit timestamp fails** (`calendar.timestamp-role-without-date-key`). Bind
  the role to a business date or timestamp.
- **A name the table already uses fails** (`gold.timestamp-date-key-collision`). Rename one
  of the columns in the binding, or exclude the timestamp.

### When the calendar is not in UTC

The stored day is the calendar's day when the source stores local time, and when it stores
UTC and the calendar is in UTC. With a calendar in another zone, a role on a timestamp is
reported (`calendar.timestamp-day-is-stored-day`): a UTC source puts rows near midnight on
the wrong day, and the toolkit does not convert it yet. If the source stores local time,
record that with a practice exception:

```turtle
kairos-ext:practiceException
  "semantic-model.timestamp-role-is-the-stored-day on relationship fact_payment.posted_at_date -> dim_date.full_date: the ledger posts in local time" .
```

If it stores UTC, bind the role to a date the source computed in the calendar's zone.

### On Databricks

`cast(timestamp as date)` on Databricks uses the session time zone. Run Gold with
`spark.sql.session.timeZone` set to `UTC` so the key is the stored day. Fabric's
`datetime2` has no zone and needs nothing.

## 4. Role dates are checked in the dbt build

The checks run on your data, as dbt tests:

| Check | Level | Fires when |
|---|---|---|
| `kairos_date_in_engine_range` on every business date and timestamp column | error | A value is before 1899-12-30. Power BI cannot represent it, and every query on the column fails. |
| `<product>__<role>__date_in_calendar` | warning | A role's value is outside the calendar's start and end date. The row matches no date. |
| `<product>__<role>__date_missing` | warning | More than 10% of the rows have no date in the role. They leave every period view filtered by it. |

The product tests are written to `tests/gold/products/<product>/` by `compile --emit`.
What to do with a bad value is yours to decide: null it in the binding, correct it at the
source, or widen the calendar. The model never invents a date. A role that is sparse by
design, such as a payment date, warns on every build until a per-role threshold exists.

## 5. What the calendar gives you

`dim_date` holds what is true of a day everywhere: one row per day, Gregorian and ISO-week
attributes. Besides the year, quarter, month and day numbers it has:

| Column | Meaning |
|---|---|
| `month_name`, `weekday_name` | Names in the warehouse's language (English by default), sorted by `month_number` and `day_of_week` |
| `year_month` | `yyyy-MM` text, which sorts in order on an axis |
| `month_start_date` | The month's first day, a date-typed month |
| `day_of_week` | ISO, 1 = Monday to 7 = Sunday |
| `week_number`, `week_start_date`, `iso_year` | The ISO week, its Monday, and the year it belongs to: 2021-01-03 is in week 53 of 2020 |

Two hierarchies drill it: **Calendar** (Year, Quarter, Month, Day) and **ISO Week** (ISO
Year, Week, Date). Direct Lake creates no automatic date hierarchy, so these are the only
drill paths a report gets. A known-dates test on `dim_date` checks these columns in your
dbt build on dates that are easy to get wrong, such as a leap day and ISO week 53.

### Holidays

A holiday is local, so the list is reference data the hub owns: a dbt seed with one row per
locality and day.

| Column | Meaning |
|---|---|
| `calendar_code` | The locality, such as `BE` or `US-NY` |
| `holiday_date` | The day |
| `holiday_name` | Optional label |

Name it in the calendar profile with the locality `dim_date.is_holiday` marks:

```turtle
kairos-ext:holidaySource "seed:public_holidays" ;
kairos-ext:holidayCalendarCode "BE" ;
```

Put the seed in `integration/transforms/dbt/seeds/`, in any subfolder. A name the hub does
not have fails the compile (`calendar.missing-holiday-seed`). The build warns when the seed
lists no date of that code in the calendar's last year: every later year would read "no
holiday". Keep every locality in the one seed, with its own code, so a second country needs
rows, not a new seed.

#### Holidays per country

`is_holiday` marks one locality for every product. When the hub spans countries, keep
`dim_date` neutral and publish the holidays as their own table instead:

```turtle
kairos-ext:holidaySource "none" ;
kairos-ext:holidayTableSource "seed:public_holidays" ;
```

The seed has one row per country and holiday:

| Column | Meaning |
|---|---|
| `country_code` | ISO 3166-1 alpha-2 code, such as `BE` |
| `holiday_date` | The day |
| `holiday_name` | The holiday's name |
| `source` | The official source of the dates, and whether regional days are included |

Every product with the calendar gets `gold_shared.dim_public_holiday`, with no relationships.
A business-day measure picks the country itself, for example
`NETWORKDAYS(start, end, 1, CALCULATETABLE(VALUES(dim_public_holiday[holiday_date]),
dim_public_holiday[country_code] = "BE"))`, and declares `dim_public_holiday.holiday_date` and
`dim_public_holiday.country_code` as column dependencies.

The compile fails when the seed is missing or lacks one of the four columns
(`calendar.holiday-table-seed-columns`). The build fails when a country is listed twice on one
day, when a code is not two letters, or when a country has no holiday in a calendar year:
every day of that year would count as a working day. Which codes exist is the hub's to test,
for example with a `relationships` test to its country list in the seed's properties file.
Another country is more rows, never a new seed.

### Today: the as-of date

`day_offset` is the number of days from the build's as-of date: 0 is today, -1 yesterday,
1 tomorrow. The as-of date is the day the dbt run started, in the calendar's time zone, the
same for every model in the run. Filter on `day_offset` for "last 7 days" or "overdue", and
compute ageing in Gold or in a measure from it.

Never read the clock in an authored model: `getdate()`, `current_date` and the older
`kairos_current_date()` give the warehouse's zone, at the moment each model runs, so a build
that crosses midnight disagrees with itself, and a value that changes every day without a
source change ends up in Silver. `validate-dbt-contracts` warns on each one
(`dbt-contract.clock-read`). Where a model truly needs the date, use
`{{ kairos_as_of_date('<calendar time zone>') }}`.

The calendar's time zone must be an IANA name such as `Europe/Brussels`; anything else fails
the compile (`calendar.invalid-time-zone`).

## 6. Time Intelligence and your own calculation groups

The generated Time Intelligence group is applied first: it takes the precedence one above
your highest calculation group. Its items shift the calendar filter (`PY` moves it a year
back), and your group then reads the shifted period. A date-basis group must therefore
read the calendar selection, not replace it:

```dax
CALCULATE ( SELECTEDMEASURE (),
    TREATAS ( VALUES ( 'dim_date'[full_date] ), fact_shipment[departure_date] ),
    REMOVEFILTERS ( 'dim_date' ) )
```

A filter between the minimum and maximum selected date is wrong for a selection with
gaps, such as all Mondays. The group also has `PQ`, the previous quarter. Year-to-date and
quarter-to-date follow the calendar year; a fiscal year that starts in another month is
reported (`calendar.fiscal-year-not-applied`), and fiscal periods are yours to author.

## 7. Upgrading a hub

- **Incremental Gold facts need one full refresh** to receive the new key columns:
  `dbt build --select <model> --full-refresh`. Gold incremental models now fail on a schema
  change instead of keeping their old columns.
- **Measures and calculation items** that relate a timestamp role through the timestamp
  must name the key; the compile lists each one.
- **Hand-made date columns** beside a timestamp, added as a workaround, can go.
- **A product with its own calculation group gets different numbers** where that group
  wrapped Time Intelligence: prior-period items now return the prior period. Check one
  combination, such as a date basis with `PY`, against a known figure.
- **A placeholder date before 1899-12-30 now fails the build.** It already broke every
  query on its column; map it to null in the binding.
- **Holidays stay off until you name a seed.** An existing `holidaySource` keeps its
  meaning; a `seed:` source needs a `holidayCalendarCode`.
- **`dim_date` changes every day.** `day_offset` is relative to the build, so the calendar
  is rebuilt with each run; a report shows the figures as of the last build.
- **Clock reads in authored models are reported.** Move ageing to Gold or a measure, or use
  `kairos_as_of_date()`.
