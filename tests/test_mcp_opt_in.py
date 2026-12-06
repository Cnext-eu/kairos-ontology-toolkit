# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""The hub's MCP server registration is opt-in (DD-264, #1180).

Every IDE session on a hub that registered the server started `kairos-ontology mcp serve`
from the hub's environment and kept it running. On Windows that held the environment's
executable, so `update --test-ref` and `--upgrade` failed half-way. Nobody relied on the
tools, which repeat the CLI commands, so the scaffold stops registering the server and
`update` removes a registration nobody changed, unless the hub opted in.
"""

import tomllib
from pathlib import Path
from unittest import mock

import pytest
from click.testing import CliRunner

from kairos_ontology.cli.main import cli
from kairos_ontology.cli.shared import (
    _SCAFFOLD_DIR,
    mcp_opted_in,
    registers_kairos_server,
    registration_is_untouched,
    with_mcp_opt_in,
)

REGISTRATIONS = {"mcp.json": ".mcp.json", "vscode-mcp.json": ".vscode/mcp.json"}
MCP_EXTRA = 'mcp = [\n    "kairos-ontology-toolkit[mcp]",\n]\n'


def _invoke(*args):
    with mock.patch("kairos_ontology.cli.main.subprocess.run") as run:
        run.return_value = mock.MagicMock(returncode=0, stdout="", stderr="")
        return CliRunner().invoke(cli, list(args))


@pytest.fixture
def hub(tmp_path, monkeypatch):
    """A hub as `init` scaffolds it."""
    monkeypatch.chdir(tmp_path)
    result = _invoke("init", "--company-domain", "test.com")
    assert result.exit_code == 0, result.output
    return tmp_path


def _registered_by_an_older_toolkit(root: Path, newline: str = "\n") -> None:
    for source, destination in REGISTRATIONS.items():
        target = root / destination
        target.parent.mkdir(parents=True, exist_ok=True)
        text = (_SCAFFOLD_DIR / source).read_text(encoding="utf-8")
        target.write_bytes(text.replace("\n", newline).encode("utf-8"))


class TestScaffold:
    def test_init_registers_no_mcp_server(self, hub):
        assert not any((hub / destination).exists() for destination in REGISTRATIONS.values())
        assert not mcp_opted_in(hub)

    def test_the_scaffolded_pyproject_declares_the_mcp_extra(self, hub):
        data = tomllib.loads((hub / "pyproject.toml").read_text(encoding="utf-8"))
        assert data["project"]["optional-dependencies"]["mcp"] == ["kairos-ontology-toolkit[mcp]"]

    def test_new_repo_registers_no_mcp_server(self, tmp_path):
        result = _invoke("new-repo", "contoso", "--path", str(tmp_path))

        assert result.exit_code == 0, result.output
        repo = tmp_path / "contoso-ontology-hub"
        assert not any((repo / destination).exists() for destination in REGISTRATIONS.values())


class TestUpdateWithoutOptIn:
    @pytest.mark.parametrize("newline", ["\n", "\r\n"])
    def test_an_untouched_registration_is_removed(self, hub, newline):
        _registered_by_an_older_toolkit(hub, newline)

        result = _invoke("update")

        assert result.exit_code == 0, result.output
        assert not (hub / ".mcp.json").exists()
        assert not (hub / ".vscode" / "mcp.json").exists()
        assert "Removed .mcp.json: the MCP server is opt-in (DD-264)" in result.output

    def test_check_removes_nothing(self, hub):
        _registered_by_an_older_toolkit(hub)

        result = _invoke("update", "--check")

        assert (hub / ".mcp.json").is_file()
        assert ".mcp.json would be removed" in result.output

    def test_an_edited_registration_is_kept_with_an_advisory(self, hub):
        target = hub / ".mcp.json"
        target.write_text(
            '{"mcpServers": {"kairos": {"command": "uv"}, "other": {"command": "x"}}}\n',
            encoding="utf-8",
        )

        result = _invoke("update")

        assert target.is_file()
        assert ".mcp.json registers the Kairos MCP server and has other edits" in result.output

    def test_a_file_without_the_kairos_server_is_left_alone_silently(self, hub):
        target = hub / ".mcp.json"
        target.write_text('{"mcpServers": {"other": {"command": "x"}}}\n', encoding="utf-8")

        result = _invoke("update")

        assert target.is_file()
        assert ".mcp.json" not in result.output


class TestMcpInstall:
    def test_install_registers_and_opts_in(self, hub):
        result = _invoke("mcp", "install")

        assert result.exit_code == 0, result.output
        for source, destination in REGISTRATIONS.items():
            assert registration_is_untouched(hub / destination, _SCAFFOLD_DIR / source)
        assert mcp_opted_in(hub)
        assert "uv sync --extra mcp" in result.output

    def test_an_opted_in_hub_keeps_and_recreates_its_registration(self, hub):
        _invoke("mcp", "install")
        (hub / ".vscode" / "mcp.json").unlink()

        result = _invoke("update")

        assert result.exit_code == 0, result.output
        assert (hub / ".mcp.json").is_file()
        assert (hub / ".vscode" / "mcp.json").is_file()

    def test_install_twice_changes_nothing(self, hub):
        _invoke("mcp", "install")
        before = (hub / "pyproject.toml").read_bytes()

        result = _invoke("mcp", "install")

        assert result.exit_code == 0, result.output
        assert (hub / "pyproject.toml").read_bytes() == before
        assert "already exists" in result.output

    def test_install_says_how_to_add_a_missing_extra(self, hub):
        pyproject = hub / "pyproject.toml"
        text = pyproject.read_text(encoding="utf-8")
        assert MCP_EXTRA in text
        pyproject.write_text(text.replace(MCP_EXTRA, ""), encoding="utf-8")

        result = _invoke("mcp", "install")

        assert result.exit_code == 0, result.output
        assert 'mcp = ["kairos-ontology-toolkit[mcp]"]' in result.output
        assert "[project.optional-dependencies]" in result.output

    def test_install_refuses_in_a_dataplatform(self, tmp_path, monkeypatch):
        (tmp_path / "dbt_project.yml").write_text("name: test\n", encoding="utf-8")
        (tmp_path / ".github").mkdir()
        (tmp_path / "pyproject.toml").write_text('[project]\nname = "dp"\n', encoding="utf-8")
        monkeypatch.chdir(tmp_path)

        result = _invoke("mcp", "install")

        assert result.exit_code != 0
        assert "dataplatform" in result.output
        assert not (tmp_path / ".mcp.json").exists()


@pytest.mark.parametrize(
    "content",
    [
        "",
        '[project]\nname = "x"\n',
        '[tool.kairos]\nchannel = "stable"\n',
        '[tool.kairos]\nmcp = false\n[tool.kairos.test-ref]\nsha = "a"\n',
        '[tool.kairos] # settings\r\nchannel = "x"\r\n',
        "[tool.kairos]",
    ],
)
def test_the_opt_in_is_written_without_touching_other_lines(content):
    written = with_mcp_opt_in(content)

    data = tomllib.loads(written)
    assert data["tool"]["kairos"]["mcp"] is True
    written_lines = written.splitlines()
    for line in content.splitlines():
        if not line.startswith("mcp ="):
            assert line in written_lines
    if "\r\n" in content:
        assert "mcp = true\r\n" in written


def test_registration_comparison_is_by_json(tmp_path):
    source = _SCAFFOLD_DIR / "mcp.json"
    target = tmp_path / ".mcp.json"

    target.write_bytes(source.read_bytes().replace(b"\n", b"\r\n"))
    assert registration_is_untouched(target, source)
    assert registers_kairos_server(target)

    target.write_text("{not json", encoding="utf-8")
    assert not registration_is_untouched(target, source)
    assert not registers_kairos_server(target)
