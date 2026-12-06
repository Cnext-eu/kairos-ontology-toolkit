# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Check that the installed toolkit is the one an update asked for (#1180).

Copied into ``.kairos/refresh-rollback/`` and run by the Windows deferred install with the
hub environment's interpreter (``uv run --no-sync python -I verify.py <expect>``), after its
``uv sync`` and before the managed-file refresh. The toolkit that wrote it may be older or
newer than the one being installed, so this file imports nothing but the standard library.

``<expect>`` is ``sha:<40 hex>`` for ``update --test-ref`` (read from the distribution's
``direct_url.json``) or ``version:<X.Y.Z>`` for ``update --upgrade``. Exit 0 when the
installed toolkit matches, 1 when it does not (with the reason on stdout), 2 on a bad
argument.
"""

from __future__ import annotations

import json
import sys
from importlib import metadata

DISTRIBUTION = "kairos-ontology-toolkit"


def installed_commit(dist: metadata.Distribution) -> str | None:
    """The commit a VCS install recorded in ``direct_url.json`` (PEP 610), if any."""
    raw = dist.read_text("direct_url.json")
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    vcs = data.get("vcs_info") if isinstance(data, dict) else None
    commit = vcs.get("commit_id") if isinstance(vcs, dict) else None
    return commit if isinstance(commit, str) else None


def check(expect: str, dist: metadata.Distribution | None = None) -> tuple[int, str]:
    """``(exit code, reason)`` for one expectation against the installed distribution."""
    kind, _, value = expect.partition(":")
    if kind not in {"sha", "version"} or not value:
        return 2, f"unknown expectation {expect!r}; use sha:<commit> or version:<X.Y.Z>"
    if dist is None:
        try:
            dist = metadata.distribution(DISTRIBUTION)
        except metadata.PackageNotFoundError:
            return 1, f"{DISTRIBUTION} is not installed in this environment"
    if kind == "version":
        if dist.version != value:
            return 1, f"{DISTRIBUTION} {dist.version} is installed, not {value}"
        return 0, f"{DISTRIBUTION} {value} is installed"
    commit = installed_commit(dist)
    if commit != value:
        found = commit or "no recorded commit"
        return 1, f"{DISTRIBUTION} is installed from {found}, not {value}"
    return 0, f"{DISTRIBUTION} is installed from {value}"


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: verify.py sha:<commit> | version:<X.Y.Z>")
        return 2
    code, reason = check(argv[0])
    print(reason)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
