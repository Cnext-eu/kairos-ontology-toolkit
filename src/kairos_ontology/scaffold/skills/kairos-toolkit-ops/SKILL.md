---
name: kairos-toolkit-ops
description: Release the toolkit and update hub dependencies, managed files, and reference models.
---

# Toolkit Operations

Set `KAIROS_SKILL_CONTEXT=1` before skill-owned CLI calls. Keep a clean working tree and review all
generated diffs.

## Hub update and diagnostics

- `kairos-ontology update --check`: compare installed managed files.
- `kairos-ontology update`: refresh managed instructions, skills, workflows, and templates.
- `kairos-ontology update --upgrade`: resolve the configured stable, preview, or explicit-tag
  channel, update the dependency pin, lock, sync, and refresh managed files.
- `kairos-ontology update --test-ref <ref>`: transactionally test a toolkit Git ref.
- `kairos-ontology update --restore`: restore the dependency captured by `--test-ref`.
- `kairos-ontology update-refmodels`: update the reference-models package to the latest
  pinned release (or `--version <ver>` for a specific version).

After an update, inspect `git diff`, run managed/scaffold tests, and compile representative v5
bindings. A hub then regenerates its tracked output with the new toolkit and commits it, or
`pr-validate.yml` fails on the difference. `update --upgrade` prints all three commands, in
this order:
1. `export-reference-list --all` regenerates seeds of shipped reference lists (DD-257); it
   does nothing in a hub that generated none.
2. `compile --all --emit --confirm-emit`.
3. `project --target erd --target ddd`.

Diagrams and the DDD files carry no toolkit version (#1121), so a release that draws
nothing differently leaves them unchanged.

Updating reference models is explicit, and the hub's own pin is what moves. `update
--upgrade` moves it together with the toolkit; `update-refmodels [--version <tag>]` moves it
alone. A toolkit release never changes a hub's reference models by itself.
- **Before accepting:** inspect the ontology closure (`show-class-inventory --domain
  <domain>`, `explain-term`; never a `.ttl` as text, DD-103) and the compiler diagnostics
  for changed semantics.
- **Then run the three regeneration commands above.** The resulting diff (Silver models,
  contracts, seeds, diagrams) is the upgrade's impact on the hub. `pr-validate.yml`
  rejects any part of it that was not regenerated and committed.

## Toolkit release

1. Work from a clean feature branch and merge reviewed changes to `main`.
2. Update `src/kairos_ontology/__init__.py` and `CHANGELOG.md`. First collect the
   `changelog.d/` fragments with `python scripts/collect_changelog.py --apply`; this is the
   only PR allowed to edit `CHANGELOG.md`, and CI rejects the edit elsewhere. Then promote
   `[Unreleased]` to a dated `## [X.Y.Z]` entry for every bump, RC included, not
   just GA (CI only enforces the entry for GA tags; write one anyway so the
   changelog doesn't read as stale). Run `uv lock` if needed.
3. Run the full relevant tests plus `uv build`.
   **Refresh the BPA snapshot by hand** (DD-238). Microsoft's `BPARules.json` has no releases,
   so check whether it changed since `UPSTREAM_COMMIT` in `core/projections/dbt/bpa_profile.py`
   (`gh api "repos/microsoft/Analysis-Services/commits?path=BestPracticeRules/BPARules.json&per_page=1"`).
   Also check whether `semantic-link-labs` released since `SEMANTIC_LINK_LABS_PIN` in
   `bpa_notebook.py`, and `fabric-cicd` since `FABRIC_CICD_PIN` in `deploy_pins.py` (DD-239;
   update the version in the deploy workflow template too, and recheck the
   `FabricWorkspace` and `publish_all_items` signatures). If either moved:
   - re-vendor `bpa_rules/BPARules.json`;
   - update the commit, date and pin;
   - verify the notebook's Semantic Link Labs calls still exist;
   - triage every rule `tests/test_bpa_profile.py` reports, and bump `PROFILE_VERSION`
     if any disposition changed;
   - run `python scripts/generate_bpa_profile.py`.

   A changed notebook template is a changed dataplatform file. Record its outgoing bytes as a
   superseded generation before updating its digest in `tests/test_workflow_refresh.py`.

   Scaffolded workflows pin every action to a commit SHA with its release as a comment
   (`uses: owner/action@<sha> # vX.Y.Z`, #1124); `tests/test_action_pins.py` enforces it.
   To bump an action, resolve the new tag's commit
   (`gh api repos/<owner>/<action>/git/ref/tags/<tag>`, dereferencing an annotated tag),
   change the SHA and the comment together in every template, and record each outgoing
   template as a superseded generation.
4. Commit with DCO sign-off, open the PR, merge to `main`.
5. Tagging is automatic: `release.yml` detects the `__version__` change on the push
   to `main`, tags the merged commit itself, and builds + publishes — no manual
   `git tag`/`git push` step. (Hotfix branches, which never push to `main`, are the
   one exception — tag those directly per `docs/RELEASING.md` §4.)
6. Verify the release workflow and attached wheel/sdist with `gh`.

Use SemVer: fixes are patch, compatible features minor, and breaking contracts major. RC/beta/alpha
versions use PEP 440 in `__version__` and matching Git tags. Never publish when managed skill pairs,
reference assets, or package tests drift.

## Hub and dataplatform release operations

A separate, adjacent concern from the toolkit's own release above: releasing a **hub or
dataplatform repository** that this toolkit scaffolds. Keep the two apart — do not apply the
toolkit's own SemVer/tag/CHANGELOG rules to a hub or dataplatform repo.

- **Hub release:** tag the validated `main` commit (the same commit whose PR already regenerated
  and diff-checked the tracked publish output). When Gold is configured, `kairos-ontology
  package-powerbi-release` (`cli/package_powerbi_release.py`) packages and checksums
  `powerbi-semantic-model.zip`; the generated `release-projections.yml` then validates the
  already-tracked dbt bytes at that tag rather than regenerating them, and records the hub commit
  SHA and archive SHA-256 as release evidence. Push the tag and nothing else: the workflow creates
  the release (as a draft, published after validation), and a release created by hand with
  `gh release create` stops it in its `preflight` job. Recover by deleting that release, not the
  tag, and re-running the workflow; a failed publish step re-runs on its own.
- **Hotfix and forward-port:** the generated `CICD.md`'s hotfix section documents the exact-SHA
  hub/dataplatform hotfix and forward-port flow. Point users there rather than re-describing it in
  this skill.
- **Managed-guide updates:** `CICD.md` and `CONTRIBUTING.md` are managed files. The same
  `update`/`update --upgrade` mechanism documented above for the toolkit's own managed files now
  also carries these two guides into hub and dataplatform repositories.
