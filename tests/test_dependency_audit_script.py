# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""``scripts/dependency_audit.py`` and the workflows that call it.

The audit on main failed for seven weeks (2026-10-26 to 2026-12-12) unnoticed: pull
requests showed it green (``continue-on-error``), a red scheduled run notifies nobody, and
the release workflow never consulted it. These tests pin the pieces that close those gaps:
the report, the tracking-issue decisions, and the workflow wiring. CI runs no workflow
code, so the YAML is checked statically.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

_REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_REPO_ROOT / "scripts"))

dependency_audit = pytest.importorskip("dependency_audit")

_WORKFLOWS = _REPO_ROOT / ".github" / "workflows"

_REPORT = {
    "dependencies": [
        {"name": "requests", "version": "2.34.2", "vulns": []},
        {
            "name": "pypdf",
            "version": "6.19.0",
            "vulns": [{"id": f"CVE-2026-{n}", "fix_versions": ["6.21.4"]} for n in range(1, 8)],
        },
        {
            "name": "certifi",
            "version": "2026.5.20",
            "vulns": [{"id": "PYSEC-2026-4320", "fix_versions": ["2026.10.18"]}],
        },
        {
            "name": "nofix",
            "version": "1.0",
            "vulns": [{"id": "GHSA-xxxx", "fix_versions": []}],
        },
    ]
}


def _workflow(name: str) -> dict:
    return yaml.safe_load((_WORKFLOWS / name).read_text(encoding="utf-8"))


class TestReport:
    def test_findings_are_unique_and_sorted(self):
        doubled = {"dependencies": _REPORT["dependencies"] + _REPORT["dependencies"][2:3]}
        findings = dependency_audit.findings_from_report(doubled)
        assert len(findings) == 9
        assert [f.package for f in findings][:2] == ["certifi", "nofix"]

    def test_a_clean_report_says_so(self):
        text = dependency_audit.render_report([])
        assert "No known vulnerabilities" in text

    def test_a_vulnerable_report_lists_packages_and_fixes(self):
        findings = dependency_audit.findings_from_report(_REPORT)
        text = dependency_audit.render_report(findings, run_url="https://example.invalid/1")
        assert "9 known vulnerabilities in 3 locked packages." in text
        assert "| pypdf | 6.19.0 |" in text
        assert "and 2 more | 6.21.4 |" in text  # 7 advisories, 5 shown
        assert "| nofix | 1.0 | GHSA-xxxx | no fix yet |" in text
        assert "pyproject.toml" in text
        assert text.rstrip().endswith("Run: https://example.invalid/1")

    def test_an_audit_that_could_not_run_is_not_reported_clean(self):
        text = dependency_audit.render_report(None)
        assert "could not run" in text
        assert "No known vulnerabilities" not in text

    def test_nothing_is_ignored_without_a_reason(self):
        assert all(reason.strip() for reason in dependency_audit.IGNORED.values())

    def test_pip_audit_is_pinned(self):
        assert dependency_audit.PIP_AUDIT.startswith("pip-audit@")


class TestTrackingIssue:
    def test_first_failure_opens_an_issue(self):
        assert dependency_audit.plan_issue_actions("failure", []) == [("create", None)]

    def test_later_failures_update_the_open_issue_quietly(self):
        assert dependency_audit.plan_issue_actions("failure", [12, 7]) == [("update", 7)]

    def test_a_passing_run_closes_every_open_issue(self):
        assert dependency_audit.plan_issue_actions("success", [12, 7]) == [
            ("close", 7),
            ("close", 12),
        ]

    def test_a_passing_run_with_no_issue_does_nothing(self):
        assert dependency_audit.plan_issue_actions("success", []) == []

    @pytest.mark.parametrize("outcome", ["cancelled", "skipped", ""])
    def test_an_inconclusive_run_leaves_the_issue_alone(self, outcome):
        assert dependency_audit.plan_issue_actions(outcome, [3]) == []

    def test_dry_run_prints_the_commands(self, tmp_path, monkeypatch, capsys):
        report = tmp_path / "report.md"
        report.write_text("## Dependency audit\n", encoding="utf-8")

        class _Listed:
            stdout = ""

        monkeypatch.setattr(dependency_audit.subprocess, "run", lambda *a, **k: _Listed())
        dependency_audit.sync_issue("failure", report, run_url="", dry_run=True)
        out = capsys.readouterr().out
        assert "gh label create dependency-audit" in out
        assert "gh issue create" in out


class TestWorkflowWiring:
    def test_audit_blocks_pull_requests_that_change_dependencies(self):
        steps = _workflow("dependency-audit.yml")["jobs"]["pip-audit"]["steps"]
        changes = next(step for step in steps if step.get("id") == "changes")
        assert "uv.lock" in changes["run"] and "pyproject.toml" in changes["run"]
        audit = next(step for step in steps if step.get("id") == "audit")
        assert "steps.changes.outputs.dependencies != 'true'" in audit["continue-on-error"]
        assert "scripts/dependency_audit.py audit" in audit["run"]

    def test_failures_on_main_reach_a_tracking_issue(self):
        job = _workflow("dependency-audit.yml")["jobs"]["tracking-issue"]
        assert job["permissions"]["issues"] == "write"
        assert "github.event_name != 'pull_request'" in job["if"]
        assert job["if"].startswith("always()")
        assert any("dependency_audit.py issue" in step.get("run", "") for step in job["steps"])

    def test_the_audit_job_grants_no_write_access(self):
        workflow = _workflow("dependency-audit.yml")
        assert workflow["permissions"] == {"contents": "read"}
        assert "permissions" not in workflow["jobs"]["pip-audit"]

    def test_a_stable_release_is_gated_on_the_audit(self):
        steps = _workflow("release.yml")["jobs"]["build"]["steps"]
        names = [step.get("name") for step in steps]
        assert names.index("Dependency audit") < names.index("Build package")
        gate = steps[names.index("Dependency audit")]
        assert "scripts/dependency_audit.py audit" in gate["run"]
        # Only pre-releases may continue past a failing audit.
        for marker in ("'rc'", "'beta'", "'alpha'"):
            assert marker in gate["continue-on-error"]
        # bash -e would stop before the report is written to the summary.
        assert "|| status=$?" in gate["run"]
