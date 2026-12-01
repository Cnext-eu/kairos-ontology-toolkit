### Added
- **Three more Time Intelligence items: `PY-2`, `QoQ %` and `YoY Δ`.** Legacy reports show
  a three-year trend, a quarter-on-quarter change and the absolute year-on-year difference
  (for example a weight difference against last year). A hub cannot author these per
  measure, because a measure naming the calendar column in `DATEADD` counts the calendar as
  a second home table (#1172), so they are calculation items that apply to every measure.
  They are appended after the existing items, so no existing ordinal changes; `QoQ %` is
  formatted as a percentage, and `PY-2` and `YoY Δ` keep the measure's own format (#1110).
