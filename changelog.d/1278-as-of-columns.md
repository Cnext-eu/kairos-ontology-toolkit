### Fixed
- **As-of columns (DD-269): five defects fixed.** Hubs that declare no as-of column are not
  affected.
  - **They can be hidden or excluded.** `goldHideColumn` and `goldExcludeColumn` on an
    as-of column failed with `gold.unknown-hidden-column` / `gold.unknown-excluded-column`.
    Both now work. An excluded days column still feeds its bucket, and an excluded bucket
    takes its `_order` column with it. The order column cannot be excluded on its own.
  - **Bucket labels are sized in bytes.** Fabric Warehouse sizes `VARCHAR(n)` in UTF-8
    bytes, so an accented label such as "Non échu" was truncated and the dbt build failed.
  - **The condition column is spelled as Silver spells it.** `asOfConditionColumn
    "Status_Code"` for Silver `status_code` emitted `Status_Code` into the SQL.
  - **A days column on a timestamp warns on a calendar outside UTC**
    (`calendar.timestamp-day-is-stored-day`), as calendar roles already did. It counts
    from the day the value was stored in. Excuse it on the table with a
    `kairos-ext:practiceException` when the source stores local time.
  - **All-blank condition values fail at compile** (`gold.as-of-condition-incomplete`)
    instead of emitting `in ()`, which failed at dbt build (#1278).
