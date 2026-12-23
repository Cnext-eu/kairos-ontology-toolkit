#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Audit the locked dependencies, and keep one GitHub issue in step with the result.

Used by ``.github/workflows/dependency-audit.yml`` and ``release.yml``, so the audit
command lives in one place.

``audit``
    Export ``uv.lock`` (all groups and extras) and run a pinned ``pip-audit`` over it.
    Writes a Markdown report and exits 1 when a vulnerability is found, 2 when the audit
    could not run at all.

``issue``
    After a run on ``main`` or the weekly schedule, open, update or close the single
    ``dependency-audit`` issue. The audit failed on main for seven weeks (2026-10-26 to
    2026-12-12) without anyone noticing, because a red scheduled run notifies nobody; an
    issue does. A failure opens the issue once (one notification) and later failures only
    refresh its body; the first passing run closes it with a comment.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

#: pip-audit is pinned so the audit result changes only when the advisories do.
PIP_AUDIT = "pip-audit@2.10.1"
#: Advisories deliberately accepted, each with the reason. Empty: keep it that way unless a
#: fix is genuinely unavailable, and say why next to the id.
IGNORED: dict[str, str] = {
    "CVE-2026-137940": (
        "pillow (GHSA-rr9w-vmjp-9cg9): ImageMath integer divide/modulo of INT32_MIN by -1 "
        "crashes. No fixed release yet. pillow reaches us only through python-pptx in the "
        "optional documents extra, and neither it nor the toolkit calls ImageMath. Remove "
        "this entry when pillow publishes a fix (#1280)."
    ),
}
#: Not on PyPI (a GitHub-Release wheel), so pip-audit cannot look it up.
UNAUDITABLE = ("kairos-ontology-referencemodels",)

LABEL = "dependency-audit"
LABEL_COLOR = "b60205"
LABEL_DESCRIPTION = "Locked dependencies have published vulnerabilities"
ISSUE_TITLE = "Dependency audit: locked dependencies have known vulnerabilities"

#: Advisory ids listed per package row; the rest are counted.
_SHOWN_ADVISORIES = 5

EXIT_VULNERABLE = 1
EXIT_AUDIT_ERROR = 2


@dataclass(frozen=True)
class Finding:
    package: str
    version: str
    advisory: str
    fixed_in: tuple[str, ...]


def findings_from_report(report: dict) -> list[Finding]:
    """The vulnerabilities in a ``pip-audit --format json`` report, sorted and unique."""
    found = {
        Finding(
            package=dep["name"],
            version=dep.get("version", ""),
            advisory=vuln["id"],
            fixed_in=tuple(vuln.get("fix_versions") or ()),
        )
        for dep in report.get("dependencies", [])
        for vuln in dep.get("vulns") or []
    }
    return sorted(found, key=lambda f: (f.package.lower(), f.advisory))


def render_report(findings: list[Finding] | None, *, run_url: str = "") -> str:
    """Markdown for the job summary and the issue body. ``None`` means the audit failed."""
    lines = ["## Dependency audit", ""]
    if findings is None:
        lines.append("The audit could not run: `uv export` or `pip-audit` failed. See the run log.")
    elif not findings:
        lines.append("No known vulnerabilities in the locked dependencies.")
    else:
        packages: dict[tuple[str, str], list[Finding]] = {}
        for finding in findings:
            packages.setdefault((finding.package, finding.version), []).append(finding)
        lines += [
            f"{len(findings)} known vulnerabilities in {len(packages)} locked packages.",
            "",
            "| Package | Locked | Advisories | Fixed in |",
            "|---|---|---|---|",
        ]
        for (package, version), items in packages.items():
            fixes = sorted({fix for item in items for fix in item.fixed_in})
            ids = [item.advisory for item in items]
            advisories = ", ".join(ids[:_SHOWN_ADVISORIES])
            if len(ids) > _SHOWN_ADVISORIES:
                advisories += f" and {len(ids) - _SHOWN_ADVISORIES} more"
            lines.append(
                f"| {package} | {version} | {advisories} | {', '.join(fixes) or 'no fix yet'} |"
            )
        lines += [
            "",
            "Raise the minimum in `pyproject.toml` where hubs install the package, not only in "
            "the lock, then `uv lock --upgrade-package <name>`.",
        ]
    if IGNORED:
        lines += ["", "Deliberately ignored:"]
        lines += [f"- `{advisory}`: {reason}" for advisory, reason in sorted(IGNORED.items())]
    if run_url:
        lines += ["", f"Run: {run_url}"]
    return "\n".join(lines) + "\n"


