### Fixed
- **`propose-alignment` says when a domain is skipped because a table's reference class is
  ambiguous (#696).** When confirmed concepts give one name to several classes, the table is
  skipped before any AI call. A domain with only such tables was reported as "no reference model
  resolved", and `dom-<domain>.unresolved-anchors.yaml`, where the class is chosen, was not
  written, so it was skipped again on every run. The message now names the tables and candidate
  classes, and the file is written.
