# Compile and emit

**Skill:** `kairos-execute-project`

Compilation is stateless and deterministic: the same authored inputs always produce the
same artifacts.

## The three modes

```bash
# Validate. Writes nothing.
kairos-ontology compile billing --check

# Show the normalised plan the compiler derived. Writes nothing.
kairos-ontology compile billing --explain --format json

# Produce artifacts. The only side-effecting mode.
# Emit every domain: see "Emit the whole hub" below.
kairos-ontology compile --all --emit --confirm-emit
```

`--check` and `--explain` combine. `--emit` is mutually exclusive with both and requires
`--confirm-emit`, so a design-time session cannot emit by accident.

## Emit the whole hub

For `--check` and `--explain`, `--all` is a wall-clock optimisation: each domain is
analysed independently and they only share the process's read-only parse caches.

For `--emit` on a hub with more than one domain, use it before you commit. A domain
reads every ontology and contract in its transitive import closure, so editing one
domain's `.ttl` or contract can change the generated models of every domain that
imports it. Emitting only the domain you changed succeeds, reports success, and can
leave another domain's committed output stale:

```bash
kairos-ontology compile --all --emit --confirm-emit
```

This is exactly what CI's drift gate runs, so a partial emit that left something
stale fails there.

A per-domain `compile <domain> --emit --confirm-emit` is correct on a single-domain
hub, or when nothing else imports what you changed. The command does not check that
for you.

An edit that changes no generated model changes no file in the emitted tree. The tree
holds no digest of the authored inputs (DD-270), so two pull requests conflict in it
only where their generated output overlaps.

## Where output goes

`../ontology-hub-publish/medallion/dbt`, a **sibling** of the hub. The location is fixed
and not configurable. Emission is manifest-owned and atomic: `.kairos-compile-manifest.*.json`
records every file the compiler owns, so a re-emit prunes what is no longer generated and
refuses to overwrite a file it does not own.

## Warehouse schemas

Each generated model sets its warehouse schema in its own `config()`; `dbt_project.yml`
declares none.

- **Silver** lands in `silver` for every domain. A domain that needs its own schema, so
  that SQL access can be granted per domain (`GRANT SELECT ON SCHEMA::silver_financial`),
  sets it on its ontology:

  ```turtle
  <https://example.org/ontology/financial> a owl:Ontology ;
      kairos-ext:silverSchema "silver_financial" .
  ```

  The model files stay under `models/silver/<domain>/`. The value must be a plain
  identifier (letters, digits, underscores); `silver_data-quality` fails with
  `silver.schema-invalid`. Changing it moves the domain's tables to the new schema on the
  next build: grant the new schema and drop the old tables once nothing reads them.
- **Gold** lands in the domain's `goldSchema`. Use `gold_<domain>` with underscores
  (`gold_reference_data`); a hyphenated name warns with `gold.schema-not-portable`.

Name schemas by layer and domain, never by data product or environment: a product is a
semantic model that reads tables and creates no schema, and the environment is the
workspace. Power BI row-level security does not protect the SQL endpoint, so per-schema
grants are how a domain's tables are kept from users who may only read the report.

## Review what the emit reported

The emit's last line names its run log, a JSON-lines file under the repository root's `.kairos/logs/` that holds
every diagnostic the run printed, attributed to its domain and gate, plus how long each step
took. Read it back instead of scrolling:

```bash
kairos-ontology logs show                    # the run as domains and gates, with durations
kairos-ontology logs show --group-by code    # every finding, grouped and counted
```

After a failed emit, the first view shows which domain and gate refused and why. The newest
20 logs are kept, and the directory ignores itself in git.

## Check what produced the output

`kairos-ontology package-dbt-release` builds the release archive `dbt-artifacts.zip`: the
emitted tree as it is on disk, plus `metadata/<domain>.provenance.json` for every emitted
domain (DD-218, DD-270). The document records toolkit version, adapter, the compile
provenance hash, and a sha256 for every authored input in the build. Compare the hash
against a previous release to see whether any input changed, then read the per-input
digests to see *which* input moved — usually faster than diffing generated SQL.

Without `--confirm-emit` the command writes nothing and prints the SHA-256 the archive
would have. The release workflow runs it with `--confirm-emit`. `compile --emit` does not
write this document.

## Verify

```bash
kairos-ontology validate
kairos-ontology compile --all --check
kairos-ontology validate-dbt
```

A successful compile means the inputs can produce a CompilePlan. It is **not** evidence
that dbt runs, that a release was published, or that anything was deployed. Those are
separate, and none of them is implied.

## Next

[Consume from a dataplatform](consume-from-a-dataplatform.md).