def run_audit(workdir: Path, report_path: Path, *, run_url: str = "") -> int:
    """Export the lock, audit it, write *report_path*; return the process exit code."""
    requirements = workdir / "requirements-audit.txt"
    raw = workdir / "pip-audit.json"
    export = subprocess.run(
        [
            "uv", "export", "--no-emit-project", "--all-groups", "--all-extras",
            "--format", "requirements-txt", "--quiet",
        ],
        capture_output=True,
        text=True,
    )  # fmt: skip
    if export.returncode != 0:
        sys.stderr.write(export.stderr)
        report_path.write_text(render_report(None, run_url=run_url), encoding="utf-8")
        return EXIT_AUDIT_ERROR
    kept = [
        line for line in export.stdout.splitlines() if not any(name in line for name in UNAUDITABLE)
    ]
    requirements.write_text("\n".join(kept) + "\n", encoding="utf-8")
    command = [
        "uvx", PIP_AUDIT, "--requirement", str(requirements), "--strict",
        "--format", "json", "--output", str(raw),
    ]  # fmt: skip
    for advisory in sorted(IGNORED):
        command += ["--ignore-vuln", advisory]
    audit = subprocess.run(command)
    try:
        findings = findings_from_report(json.loads(raw.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        findings = None
    if findings is None or (audit.returncode != 0 and not findings):
        report_path.write_text(render_report(None, run_url=run_url), encoding="utf-8")
        return EXIT_AUDIT_ERROR
    report_path.write_text(render_report(findings, run_url=run_url), encoding="utf-8")
    return EXIT_VULNERABLE if findings else 0


def plan_issue_actions(outcome: str, open_issues: list[int]) -> list[tuple[str, int | None]]:
    """What to do with the tracking issue: a list of ``(action, issue_number)``.

    ``outcome`` is the audit job's result: ``success`` closes every open tracking issue;
    anything else (``failure``, ``cancelled``) opens one or refreshes the oldest open one.
    """
    if outcome == "success":
        return [("close", number) for number in sorted(open_issues)]
    if outcome != "failure":
        return []  # cancelled or skipped: says nothing about the dependencies
    if open_issues:
        return [("update", min(open_issues))]
    return [("create", None)]


def _gh(*args: str, dry_run: bool) -> str:
    if dry_run:
        print("gh " + " ".join(args))
        return ""
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True).stdout


def sync_issue(outcome: str, report_path: Path, *, run_url: str, dry_run: bool) -> None:
    listed = subprocess.run(
        [
            "gh", "issue", "list", "--label", LABEL, "--state", "open",
            "--json", "number", "--jq", ".[].number",
        ],
        capture_output=True,
        text=True,
    )  # fmt: skip
    # A missing label lists nothing, which is right: no tracking issue exists yet.
    open_issues = [int(line) for line in listed.stdout.split() if line.strip().isdigit()]
    body = report_path.read_text(encoding="utf-8") if report_path.is_file() else ""
    for action, number in plan_issue_actions(outcome, open_issues):
        if action == "create":
            _gh(
                "label", "create", LABEL, "--color", LABEL_COLOR,
                "--description", LABEL_DESCRIPTION, "--force", dry_run=dry_run,
            )  # fmt: skip
            _gh(
                "issue", "create", "--title", ISSUE_TITLE, "--label", LABEL,
                "--body", body, dry_run=dry_run,
            )  # fmt: skip
        elif action == "update":
            _gh("issue", "edit", str(number), "--body", body, dry_run=dry_run)
        elif action == "close":
            _gh(
                "issue", "close", str(number), "--comment",
                f"The dependency audit passes again. {run_url}".strip(), dry_run=dry_run,
            )  # fmt: skip


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    audit = sub.add_parser("audit", help="audit uv.lock and write a Markdown report")
    audit.add_argument("--report", type=Path, required=True)
    audit.add_argument("--workdir", type=Path, default=Path("."))
    audit.add_argument("--run-url", default="")
    issue = sub.add_parser("issue", help="open, update or close the tracking issue")
    issue.add_argument("--outcome", required=True)
    issue.add_argument("--report", type=Path, required=True)
    issue.add_argument("--run-url", default="")
    issue.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "audit":
        code = run_audit(args.workdir, args.report, run_url=args.run_url)
        print(args.report.read_text(encoding="utf-8"))
        return code
    sync_issue(args.outcome, args.report, run_url=args.run_url, dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
