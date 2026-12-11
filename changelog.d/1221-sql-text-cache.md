### Performance
- **`compile --all` scans each dbt model's SQL once instead of once per consumer.** Scope
  resolution, the dependency walk, bound columns, bound relations and the plan-time closure
  each re-scanned the same contracted SQL for `ref()` and `source()` calls and comments, in
  every domain. The scanners now remember each SQL text they have seen. The text is the
  cache key, so an edited file is always scanned afresh. Output is unchanged.
