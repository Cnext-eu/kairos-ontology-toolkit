### Fixed
- **A seed or model that only a properties-YAML test `ref()`s is now emitted (#1270).**
  `compile --emit` used to publish an authored seed only when a `.sql` file in the binding's
  dependency closure `ref()`ed it. A `relationships` test (`to: "ref('x')"`) or another
  generic test argument in a published properties document -- a closure model's YAML, or a
  seed's own `seeds/<name>.yml` -- never pulled its target in, so the downstream dbt project
  silently disabled the test in every environment. Both closure walks now treat such a
  `ref()` as an edge of the model or seed entry it sits in, and follow it to a fixpoint: a
  seed's docs can pull in another seed, or the hub-authored `int_reference__*` union model a
  DD-257 crosswalk tests against. Only test values count; YAML comments and descriptions do
  not. Hubs that use the pattern will see extra seeds or models emitted under
  `medallion/dbt/` and a changed provenance hash; hubs without it compile byte-identically.
  A test `ref()` that names nothing authored and no generated model now gets a non-blocking
  `dbt-source.properties-ref-unresolved` warning naming the properties document, because
  dbt would disable that test.
