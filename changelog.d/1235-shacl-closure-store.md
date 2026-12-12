### Fixed

- **`validate --all` passes SHACL again on 5.38.0 pre-releases** (#1235). Since 5.38.0rc1 the ontology closure is built on a store that is not context aware (#1225), and pyshacl 0.40, which hubs install, refuses such a store, so every domain failed SHACL and the managed `pr-validate.yml` failed on every hub. Validation now hands pyshacl a default-store copy and validates it in place: one copy, as before 5.38.0rc1, and the loader's cached closure is never changed. A crash inside SHACL now reads "SHACL could not run (<error type>): ..." instead of looking like a shape violation.

### Changed

- Minimum pyshacl is now 0.40.2 (was 0.30.1), and the toolkit's lock moves from 0.31.0 to 0.40.2 (owlrl 7.1.4 to 7.6.2 with it), so the toolkit's CI tests the versions a hub installs. The lock's older pyshacl is why the #1235 bug passed CI.
