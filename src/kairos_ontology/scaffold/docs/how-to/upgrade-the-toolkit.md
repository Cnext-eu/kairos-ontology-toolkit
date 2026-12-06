# Upgrade the toolkit

**Skill:** `kairos-toolkit-ops`

A toolkit release pushes nothing. The hub pulls, and only for files the toolkit owns.

## Refresh managed files at the current pin

```bash
kairos-ontology update
```

## Preview without writing

```bash
kairos-ontology update --check
```

This is what `managed-check.yml` runs on every pull request, so it should exit 0 on a
healthy repository.

## Move to a newer release

```bash
kairos-ontology update --upgrade
kairos-ontology update --check
```

Do it in an isolated PR. On Windows a version-changing `--upgrade` finishes in a detached
process, because the running executable holds a lock on itself — wait for it, then check
`.kairos/upgrade-refresh.log` at the repository root. The same holds for `--test-ref` and
`--restore`.

On Windows, close the IDE sessions and terminals that run from the hub's environment first.
`update` lists any process still running from `.venv` (typically `kairos-ontology mcp
serve`, if you opted in to the MCP server) and stops before changing anything. If the
detached install fails anyway, it puts `pyproject.toml` and `uv.lock` back as they were, and
the next `kairos-ontology update` prints why (#1180).

Hubs scaffolded by earlier toolkits registered the MCP server by default. The first `update` removes
those registrations when nobody changed them; run `kairos-ontology mcp install` to keep the
server (DD-264).

## Workflows

Workflows are not managed files: they carry local edits, and the managed marker is an HTML
comment that would be invalid YAML. `update` reports drift; only

```bash
kairos-ontology update --refresh-workflows
```

writes. A workflow reported as `customized` was edited locally: declare it under
`[tool.kairos] customized-workflows` in `pyproject.toml` to keep it (see `CICD.md`), or it
fails `update --check` until it is refreshed or declared.

## Adopting a new optional feature

`update --upgrade` refreshes what the toolkit owns; it never creates an authored input for a
feature you have not used yet. A new optional feature names, in its how-to, the file it reads
and where it goes, and `kairos-ontology next` starts observing it once the file exists. For
example, row-level security (DD-263) reads `model/security/<product>.ttl`; see
[Secure a Gold product](secure-a-gold-product.md#where-it-lives-in-a-hub-after-kairos-ontology-update---upgrade).

## What the toolkit owns, and what stays yours

Owned and replaced on update: `CICD.md`, `CONTRIBUTING.md`,
`.github/copilot-instructions.md` (a short pointer to `AGENTS.md`),
every file under a shipped skill's `.claude/skills/<skill>/`, and the per-directory `README.md` guides. Edits to these are
lost.

Shared: `AGENTS.md` carries the agent instructions. The toolkit owns only the block between
its `managed-begin` and `managed-end` markers; text outside it is yours and is kept. An
`AGENTS.md` you already had gets the block prepended. If you keep a `CLAUDE.md`, add the line
`@AGENTS.md` to it: Claude Code reads `AGENTS.md` only when no `CLAUDE.md` exists, and `update`
reminds you until you do.

Yours, never overwritten: `.gitignore` and `.gitattributes` (missing template rules are
*reported*, not merged), `.claude/settings.json` (replaced only when it matches a
generation the toolkit knows it shipped), and the `decisions/` and feedback `index.md`
files, which are regenerated from your own records.

## Testing an unreleased build

```bash
kairos-ontology update --test-ref <commit>
kairos-ontology update --restore
```

Reversible by design: `--restore` puts the previous pin and managed files back.
