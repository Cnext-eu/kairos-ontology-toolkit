# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""The product report names the security policy file relative to the hub (#1204).

It used to carry the absolute path of the machine that emitted it, so the report and the
compile manifest that hashes it changed with the clone's location.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from kairos_ontology.core.hub_utils import publish_root
from kairos_ontology.core.projections.dbt.policy_bind import load_product_security
from tests.test_gold_product_model_files import _emit_product

RLS_HUB = Path(__file__).parent / "scenarios" / "rls-hub"
PRODUCT = "sales"


def _emit_at(location: Path) -> Path:
    hub = location / "hub"
    shutil.copytree(RLS_HUB, hub, ignore=shutil.ignore_patterns("expected", ".kairos"))
    result = _emit_product(hub, PRODUCT)
    assert result.exit_code == 0, result.output
    return publish_root(hub) / "powerbi" / PRODUCT


def test_the_report_names_the_policy_file_relative_to_the_hub(tmp_path: Path):
    output = _emit_at(tmp_path)
    report = json.loads((output / f"{PRODUCT}-gold-product.json").read_text(encoding="utf-8"))
    assert report["security"]["source"] == "model/security/sales.ttl"
    assert str(tmp_path) not in json.dumps(report)


def test_two_clones_emit_the_same_report_and_manifest(tmp_path: Path):
    first = _emit_at(tmp_path / "clone-a")
    second = _emit_at(tmp_path / "somewhere" / "else" / "clone-b")
    report = f"{PRODUCT}-gold-product.json"
    assert (first / report).read_bytes() == (second / report).read_bytes()
    manifest = f".kairos-compile-manifest.gold-{PRODUCT}.json"
    assert (first.parent / manifest).read_bytes() == (second.parent / manifest).read_bytes()


def test_a_policy_folder_outside_a_hub_keeps_a_usable_path(tmp_path: Path):
    """Not two levels below a hub root: the path is still reported, with forward slashes."""
    folder = tmp_path / "policies"
    folder.mkdir()
    shutil.copyfile(RLS_HUB / "model" / "security" / "sales.ttl", folder / "sales.ttl")
    loaded = load_product_security(folder)
    (source,) = {policy.source_path for policy in loaded.policies.values()}
    assert source.endswith("/policies/sales.ttl")
    assert "\\" not in source
    assert not Path(source).is_absolute()
