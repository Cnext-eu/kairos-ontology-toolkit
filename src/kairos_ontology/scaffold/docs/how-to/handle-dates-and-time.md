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

## 4. Upgrading a hub

- **Incremental Gold facts need one full refresh** to receive the new key columns:
  `dbt build --select <model> --full-refresh`. Gold incremental models now fail on a schema
  change instead of keeping their old columns.
- **Measures and calculation items** that relate a timestamp role through the timestamp
  must name the key; the compile lists each one.
- **Hand-made date columns** beside a timestamp, added as a workaround, can go.
