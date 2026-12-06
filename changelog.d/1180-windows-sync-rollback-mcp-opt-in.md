### Fixed
- **A failed Windows install no longer leaves the hub pinned and broken.** On Windows,
  `update --test-ref`, `--restore` and `--upgrade` pin the new toolkit and install it in a
  detached window after the command exits, because the running executable cannot replace
  itself. That window ignored a failed `uv sync`: `pyproject.toml` and `uv.lock` stayed
  rewritten, every `uv run` (the agent read hook included) retried the sync and failed, and
  `update --restore` could not repair it. Now:
  - `update` stops before changing anything when another process runs from the hub's
    `.venv`, and lists the processes, typically `kairos-ontology mcp serve` started by each IDE
    session;
  - the detached window checks the sync and that the installed toolkit is the one requested
    (the commit for `--test-ref`, the version for `--upgrade`). On a failure it puts
    `pyproject.toml` and `uv.lock` back and skips the managed-file refresh;
  - the next `update` prints why the install failed;
  - on Windows the command says the toolkit installs once it exits, instead of a success tick
    for an install that has not run yet (#1180).

### Changed
- **The hub MCP server is opt-in (DD-264).** `init` and `new-repo` no longer write
  `.mcp.json` and `.vscode/mcp.json`. `kairos-ontology mcp install` writes them and records
  `[tool.kairos] mcp = true`; the hub `pyproject.toml` template declares the `mcp` extra.
  Without the flag, `update` removes a registration nobody changed, so IDE sessions stop
  starting a server that held the environment on Windows and, without the `[mcp]` extra, failed
  at every start. A registration with other edits is kept, with an advisory. To keep the
  server in an existing hub, run `kairos-ontology mcp install` once.
