### Fixed
- **The advisory BPA notebook runs again after a deploy (#982).** Fabric blocks `%pip install` in
  a notebook started by a job, so the notebook failed at its first cell and the deploy only
  logged a warning. The deploy workflow now sets `_inlineInstallationEnabled`. Found in the first
  live run. Get it with `kairos-ontology update --refresh-workflows`. **If you declared the deploy
  workflow customized, add the parameter to its BPA step by hand.**
- The notebook recognises rules whose name quotes a word, such as "Provide format string for
  'Date' columns". It reported them as `unprofiled`.
