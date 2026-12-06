# DD-264: The hub MCP server is opt-in

**Status:** Accepted
**Date:** 2026-12-06
**Affects:** the hub scaffold (`.mcp.json`, `.vscode/mcp.json`, `pyproject.toml.template`),
`kairos-ontology mcp install` (new), `init`, `new-repo`, `update`. Amends
[DD-245](dd-245-ontology-semantics-are-served-through-one-interface-and-a-raw-read-corrects-itself.md) §2.
**Issue:** #1180
**Implementation:** `cli/mcp_server.py`, `cli/setup.py`, `cli/operations.py`, `cli/shared.py`
(`mcp_opted_in`, `with_mcp_opt_in`, `registration_is_untouched`)

### Context

DD-245 §2 had every hub register its MCP server for both IDE agents: `init`, `new-repo` and
`update` wrote `.mcp.json` and `.vscode/mcp.json`, and `update` wrote them again whenever they
were missing. Each IDE session on the hub therefore started `uv run kairos-ontology mcp serve`
and kept it running for the life of the session.

That cost more than it gave. On Windows a running program holds its executable, so each of
those servers held the hub environment's `kairos-ontology.exe`, and the `uv sync` behind
`update --test-ref` and `--upgrade` failed with os error 32 half-way through (#1180). In a hub
without the `[mcp]` extra the server did not even start: it exited with an install hint at
every session. And no hub relied on the tools. They repeat the CLI inspection commands, which
the skills and `AGENTS.md` already name, and the read hook (DD-245 §3), not MCP, is what
corrects a raw `.ttl` read on Claude Code.

### Decision

1. **The scaffold no longer registers the server.** `init` and `new-repo` write neither file.
   The hub `pyproject.toml` template declares the `mcp` extra, so opting in needs no edit
   there.
2. **`kairos-ontology mcp install` opts in.** It writes both registrations (never overwriting
   without `--force`) and records the choice as `[tool.kairos] mcp = true` in the hub's
   `pyproject.toml`, changing no other line. It then names the next step: `uv sync --extra
   mcp`, or the extra to declare first. It refuses in a dataplatform (#1033).
3. **`update` follows the flag.** Opted in: as before, a missing registration is created and an
   existing one is never overwritten. Not opted in: a registration still exactly as the scaffold
   shipped it (compared as JSON, so a CRLF checkout matches) is removed, with a line saying how
   to add it back; a file with other edits stays, with an advisory when it still declares the
   `kairos` server. Neither case fails `--check`.
4. **Nothing else changes.** `mcp serve`, its tools and the `[mcp]` extra are as DD-245 §1
   describes them. The read hook (§3) and the skills' "prefer the tool where the server is
   registered" (§4) stay; without the registration the skills name the CLI command.

### Consequences

- Existing hubs lose the untouched registration on their next `update`, so their IDE sessions
  stop starting a server. A hub that wants the tools runs `mcp install` once.
- On Windows the usual holder of the environment is gone. `update` still refuses to start when
  another process runs from `.venv`, and the deferred install rolls back when it fails anyway
  (#1180); those protect against a second terminal as much as against an opted-in server.
- The opt-in is one key in a file the hub already commits, so it is reviewed like any other
  configuration change.
- Rejected: keeping the registration and only fixing the Windows install. It leaves every hub
  paying for a server nobody uses, and a failing server at every session in hubs without the
  extra. Rejected: removing the MCP server. It costs nothing when unregistered, and DD-245 §5's
  hosted-service path still starts from its tool signatures.
