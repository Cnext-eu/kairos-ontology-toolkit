### Fixed
- **`compile --all --emit` regenerates the shared calendar after a toolkit upgrade.** A hub
  with two domains that declare a calendar could not regenerate its output after an upgrade
  that changed `dim_date`, which 5.38.0rc5 does. The first domain re-emitted was compared
  with the other domain's `dim_date` from the previous toolkit, and the difference was
  reported as two domains disagreeing about the calendar: the emit stopped with a traceback
  (`SharedGoldUnionError`). A whole-hub emit now rebuilds `models/gold/shared/` from the
  domains of that run, so two calendars that really disagree still fail. A single-domain
  emit over output from an older toolkit still fails, now as a plain error that says to run
  `compile --all --emit`.
