# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Provenance against the synthetic ``v5-hub`` scenario (DD-218, DD-270).

``compile --emit`` keeps the provenance sidecar out of the tracked dbt tree, so an edit
that changes no model changes no tracked byte. ``package-dbt-release`` writes the sidecar
into the release archive instead.

Uses the embedded hub rather than a hand-built minimal one so the assertions run over
real authored inputs: two bindings, two source vocabularies, an ontology, contracted dbt
models and the packaged templates.
"""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import zipfile
from pathlib import Path

from click.testing import CliRunner

from kairos_ontology.cli.compile import _emit_compile_artifacts
from kairos_ontology.cli.main import cli
from kairos_ontology.core.compiler import CompileMode, compile_domain
from kairos_ontology.core.compiler.emit import emit_artifacts
from kairos_ontology.core.compiler.provenance import PROVENANCE_SCHEMA

_HUB = Path(__file__).parent / "v5-hub"
_SIDECAR = "metadata/party.provenance.json"
_MANIFEST = ".kairos-compile-manifest.party.json"


def _hub(tmp_path: Path) -> tuple[Path, Path]:
    """Return ``(hub, emit target)`` at the layout the CLI resolves on its own."""
    hub = tmp_path / "ontology-hub"
    shutil.copytree(_HUB, hub)
    return hub, tmp_path / "ontology-hub-publish" / "medallion" / "dbt"


def _emit(hub: Path, target: Path) -> None:
    _emit_compile_artifacts(compile_domain(hub, "party", CompileMode.EMIT), target, hub)


def _tree(target: Path) -> dict[str, bytes]:
    return {
        path.relative_to(target).as_posix(): path.read_bytes()
        for path in sorted(target.rglob("*"))
        if path.is_file()
    }


def _package(hub: Path, monkeypatch, *args: str):
    monkeypatch.chdir(hub)
    return CliRunner().invoke(cli, ["package-dbt-release", *args])


def _archive(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(path.read_bytes())) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


# --- compile --emit ---------------------------------------------------------------------


def test_emit_writes_no_sidecar_and_the_manifest_does_not_list_one(tmp_path):
    hub, target = _hub(tmp_path)
    _emit(hub, target)

    assert not (target / _SIDECAR).exists()
    manifest = json.loads((target / _MANIFEST).read_text(encoding="utf-8"))
    assert set(manifest) == {"files", "schema"}
    assert not [item for item in manifest["files"] if item["path"].endswith(".provenance.json")]


def test_an_input_edit_that_changes_no_model_changes_no_tracked_byte(tmp_path):
    """The point of DD-270 (#1274): two such edits can no longer conflict in Git."""
    hub, target = _hub(tmp_path)
    _emit(hub, target)
    before = _tree(target)
    hash_before = compile_domain(hub, "party", CompileMode.CHECK).provenance_hash

    binding = hub / "integration" / "bindings" / "customer.binding.yaml"
    binding.write_text(binding.read_text(encoding="utf-8") + "\n# touched\n", encoding="utf-8")
    _emit(hub, target)

    # Non-vacuity: the edit is one the provenance hash sees.
    assert compile_domain(hub, "party", CompileMode.CHECK).provenance_hash != hash_before
    assert _tree(target) == before


def test_the_next_emit_removes_a_sidecar_an_older_toolkit_left_behind(tmp_path):
    """A hub upgrades by emitting once: the old sidecar is manifest-owned, so it is swept."""
    hub, target = _hub(tmp_path)
    emit_artifacts(
        {_SIDECAR: "{}\n", "models/silver/party/old.sql": "select 1\n"},
        target,
        manifest_name=_MANIFEST,
    )
    assert (target / _SIDECAR).is_file()

    _emit(hub, target)

    assert not (target / _SIDECAR).exists()


# --- package-dbt-release ----------------------------------------------------------------


def test_the_archive_is_the_emitted_tree_plus_one_sidecar_per_domain(tmp_path, monkeypatch):
    hub, target = _hub(tmp_path)
    _emit(hub, target)
    output = tmp_path / "dbt-artifacts.zip"

    result = _package(hub, monkeypatch, "--confirm-emit", "--output", str(output))

    assert result.exit_code == 0, result.output
    members = _archive(output)
    emitted = _tree(target)
    assert set(members) == set(emitted) | {_SIDECAR}
    for path, content in emitted.items():
        assert members[path] == content, path
    # The emitted tree itself is left as it was.
    assert _tree(target) == emitted


def test_the_sidecar_describes_the_authored_inputs(tmp_path, monkeypatch):
    hub, target = _hub(tmp_path)
    _emit(hub, target)
    output = tmp_path / "dbt-artifacts.zip"
    assert _package(hub, monkeypatch, "--confirm-emit", "--output", str(output)).exit_code == 0

    document = json.loads(_archive(output)[_SIDECAR])

    assert document["schema"] == PROVENANCE_SCHEMA
    assert document["domain"] == "party"
    assert document["adapter"] == "fabric-warehouse"
    assert (
        document["provenanceHash"]
        == compile_domain(hub, "party", CompileMode.CHECK).provenance_hash
    )
    digests = {item["name"]: item["sha256"] for item in document["inputs"]}
    for name in (
        "integration/bindings/customer.binding.yaml",
        "integration/bindings/country.binding.yaml",
        "integration/sources/crm/crm.vocabulary.ttl",
        "model/ontologies/party.ttl",
        "kairos.yaml",
    ):
        content = (hub / name).read_text(encoding="utf-8")
        assert digests[name] == hashlib.sha256(content.encode("utf-8")).hexdigest(), name
    assert any(name.startswith("templates/") for name in digests)
    # The name is hashed into `provenance_hash`, so a separator decides the digest: a
    # Windows-flavoured one would make the same hub hash differently per platform.
    assert not [name for name in digests if "\\" in name]


def test_the_archive_is_deterministic_and_its_checksum_file_matches(tmp_path, monkeypatch):
    hub, target = _hub(tmp_path)
    _emit(hub, target)
    first, second = tmp_path / "a" / "dbt-artifacts.zip", tmp_path / "b" / "dbt-artifacts.zip"

    assert _package(hub, monkeypatch, "--confirm-emit", "--output", str(first)).exit_code == 0
    assert _package(hub, monkeypatch, "--confirm-emit", "--output", str(second)).exit_code == 0

    assert first.read_bytes() == second.read_bytes()
    digest = hashlib.sha256(first.read_bytes()).hexdigest()
    checksum = first.with_name("dbt-artifacts.zip.sha256").read_text(encoding="utf-8")
    assert checksum == f"{digest}  dbt-artifacts.zip\n"


def test_a_dry_run_reports_the_same_checksum_and_writes_nothing(tmp_path, monkeypatch):
    hub, target = _hub(tmp_path)
    _emit(hub, target)
    output = tmp_path / "dbt-artifacts.zip"

    dry = _package(hub, monkeypatch, "--output", str(output))

    assert dry.exit_code == 0, dry.output
    assert "Would package" in dry.output
    assert not output.exists()
    assert not output.with_name("dbt-artifacts.zip.sha256").exists()

    assert _package(hub, monkeypatch, "--confirm-emit", "--output", str(output)).exit_code == 0
    assert hashlib.sha256(output.read_bytes()).hexdigest() in dry.output


def test_a_hub_with_nothing_emitted_produces_no_archive(tmp_path, monkeypatch):
    hub, _ = _hub(tmp_path)
    output = tmp_path / "dbt-artifacts.zip"

    result = _package(hub, monkeypatch, "--confirm-emit", "--output", str(output))

    assert result.exit_code == 0, result.output
    assert "nothing to package" in result.output
    assert not output.exists()


def test_a_sidecar_left_in_the_tree_is_replaced_by_the_generated_one(tmp_path, monkeypatch):
    hub, target = _hub(tmp_path)
    _emit(hub, target)
    (target / "metadata").mkdir(exist_ok=True)
    (target / _SIDECAR).write_text('{"stale": true}\n', encoding="utf-8")
    output = tmp_path / "dbt-artifacts.zip"

    assert _package(hub, monkeypatch, "--confirm-emit", "--output", str(output)).exit_code == 0

    assert json.loads(_archive(output)[_SIDECAR])["schema"] == PROVENANCE_SCHEMA


def test_a_sidecar_for_a_domain_no_longer_emitted_is_not_packaged(tmp_path, monkeypatch):
    """It describes an older emit's inputs, and nothing at this commit can regenerate it."""
    hub, target = _hub(tmp_path)
    _emit(hub, target)
    (target / "metadata").mkdir(exist_ok=True)
    (target / "metadata" / "retired.provenance.json").write_text("{}\n", encoding="utf-8")
    output = tmp_path / "dbt-artifacts.zip"

    assert _package(hub, monkeypatch, "--confirm-emit", "--output", str(output)).exit_code == 0

    assert "metadata/retired.provenance.json" not in _archive(output)


def test_a_blocked_domain_refuses_to_package(tmp_path, monkeypatch):
    """Emitted output that the current inputs cannot reproduce gets no provenance claim."""
    hub, target = _hub(tmp_path)
    _emit(hub, target)
    binding = hub / "integration" / "bindings" / "customer.binding.yaml"
    binding.write_text("not: [a, binding\n", encoding="utf-8")
    output = tmp_path / "dbt-artifacts.zip"

    result = _package(hub, monkeypatch, "--confirm-emit", "--output", str(output))

    assert result.exit_code != 0
    assert not output.exists()


def test_a_symlink_in_the_tree_refuses_to_package(tmp_path, monkeypatch):
    import pytest

    hub, target = _hub(tmp_path)
    _emit(hub, target)
    try:
        (target / "link.sql").symlink_to(target / _MANIFEST)
    except OSError:
        pytest.skip("symlinks are not available on this platform")
    output = tmp_path / "dbt-artifacts.zip"

    result = _package(hub, monkeypatch, "--confirm-emit", "--output", str(output))

    assert result.exit_code != 0
    assert "symlink" in result.output
    assert not output.exists()
