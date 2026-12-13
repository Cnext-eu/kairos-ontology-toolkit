### Fixed
- **The holiday seed a calendar reads is published with the generated dbt project.** With
  `holidaySource "seed:<name>"` (5.38.0), `dim_date` refs the hub seed, but a seed reached the
  generated project only through a binding's `ref()` closure. A seed only the calendar read was
  left behind, and `dbt parse` failed downstream. The seed and its properties file are now
  planned with the domain and join its provenance, so editing the seed is caught by the drift
  check.
