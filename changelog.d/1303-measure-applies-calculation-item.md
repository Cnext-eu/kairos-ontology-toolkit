### Added
- **A measure can apply an item of a calculation group (#1303, DD-273).** Declare the group
  with `kairos-ext:measureCalculationGroupDependency`: its `calculationGroupId`, or
  `time-intelligence` for the built-in group. The measure's DAX may then filter the group's
  column, for example `CALCULATE([Volume], 'Time Intelligence'[Time Calculation] = "PY")`.
  Conditional formatting needs a measure as its input, so a comparison used for a colour had to
  be written out again by hand; now the rule stays in the group. The compile fails on an unknown
  group and on an item name, written as text, that the group does not have. The measure keeps
  its own format string: give one that applies a percentage item a percentage format. Do not
  use such a measure on a page with a slicer on a date-basis group: it does not follow the
  slicer and shows wrong numbers. A product that does not use the term gets identical output.
