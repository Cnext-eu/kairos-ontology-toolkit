# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""The Windows deferred toolkit install is checked and rolled back (#1180).

On Windows a running ``kairos-ontology.exe`` cannot be replaced, so ``update --test-ref``,
``--restore`` and ``--upgrade`` pin the new toolkit and leave ``uv sync`` to a detached
PowerShell script that runs after the command exits. That script used to ignore a failed
sync: ``pyproject.toml`` and ``uv.lock`` stayed rewritten, every ``uv run`` retried the
sync and failed, and ``update --restore`` (itself a ``uv run``) could not repair it.
"""

import json
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from kairos_ontology.cli import _verify_install
from kairos_ontology.cli import shared
from kairos_ontology.cli.main import cli
from kairos_ontology.cli.shared import (
    REFRESH_FAILED_MARKER,
    REFRESH_ROLLBACK_DIRNAME,
    _schedule_windows_refresh,
    _snapshot_dependency_files,
    prepare_windows_rollback,
    refuse_when_venv_is_held,
    report_failed_deferred_install,
    venv_lock_holders,
)

SHA = "0123456789abcdef0123456789abcdef01234567"
RELEASE_SOURCE = (
    "https://github.com/Cnext-eu/kairos-ontology-toolkit/releases/download/"
    "v3.8.0/kairos_ontology_toolkit-3.8.0-py3-none-any.whl"
)
PYPROJECT = (
    '[project]\nname = "hub"\ndependencies = [\n'
    f'  "kairos-ontology-toolkit @ {RELEASE_SOURCE}",\n'
    ']\n[tool.kairos]\nchannel = "preview"\n'
)
OK = MagicMock(returncode=0, stdout="", stderr="")


@pytest.fixture
def hub(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").write_bytes(PYPROJECT.encode("utf-8"))
    (tmp_path / "uv.lock").write_bytes(b"original lock")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _processes(scripts: Path, own_pid: int) -> str:
    """A ``Win32_Process`` listing: this process, its launcher and shell, and others."""
    rows = [
        {"ProcessId": 80, "ParentProcessId": 1, "ExecutablePath": r"C:\Windows\pwsh.exe"},
        {"ProcessId": 90, "ParentProcessId": 80, "ExecutablePath": str(scripts / "kairos.exe")},
        {
            "ProcessId": own_pid,
            "ParentProcessId": 90,
            "ExecutablePath": str(scripts / "python.exe"),
            "CommandLine": "python update",
        },
        {
            "ProcessId": 200,
            "ParentProcessId": 5,
            "ExecutablePath": str(scripts / "kairos-ontology.exe"),
            "CommandLine": "kairos-ontology mcp serve",
        },
        {
            "ProcessId": 201,
            "ParentProcessId": 5,
            "ExecutablePath": str(scripts / "PYTHON.EXE").upper().replace("\\", "/"),
            "CommandLine": None,
        },
        {"ProcessId": 300, "ParentProcessId": 5, "ExecutablePath": r"C:\other\python.exe"},
        {"ProcessId": 301, "ParentProcessId": 5, "ExecutablePath": None},
    ]
    return json.dumps(rows)


class TestLockHolders:
    def test_no_environment_means_no_query(self, hub):
        with patch("kairos_ontology.cli.shared.subprocess.run") as run:
            assert venv_lock_holders(hub) == []
        run.assert_not_called()

    def test_other_processes_from_the_environment_are_listed(self, hub):
        scripts = hub / ".venv" / "Scripts"
        scripts.mkdir(parents=True)
        listing = MagicMock(returncode=0, stdout=_processes(scripts, 100), stderr="")
        with (
            patch("kairos_ontology.cli.shared.os.getpid", return_value=100),
            patch("kairos_ontology.cli.shared.subprocess.run", return_value=listing),
        ):
            holders = venv_lock_holders(hub)

        assert [pid for pid, _ in holders] == [200, 201]
        assert holders[0][1] == "kairos-ontology mcp serve"
        assert holders[1][1].upper().endswith("PYTHON.EXE")

    @pytest.mark.parametrize(
        "outcome",
        [
            MagicMock(returncode=1, stdout="", stderr="denied"),
            MagicMock(returncode=0, stdout="not json", stderr=""),
            MagicMock(returncode=0, stdout='"a string"', stderr=""),
            OSError("no powershell"),
        ],
    )
    def test_a_failed_query_is_unknown_not_empty(self, hub, outcome):
        (hub / ".venv" / "Scripts").mkdir(parents=True)
        kwargs = (
            {"side_effect": outcome}
            if isinstance(outcome, Exception)
            else {"return_value": outcome}
        )
        with patch("kairos_ontology.cli.shared.subprocess.run", **kwargs):
            assert venv_lock_holders(hub) is None


class TestRefusal:
    def test_nothing_is_checked_off_windows(self, hub):
        with (
            patch("sys.platform", "linux"),
            patch("kairos_ontology.cli.shared.venv_lock_holders") as holders,
        ):
            refuse_when_venv_is_held(hub)
        holders.assert_not_called()

    def test_held_environment_refuses_with_the_processes(self, hub, capsys):
        with (
            patch("sys.platform", "win32"),
            patch(
                "kairos_ontology.cli.shared.venv_lock_holders",
                return_value=[(200, "kairos-ontology mcp serve")],
            ),
            pytest.raises(SystemExit) as exit_info,
        ):
            refuse_when_venv_is_held(hub)

        assert exit_info.value.code == 1
        out = capsys.readouterr().out
        assert "PID 200: kairos-ontology mcp serve" in out
        assert "Nothing was changed" in out

    def test_an_unknown_answer_only_warns(self, hub, capsys):
        with (
            patch("sys.platform", "win32"),
            patch("kairos_ontology.cli.shared.venv_lock_holders", return_value=None),
        ):
            refuse_when_venv_is_held(hub)

        assert "Could not list the processes" in capsys.readouterr().out

    @pytest.mark.parametrize(
        "arguments", [["update", "--test-ref", "main"], ["update", "--restore"]]
    )
    def test_test_ref_and_restore_refuse_before_changing_anything(self, hub, arguments):
        before = (hub / "pyproject.toml").read_bytes()
        with (
            patch("sys.platform", "win32"),
            patch(
                "kairos_ontology.cli.shared.venv_lock_holders",
                return_value=[(200, "kairos-ontology mcp serve")],
            ),
            patch("kairos_ontology.cli.operations._resolve_toolkit_ref_sha") as resolve,
            patch("kairos_ontology.cli.main.subprocess.run", return_value=OK) as run,
        ):
            result = CliRunner().invoke(cli, arguments)

        assert result.exit_code == 1
        assert "PID 200" in result.output
        assert (hub / "pyproject.toml").read_bytes() == before
        assert (hub / "uv.lock").read_bytes() == b"original lock"
        resolve.assert_not_called()
        run.assert_not_called()

    def test_upgrade_refuses_before_changing_anything(self, hub):
        before = (hub / "pyproject.toml").read_bytes()
        with (
            patch("sys.platform", "win32"),
            patch(
                "kairos_ontology.cli.shared.venv_lock_holders",
                return_value=[(200, "kairos-ontology mcp serve")],
            ),
            patch("kairos_ontology.cli.operations._resolve_channel") as resolve,
        ):
            result = CliRunner().invoke(cli, ["update", "--upgrade"])

        assert result.exit_code == 1
        assert (hub / "pyproject.toml").read_bytes() == before
        resolve.assert_not_called()


class TestRollbackFolder:
    def test_it_holds_the_prior_bytes_and_the_check(self, hub):
        stale = hub / ".kairos" / REFRESH_ROLLBACK_DIRNAME / "stale.txt"
        stale.parent.mkdir(parents=True)
        stale.write_text("left over", encoding="utf-8")

        folder = prepare_windows_rollback(_snapshot_dependency_files(hub))

        assert (folder / "pyproject.toml").read_bytes() == PYPROJECT.encode("utf-8")
        assert (folder / "uv.lock").read_bytes() == b"original lock"
        assert (folder / "verify.py").read_bytes() == Path(_verify_install.__file__).read_bytes()
        assert not stale.exists()

    def test_a_hub_without_a_lock_gets_no_lock_copy(self, hub):
        (hub / "uv.lock").unlink()

        folder = prepare_windows_rollback(_snapshot_dependency_files(hub))

        assert not (folder / "uv.lock").exists()


class TestDetachedScript:
    @patch("kairos_ontology.cli.shared.os.getppid", return_value=4241)
    @patch("kairos_ontology.cli.shared.os.getpid", return_value=4242)
    @patch("kairos_ontology.cli.shared.subprocess.Popen")
    def test_the_script_checks_and_rolls_back(self, popen, _pid, _ppid, hub):
        folder = prepare_windows_rollback(_snapshot_dependency_files(hub))

        assert _schedule_windows_refresh(False, folder, f"sha:{SHA}")

        script = popen.call_args.args[0][-1]
        env = popen.call_args.kwargs["env"]
        assert "Wait-Process -Id 4242 " in script
        assert "Wait-Process -Id 4241 -Timeout 15" in script
        assert "$kairosCode = $LASTEXITCODE" in script
        assert "if ($kairosCode -ne 0)" in script
        assert "uv run --no-sync python -I" in script and "verify.py" in script
        assert "Copy-Item" in script and "KAIROS_REFRESH_MARKER" in script
        assert str(hub) not in script
        assert env["KAIROS_ROLLBACK_DIR"] == str(folder)
        assert env["KAIROS_REFRESH_EXPECT"] == f"sha:{SHA}"
        assert env["KAIROS_REFRESH_MARKER"] == str(hub / ".kairos" / REFRESH_FAILED_MARKER)

    @patch("kairos_ontology.cli.shared.subprocess.Popen")
    def test_no_rollback_folder_means_no_check(self, popen, hub):
        assert _schedule_windows_refresh(False, None, f"sha:{SHA}")

        env = popen.call_args.kwargs["env"]
        assert env["KAIROS_ROLLBACK_DIR"] == ""
        assert env["KAIROS_REFRESH_EXPECT"] == ""


class TestUpdateOnWindows:
    @patch("kairos_ontology.cli.main.subprocess.Popen")
    @patch("kairos_ontology.cli.operations._resolve_toolkit_ref_sha", return_value=SHA)
    def test_test_ref_hands_the_rollback_to_the_script(self, _resolve, popen, hub):
        with (
            patch("kairos_ontology.cli.main.subprocess.run", return_value=OK),
            patch("sys.platform", "win32"),
        ):
            result = CliRunner().invoke(cli, ["update", "--test-ref", "main"])

        assert result.exit_code == 0, result.output
        env = popen.call_args.kwargs["env"]
        folder = Path(env["KAIROS_ROLLBACK_DIR"])
        assert (folder / "pyproject.toml").read_bytes() == PYPROJECT.encode("utf-8")
        assert env["KAIROS_REFRESH_EXPECT"] == f"sha:{SHA}"
        assert "installs once this process exits" in result.output
        assert "✓ Toolkit test ref" not in result.output
        assert f"@{SHA}" in (hub / "pyproject.toml").read_text(encoding="utf-8")

    @patch("kairos_ontology.cli.main.subprocess.Popen")
    @patch("kairos_ontology.cli.operations._managed_scaffold_map", return_value={})
    @patch("kairos_ontology.cli.operations._read_hub_channel", return_value="preview")
    @patch("kairos_ontology.cli.operations._resolve_channel", return_value="v3.9.0-rc.2")
    def test_upgrade_expects_the_version_it_pinned(self, _resolve, _channel, _map, popen, hub):
        with (
            patch("subprocess.run", return_value=OK),
            patch("sys.platform", "win32"),
        ):
            result = CliRunner().invoke(cli, ["update", "--upgrade"])

        assert result.exit_code == 0, result.output
        env = popen.call_args.kwargs["env"]
        assert env["KAIROS_REFRESH_EXPECT"] == "version:3.9.0rc2"
        rolled = Path(env["KAIROS_ROLLBACK_DIR"]) / "pyproject.toml"
        assert rolled.read_bytes() == PYPROJECT.encode("utf-8")
        assert "Pinned v3.9.0-rc.2 in pyproject.toml" in result.output
        assert "✓ Upgraded to" not in result.output


class TestFailureMarker:
    def test_the_marker_is_reported_once(self, hub, capsys):
        marker = hub / ".kairos" / REFRESH_FAILED_MARKER
        marker.parent.mkdir()
        marker.write_bytes("﻿The deferred toolkit install failed: uv sync failed.\n".encode())

        report_failed_deferred_install(hub)

        assert "The deferred toolkit install failed: uv sync failed." in capsys.readouterr().out
        assert not marker.exists()
        report_failed_deferred_install(hub)
        assert capsys.readouterr().out == ""

    def test_update_reports_it(self, hub):
        (hub / ".github").mkdir()
        marker = hub / ".kairos" / REFRESH_FAILED_MARKER
        marker.parent.mkdir()
        marker.write_text("uv sync failed (exit 2)", encoding="utf-8")

        with patch("kairos_ontology.cli.main.subprocess.run", return_value=OK):
            result = CliRunner().invoke(cli, ["update", "--check"])

        assert "The last deferred toolkit install did not complete" in result.output
        assert "uv sync failed (exit 2)" in result.output
        assert not marker.exists()


class _Dist:
    """The part of ``importlib.metadata.Distribution`` the check reads."""

    def __init__(self, version: str, direct_url: dict | None):
        self.version = version
        self._direct_url = direct_url

    def read_text(self, name):
        assert name == "direct_url.json"
        return json.dumps(self._direct_url) if self._direct_url is not None else None


class TestVerifyInstall:
    @pytest.mark.parametrize(
        ("expect", "dist", "code"),
        [
            ("version:3.9.0rc2", _Dist("3.9.0rc2", None), 0),
            ("version:3.9.0rc2", _Dist("3.8.0", None), 1),
            (f"sha:{SHA}", _Dist("3.9.0", {"vcs_info": {"commit_id": SHA}}), 0),
            (f"sha:{SHA}", _Dist("3.9.0", {"vcs_info": {"commit_id": "f" * 40}}), 1),
            (f"sha:{SHA}", _Dist("3.9.0", {"url": "https://example/x.whl"}), 1),
            (f"sha:{SHA}", _Dist("3.9.0", None), 1),
            ("tag:v1", _Dist("3.9.0", None), 2),
        ],
    )
    def test_check(self, expect, dist, code):
        assert _verify_install.check(expect, dist)[0] == code

    def test_a_missing_distribution_fails(self):
        with patch.object(
            _verify_install.metadata,
            "distribution",
            side_effect=_verify_install.metadata.PackageNotFoundError,
        ):
            assert _verify_install.check("version:1.0")[0] == 1

    def test_main_needs_one_argument(self, capsys):
        assert _verify_install.main([]) == 2
        assert "usage" in capsys.readouterr().out

    def test_it_runs_standalone_in_an_isolated_interpreter(self, tmp_path):
        """The script runs from .kairos/ with `python -I`: stdlib only, no toolkit import."""
        import subprocess
        import sys

        copy = tmp_path / "verify.py"
        copy.write_bytes(Path(_verify_install.__file__).read_bytes())
        env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}

        result = subprocess.run(
            [sys.executable, "-I", str(copy), "tag:v1"], capture_output=True, text=True, env=env
        )

        assert result.returncode == 2
        assert "unknown expectation" in result.stdout


def test_shared_exports_the_constants_the_script_uses():
    assert shared.REFRESH_FAILED_MARKER == "upgrade-refresh.failed"
    assert shared.REFRESH_ROLLBACK_DIRNAME == "refresh-rollback"
