### Fixed
- **The Gold security coverage check no longer crashes on the generated calendar, and a
  coverage proof that did not run now fails `compile --check`.** In 5.35.0 the coverage check
  raised `KeyError: 'dim_date'` when the shortest route from an entitlement table to an
  uncovered fact ran through the calendar, which is related to the product's facts but is
  not one of its tables. `compile --all --check` and `--emit` reduced that crash to a note
  and exited 0, so a hub with `gold.security: required` and uncovered facts passed the check
  and CI. The check now names the route through the calendar and reports every
  `security.uncovered-table` finding. When a product requires security and its shape pass
  fails or raises, the run now fails with the new `security.coverage-unchecked` error,
  because a skipped proof is not a pass. A product that does not require security still
  gets a note, as before. Hubs on 5.35.0 with security enabled should re-run
  `compile --all --check` after upgrading: facts that passed before may now be reported as
  uncovered. (#1188)
