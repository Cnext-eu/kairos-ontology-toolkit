### Added
- **`dim_date` has `weekday_name`, `day_of_week` and `year_month`.** Reports asked for the
  weekday name ("Monday") and a year-month ("2026-12") and had to add them as calculated
  columns in every report. The generated calendar now carries `day_of_week` (ISO 8601, 1 =
  Monday to 7 = Sunday, independent of `@@DATEFIRST`), `weekday_name` (sorted by
  `day_of_week` in the semantic model, as `month_name` is by `month_number`) and
  `year_month` (`yyyy-MM`, which sorts chronologically as text), on Fabric and Databricks.
  The columns are added, so existing models and reports keep working; re-emit Gold to get
  them. The `gold.calendar-unsorted` check now covers `weekday_name` too. (#1206)
