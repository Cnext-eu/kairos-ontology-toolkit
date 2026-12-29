### Documentation
- **Reading a grant table per data product is verified on Fabric (#1305, DD-274).** Two semantic
  models over one grant table each read only their own product's rows, in Direct Lake. DD-274
  records the run, and says that `kairos_condition_value_present` reports a misspelled value
  only when none of the policy's values has a row.
