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

### Today: the as-of date

`day_offset` is the number of days from the build's as-of date: 0 is today, -1 yesterday,
1 tomorrow. The as-of date is the day the dbt run started, in the calendar's time zone, the
same for every model in the run. Filter on `day_offset` for "last 7 days" or "overdue".

Never read the clock in an authored model: `getdate()`, `current_date` and the older
`kairos_current_date()` give the warehouse's zone, at the moment each model runs, so a build
that crosses midnight disagrees with itself, and a value that changes every day without a
source change ends up in Silver. `validate-dbt-contracts` warns on each one
(`dbt-contract.clock-read`). Where a model truly needs the date, use
`{{ kairos_as_of_date('<calendar time zone>') }}`.

The calendar's time zone must be an IANA name such as `Europe/Brussels`; anything else fails
the compile (`calendar.invalid-time-zone`).

### Ageing, days past and due status: as-of columns

A column a report puts on an axis, a slicer or a page filter, such as an ageing bucket or a
due status, cannot be a measure. Declare it in the domain's Gold extension instead
([DD-269](https://github.com/Cnext-eu/kairos-ontology-toolkit/blob/main/docs/dev/decisions/dd-269-a-domain-computes-days-and-buckets-against-the-as-of-date-in-gold.md)):
the Gold SQL computes it against the build's as-of date, and Silver never changes because of it.

```turtle
billing:InvoiceDaysPastDue a kairos-ext:AsOfDays ;
  rdfs:comment "Days the invoice is past its due date; zero or less while it is not due." ;
  kairos-ext:asOfTable "fact_invoice" ;
  kairos-ext:asOfColumnName "days_past_due" ;
  kairos-ext:asOfDirection "since" ;            # "until" counts days left
  kairos-ext:asOfDateColumn "due_date" .
  # Only on some rows: kairos-ext:asOfConditionColumn "status_code" ;
  #                    kairos-ext:asOfConditionValue "OPEN" .

billing:InvoiceAgeing a kairos-ext:AsOfBucket ;
  kairos-ext:asOfTable "fact_invoice" ;
  kairos-ext:asOfColumnName "ageing_bucket" ;
  kairos-ext:asOfDaysColumn "days_past_due" ;
  kairos-ext:asOfBucket ( "Not Due=..0" "Overdue 1-30 Days=1..30" "Overdue 31+ Days=31.." ) ;
  kairos-ext:asOfEmptyLabel "Unknown" .
```

- The days are whole days from the date to the as-of date (`since`), or the reverse
  (`until`), empty when the date is empty or the row fails the condition. Date and condition
  columns come from the table's Silver model, even one you exclude from Gold.
- The ranges include both bounds, may be open (`..0`, `31..`), and must give every whole
  number of days one label. The label sorts in the list's order, the empty label last, through
  a hidden `ageing_bucket_order` column; the dbt build tests that every row holds a label.
- Not on an incremental Gold table, and the domain needs a calendar profile: the as-of date is
  taken in its time zone.

**Moving a column from Silver to Gold.** Declare the as-of column under the same name, remove
the computation from the authored model, its carried field from the binding and its line from
the contract, then regenerate. Reports keep reading the same column; its Silver copy is gone.

### Holidays and working days

`dim_date` holds no holidays: which days count is your business's convention (public,
regional, port and company closures), and it differs per country. Keep the list as a hub
reference list, a seed with its class and binding as in
[Use reference data](use-reference-data.md), with one row per locality and day. A working-day
measure reads it and picks the locality, for example as the holiday table of `NETWORKDAYS`.
`holidaySource` on the calendar profile only records your policy: `is_holiday` is false for a
`none-...` value and empty for any other. A `seed:` value fails the compile
(`calendar.holiday-seed-retired`): the calendar no longer reads a seed.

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

### Time Intelligence needs a period in context

The items shift the dates in context, so the result is only a comparison when those dates are
one complete period. On these pages it is not:

| On the page | What the report shows |
|---|---|
| No year selected | The value and `PY` cover almost the same dates, so `YoY Δ` is close to 0 |
| A page filter such as `year_number > 2021` | The two ranges differ only at their ends, so `YoY %` can have the wrong sign |
| The current year selected, or a relative date filter "this year" | The year so far is compared with all of last year |

For those pages, add the group below to the product. Do not write the comparison out per
measure with `TODAY()` or `MAX(year_number)`: the copies drift, and they repeat these errors.

### The Year in View group

- **The year in view** is the highest year in context that is not after the as-of year. With
  no year selected, that is the as-of year.
- **The period** is the dates in context within that year, up to the as-of date.
- **The prior period** is exactly that period, one year back. A month, quarter, week or day
  selection carries through.

Copy it into `model/products/<product>.ttl` and link it with
`kairos-ext:calculationGroup sales:YearInView` on the product's resource. It needs only the
product's calendar and an active date role; change nothing but the prefix.

<!-- year-in-view-group: compiled by tests/test_year_in_view_guide.py -->
```turtle
sales:YearInView a kairos-ext:CalculationGroup ;
  kairos-ext:calculationGroupId "year-in-view" ;
  kairos-ext:calculationGroupDisplayName "Year in View" ;
  kairos-ext:calculationGroupPrecedence 20 ;     # above a date-basis group
  kairos-ext:calculationItem sales:YearInViewSelected, sales:YearInViewPrevious,
    sales:YearInViewTwoAgo, sales:YearInViewChange, sales:YearInViewChangePct .

sales:YearInViewSelected a kairos-ext:CalculationItem ;
  kairos-ext:calculationItemName "Selected Year" ;
  kairos-ext:calculationItemOrdinal 0 ;
  kairos-ext:calculationItemExpression """
  VAR _asof =
      CALCULATE ( MAX ( 'dim_date'[year_number] ), REMOVEFILTERS ( 'dim_date' ), 'dim_date'[day_offset] = 0 )
  VAR _year =
      CALCULATE ( MAX ( 'dim_date'[year_number] ), KEEPFILTERS ( 'dim_date'[year_number] <= _asof ) )
  RETURN
      CALCULATE (
          SELECTEDMEASURE (),
          KEEPFILTERS ( 'dim_date'[year_number] = _year ),
          KEEPFILTERS ( 'dim_date'[day_offset] <= 0 )
      )
  """ ;
  kairos-ext:calculationItemColumnDependency
    "dim_date.year_number", "dim_date.day_offset", "dim_date.full_date" .

sales:YearInViewPrevious a kairos-ext:CalculationItem ;
  kairos-ext:calculationItemName "Previous Year" ;
  kairos-ext:calculationItemOrdinal 1 ;
  kairos-ext:calculationItemExpression """
  VAR _asof =
      CALCULATE ( MAX ( 'dim_date'[year_number] ), REMOVEFILTERS ( 'dim_date' ), 'dim_date'[day_offset] = 0 )
  VAR _year =
      CALCULATE ( MAX ( 'dim_date'[year_number] ), KEEPFILTERS ( 'dim_date'[year_number] <= _asof ) )
  RETURN
      CALCULATE (
          SELECTEDMEASURE (),
          CALCULATETABLE (
              DATEADD ( 'dim_date'[full_date], -1, YEAR ),
              KEEPFILTERS ( 'dim_date'[year_number] = _year ),
              KEEPFILTERS ( 'dim_date'[day_offset] <= 0 )
          )
      )
  """ ;
  kairos-ext:calculationItemColumnDependency
    "dim_date.year_number", "dim_date.day_offset", "dim_date.full_date" .

sales:YearInViewTwoAgo a kairos-ext:CalculationItem ;
  kairos-ext:calculationItemName "Two Years Ago" ;
  kairos-ext:calculationItemOrdinal 2 ;
  kairos-ext:calculationItemExpression """
  VAR _asof =
      CALCULATE ( MAX ( 'dim_date'[year_number] ), REMOVEFILTERS ( 'dim_date' ), 'dim_date'[day_offset] = 0 )
  VAR _year =
      CALCULATE ( MAX ( 'dim_date'[year_number] ), KEEPFILTERS ( 'dim_date'[year_number] <= _asof ) )
  RETURN
      CALCULATE (
          SELECTEDMEASURE (),
          CALCULATETABLE (
              DATEADD ( 'dim_date'[full_date], -2, YEAR ),
              KEEPFILTERS ( 'dim_date'[year_number] = _year ),
              KEEPFILTERS ( 'dim_date'[day_offset] <= 0 )
          )
      )
  """ ;
  kairos-ext:calculationItemColumnDependency
    "dim_date.year_number", "dim_date.day_offset", "dim_date.full_date" .

sales:YearInViewChange a kairos-ext:CalculationItem ;
  kairos-ext:calculationItemName "YoY Δ" ;
  kairos-ext:calculationItemOrdinal 3 ;
  kairos-ext:calculationItemExpression """
  VAR _asof =
      CALCULATE ( MAX ( 'dim_date'[year_number] ), REMOVEFILTERS ( 'dim_date' ), 'dim_date'[day_offset] = 0 )
  VAR _year =
      CALCULATE ( MAX ( 'dim_date'[year_number] ), KEEPFILTERS ( 'dim_date'[year_number] <= _asof ) )
  VAR _current =
      CALCULATE (
          SELECTEDMEASURE (),
          KEEPFILTERS ( 'dim_date'[year_number] = _year ),
          KEEPFILTERS ( 'dim_date'[day_offset] <= 0 )
      )
  VAR _prior =
      CALCULATE (
          SELECTEDMEASURE (),
          CALCULATETABLE (
              DATEADD ( 'dim_date'[full_date], -1, YEAR ),
              KEEPFILTERS ( 'dim_date'[year_number] = _year ),
              KEEPFILTERS ( 'dim_date'[day_offset] <= 0 )
          )
      )
  RETURN
      IF ( NOT ISBLANK ( _current ) || NOT ISBLANK ( _prior ), _current - _prior )
  """ ;
  kairos-ext:calculationItemColumnDependency
    "dim_date.year_number", "dim_date.day_offset", "dim_date.full_date" .

sales:YearInViewChangePct a kairos-ext:CalculationItem ;
  kairos-ext:calculationItemName "YoY %" ;
  kairos-ext:calculationItemOrdinal 4 ;
  kairos-ext:calculationItemExpression """
  VAR _asof =
      CALCULATE ( MAX ( 'dim_date'[year_number] ), REMOVEFILTERS ( 'dim_date' ), 'dim_date'[day_offset] = 0 )
  VAR _year =
      CALCULATE ( MAX ( 'dim_date'[year_number] ), KEEPFILTERS ( 'dim_date'[year_number] <= _asof ) )
  VAR _current =
      CALCULATE (
          SELECTEDMEASURE (),
          KEEPFILTERS ( 'dim_date'[year_number] = _year ),
          KEEPFILTERS ( 'dim_date'[day_offset] <= 0 )
      )
  VAR _prior =
      CALCULATE (
          SELECTEDMEASURE (),
          CALCULATETABLE (
              DATEADD ( 'dim_date'[full_date], -1, YEAR ),
              KEEPFILTERS ( 'dim_date'[year_number] = _year ),
              KEEPFILTERS ( 'dim_date'[day_offset] <= 0 )
          )
      )
  RETURN
      DIVIDE ( _current - _prior, ABS ( _prior ) )
  """ ;
  kairos-ext:calculationItemFormatString '"0.0%"' ;
  kairos-ext:calculationItemColumnDependency
    "dim_date.year_number", "dim_date.day_offset", "dim_date.full_date" .
```

Before you use it:

- **Rows dated after the as-of date are left out**, such as planned departures. Use the plain
  measure for a forward-looking visual.
- **Do not combine it with Time Intelligence** on one visual: the two shifts add up.
- **Give it a higher precedence than a date-basis group**, so that group reads the shifted
  period.
- **Only future years selected** gives an empty result.
- **Put the items on the columns of a matrix, or use a measure that applies an item** (below).
  A visual-level filter on the group is copied into every bookmark.

These items were checked on Fabric against values computed outside DAX
([DD-273](https://github.com/Cnext-eu/kairos-ontology-toolkit/blob/main/docs/dev/decisions/dd-273-a-measure-applies-a-calculation-item-by-declaring-its-group.md)).
Databricks was not part of that check.

### A measure that applies an item

Conditional formatting, and any visual that accepts only measures, needs the comparison as a
measure. Declare the group and apply its item, so the rule stays in the group:

<!-- year-in-view-measure: compiled by tests/test_year_in_view_guide.py -->
```turtle
sales:AmountYoYPct a kairos-ext:Measure ;
  kairos-ext:measureId "sales.amount-yoy-pct" ;
  kairos-ext:measureDisplayName "Amount YoY %" ;
  kairos-ext:measureDefinition "Change of Total Amount in the year in view against the same period a year earlier." ;
  kairos-ext:measureExpression "CALCULATE([Total Amount], 'Year in View'[Year in View] = \"YoY %\")" ;
  kairos-ext:measureDependency sales:TotalAmount ;
  kairos-ext:measureCalculationGroupDependency "year-in-view" ;
  kairos-ext:measureLifecycleState "provisional" ;
  kairos-ext:measureDataType "decimal" ;
  kairos-ext:measureFormatString "0.0%" ;
  kairos-ext:measureFolder "Finance" .
```

- The value is a `calculationGroupId` of the product, or `time-intelligence` for the generated
  group, whose column is `'Time Intelligence'[Time Calculation]`.
- An item name the group does not have fails the compile (`measure.unknown-calculation-item`).
  Power BI would show the plain measure, without an error.
- The measure keeps its own format, so one that applies a percentage item declares a
  percentage format.
- **Keep it off pages with a date-basis slicer.** Power BI applies the slicer to this measure
  first, which removes the calendar filter the item needs, and the numbers are wrong. On those
  pages put the item itself on the visual.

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
- **`dim_date` changes every day.** `day_offset` is relative to the build, so the calendar
  is rebuilt with each run; a report shows the figures as of the last build.
- **Clock reads in authored models are reported.** Move ageing to an as-of column in Gold
  (see above) or a measure, or use `kairos_as_of_date()`.
