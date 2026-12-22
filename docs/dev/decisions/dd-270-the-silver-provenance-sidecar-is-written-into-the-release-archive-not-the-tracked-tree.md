# DD-270: The Silver provenance sidecar is written into the release archive, not the tracked tree

**Status:** Accepted
**Date:** 2026-12-23
**Affects:** `cli/compile.py` (`_emit_compile_artifacts`; `_stale_dependent_domains` and the
`compile.stale-dependent` warning removed), `cli/package_dbt_release.py` (new, registered in `cli/main.py`),
`core/release_archive.py`, `_SUPERSEDED_WORKFLOW_TEMPLATES` in `cli/shared.py`, the managed hub workflows `pr-validate.yml`, `managed-check.yml` and
`release-projections.yml`. Amends
[DD-218](dd-218-emitted-artifacts-carry-their-own-provenance-sidecar-not-a-manifest-schema-bump.md).
**Issue:** #1274

### Context

DD-218 made `metadata/<domain>.provenance.json` an ordinary emitted artifact. It records the
sha256 of every authored file in the domain's transitive import closure and one roll-up,
`provenanceHash`. Being domain-owned, its own sha256 is recorded in the domain manifest.

The dbt package is tracked in the hub, so the sidecar was tracked too. That has a cost DD-218
did not weigh:

- An edit to one shared ontology file rewrites the sidecar of every domain that imports it,
  and so the manifest of each of those domains, whether or not any model changes.
- Each sidecar has one `provenanceHash` line and each manifest one line for the sidecar's
  digest. Two pull requests that touch different inputs of the same closure both rewrite those
  lines, so Git reports a conflict although neither changed the other's output.

On a 17-domain hub, 83 pull requests merged in two weeks produced about 48 "merge `main` and
emit again" commits. Of the 40 most recent, 22 needed no human decision.

Nothing in the toolkit reads the tracked sidecar to protect a consumer. The drift gates emit
again and diff the real output. A dataplatform pins the package by full commit SHA, which fixes
every byte. The only reader was the `compile.stale-dependent` warning (#796), which reported
that a per-domain emit had left other domains' sidecars stale: a problem the sidecar created.

### Decision

1. **`compile --emit` does not write the Silver sidecar.** The tracked dbt tree holds no digest
   of the authored inputs. An edit that changes no generated model changes no tracked byte, and
   two pull requests conflict in the tree only where their generated output overlaps. A hub
   upgrades by emitting once: the old sidecar is manifest-owned, so the next emit removes it.

2. **`package-dbt-release` writes it into `dbt-artifacts.zip`.** The command zips the emitted
   tree as it is on disk and adds one sidecar per domain that has a domain manifest in the
   tree. A Silver sidecar found in the tree, left by an older emit, is never packaged. The
   document, its schema id and its path are unchanged from DD-218. The command
   refuses a domain whose compile plan is blocked, because the emitted output could then not be
   tied to the authored inputs, and a symlink in the tree. Without `--confirm-emit` it writes
   nothing and prints the SHA-256 the archive would have. `release-projections.yml` runs it in
   place of the inline archive step.

3. **The PR workflows run on `merge_group`.** The hash conflicts were also what enforced the
   DD-206 rule that CI validates the prospective merge result: any two pull requests with
   overlapping closures had to be merged and emitted in sequence. Without them, two pull
   requests that do not overlap textually but do interact (one adds a property to a shared
   class, the other adds an entity that inherits it) can both merge, and `main` then holds
   output no emit produces. `pr-validate.yml` and `managed-check.yml` therefore gain the
   `merge_group` trigger, so a hub that enables a merge queue has each pull request tested
   against current `main` and everything queued ahead of it. The trigger does nothing until a
   queue is enabled. The toolkit does not enable one: it is a repository ruleset, and merge
   queues are not available on every GitHub plan. `CICD.md` documents the queue and the
   fallback, requiring branches to be up to date.

4. **The `compile.stale-dependent` warning is removed**, with its `stale_dependent_domains`
   JSON key. It compared the working tree with the tracked sidecars, which no longer exist.
   A per-domain emit can still leave another domain's real output stale. The drift gate
   reports that as a diff of generated models, which is the actual fault and no longer a
   hash-only diff.

### Consequences

The release archive is no longer only tracked bytes. The sidecar is the one generated member.
It is a pure function of the tagged commit and the locked toolkit version, so the archive stays
deterministic and DD-206's rule that a release does not regenerate the emitted output holds:
every other member is the tracked file, unchanged. The manifests in the archive do not list the
sidecar, because the compiler does not own it.

A consumer that pins the Git package by SHA no longer finds the sidecar in it. It is in the
release archive for a released commit, and `package-dbt-release` in a checkout of the hub
produces it for any other. A consumer that can pin the hub by SHA can read the hub at that SHA.

The release `build` job compiles every emitted domain's plan to build the sidecars. It did not
compile for the dbt archive before.

The Gold lane is unchanged. `emit-gold` still writes `metadata/<domain>-gold.provenance.json`
into `ontology-hub-publish/powerbi`, which is not tracked, so it never conflicted.

A hub without a merge queue or an up-to-date-branch rule can now merge two interacting pull
requests. `Full validation` on `main` catches it after the merge, and every open pull request's
drift gate fails until `main` is emitted again.

Rejected:

- **Keeping the sidecar tracked without `provenanceHash` and without its digest in the
  manifest.** The manifest is a closed `{path, sha256}` document, so omitting the digest needs
  a schema change that DD-218 rejected, or an unowned sidecar. Every input edit would also
  still rewrite the sidecars of all importing domains.
- **Narrowing the recorded closure to the inputs that affect a domain's output.** Compile reads
  the whole import closure (DD-243), and which inherited terms matter is not known per file.
  The roll-up line would still conflict.
- **An opt-in flag to keep the tracked sidecar.** Two shapes of the tracked tree, for a file
  nothing reads.
- **A managed workflow that merges `main` and emits again on every open pull request.** It
  automates the cost instead of removing it. It may still be worth having for conflicts in real
  generated output; that is a separate decision.
