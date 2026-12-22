### Changed
- **`compile --emit` no longer writes `metadata/<domain>.provenance.json` into the tracked dbt
  package (DD-270).** The file recorded the digest of every authored input in a domain's import
  closure, so it changed on every input edit, whether or not a model did, and two pull requests
  conflicted on its roll-up hash and on the manifest line that recorded it. On a 17-domain hub
  that forced a "merge `main` and emit again" commit on most concurrent merges. The emitted tree
  now changes only when generated output changes. Run `compile --all --emit --confirm-emit` once
  after upgrading: the emit removes the old files and their manifest entries. A consumer that
  read the file from the Git package finds it in the release's `dbt-artifacts.zip` instead.
- **`release-projections.yml` builds `dbt-artifacts.zip` with `package-dbt-release`.** The
  archive is the tracked dbt package unchanged, plus the provenance file for every emitted
  domain. It stays deterministic. The release `build` job now compiles every emitted domain's
  plan to produce those files.
- **`pr-validate.yml` and `managed-check.yml` run on `merge_group`.** A hub that enables a merge
  queue for `main` has every pull request validated against current `main` and everything
  queued ahead of it. Nothing changes until a queue is enabled. `CICD.md` explains when to
  enable one. Refresh the three workflows with `kairos-ontology update --refresh-workflows`.

### Added
- **`kairos-ontology package-dbt-release`.** Zips the emitted dbt project and adds
  `metadata/<domain>.provenance.json` for every emitted domain. Without `--confirm-emit` it
  writes nothing and prints the SHA-256 the archive would have. It refuses a domain whose
  compile plan is blocked, and a symlink in the emitted tree.

### Removed
- **The `compile.stale-dependent` warning and the `stale_dependent_domains` key of
  `compile --format json`.** They compared the working tree with the tracked provenance files,
  which no longer exist. A per-domain emit that leaves another domain's output stale is
  reported by the drift gate as a diff of generated models.
