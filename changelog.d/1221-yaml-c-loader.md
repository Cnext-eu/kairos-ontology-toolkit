### Performance
- **The compiler parses YAML with libyaml's C loader again.** The speed-up from #968 was
  silently undone in 5.24.0, when an automated security fix replaced the C safe loader with
  the pure-Python `yaml.safe_load`. Since then every `compile` and `compile --all` has parsed
  bindings, contracts, ledgers and dbt properties files several times more slowly. The C safe
  loader is back, the dbt properties scan now uses it too, and a test fails if the loader is
  swapped out again. Output is unchanged, and both loaders are safe loaders.
