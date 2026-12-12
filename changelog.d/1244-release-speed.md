### Performance
- **A hub release takes minutes, not ~17, and a failed publish step re-runs alone.** The
  managed `release-projections.yml` no longer runs `project --target all`, whose output it never
  attached. It skips `validate --ontologies --shapes` when the tag points at a `main` commit
  whose `Full validation` run passed; any other tag, a hotfix tag included, is still validated.
  The run is split into four jobs: `preflight` stops it in seconds when a published release
  already holds the tag; `validate` and `build` run side by side; `build` uploads the assets to a
  draft release; `publish` publishes the draft. When publishing fails, "Re-run failed jobs"
  repeats only that step. The draft is the hand-off instead of `actions/upload-artifact`, which
  does not run on GitHub Enterprise Server. Hubs pick the workflow up with
  `update --refresh-workflows` (#1244).

### Added
- **PR Validation renders the Power BI release archive.** A new `powerbi` job in the managed
  `pr-validate.yml` runs `package-powerbi-release` as a dry run, so a model that fails the
  package checks, the Best Practice Analyzer assertions or the TMDL check blocks the merge
  instead of failing the release after the tag. The job summary shows the archive SHA-256 that
  the release will record for that commit (#1244).

### Changed
- **`dbt-artifacts.zip` is deterministic and ships with a `.sha256` file.** It was built with
  `zip -r`, which stamps each member with its checkout time, so every run produced a different
  SHA-256. It is now packed with fixed timestamps and sorted members, like
  `powerbi-semantic-model.zip`, and its digest appears in the release evidence. The archive no
  longer contains directory entries; extraction recreates the folders from the file paths (#1244).

### Documentation
- **A hub release is cut by pushing the tag only.** The managed `CICD.md` and the
  `kairos-toolkit-ops` skill say not to run `gh release create` by hand, and how to recover when
  someone did (#1244).
