# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""DD-263 stage D: once a hub enables row-level security, every product declares it."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from kairos_ontology.cli.main import cli
from kairos_ontology.core.projections.dbt.gold_connection import (
    GoldContractError,
    implicit_gold_product,
    parse_gold_products,
    security_module_enabled,
)
from tests.test_gold_security_dynamic import _PARTY_GOLD_EXT, _entitled_hub

_V5_HUB = Path(__file__).parent / "scenarios" / "v5-hub"


def _hub(tmp_path: Path, *, gold: dict | None = None, gold_ext_extra: str = "") -> Path:
    hub = tmp_path / "hub"
    shutil.copytree(_V5_HUB, hub)
    extensions = hub / "model" / "extensions"
    extensions.mkdir(parents=True, exist_ok=True)
    (extensions / "party-gold-ext.ttl").write_text(
        _PARTY_GOLD_EXT + gold_ext_extra, encoding="utf-8"
    )
    if gold:
        config_path = hub / "kairos.yaml"
        config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        config["gold"].update(gold)
        config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    return hub


def _emit(hub: Path, monkeypatch, product: str = "party"):
    monkeypatch.chdir(hub)
    return CliRunner().invoke(cli, ["emit-gold", product, "--confirm-emit"])


def test_a_hub_that_never_enables_security_is_not_asked(tmp_path: Path, monkeypatch):
    hub = _hub(tmp_path)
    assert security_module_enabled(hub) is False
    assert _emit(hub, monkeypatch).exit_code == 0


def test_required_hub_refuses_a_product_without_policy(tmp_path: Path, monkeypatch):
    hub = _hub(tmp_path, gold={"security": "required"})
    assert security_module_enabled(hub) is True

    result = _emit(hub, monkeypatch)

    assert result.exit_code != 0
    assert "security.product-undeclared" in result.output


def test_a_security_overlay_enables_the_module(tmp_path: Path):
    hub = _entitled_hub(tmp_path, "Customer.customer_id")
    assert security_module_enabled(hub) is True
    assert implicit_gold_product(hub, "party").security_required is True


def test_compile_check_fails_on_an_undeclared_product(tmp_path: Path, monkeypatch):
    hub = _hub(tmp_path, gold={"security": "required"})
    monkeypatch.chdir(hub)
    result = CliRunner().invoke(cli, ["compile", "party", "--check"])

    assert result.exit_code == 1, result.output
    assert "security.product-undeclared" in result.output


def test_kairos_yaml_waiver_with_reason_passes(tmp_path: Path, monkeypatch):
    hub = _hub(
        tmp_path,
        gold={
            "security": "required",
            "products": [
                {
                    "name": "customers",
                    "domains": ["party"],
                    "security": {"required": False, "reason": "public customer register"},
                }
            ],
        },
    )
    result = _emit(hub, monkeypatch, "customers")
    assert result.exit_code == 0, result.output


def test_ttl_waiver_passes_for_an_implicit_product(tmp_path: Path, monkeypatch):
    hub = _hub(
        tmp_path,
        gold={"security": "required"},
        gold_ext_extra=(
            "\n<https://example.test/ontology/party> kairos-ext:securityNotRequired "
            '"reference data, approved by the data owner" .\n'
        ),
    )
    result = _emit(hub, monkeypatch)
    assert result.exit_code == 0, result.output


def test_policy_and_waiver_together_conflict(tmp_path: Path, monkeypatch):
    hub = _entitled_hub(tmp_path, "Customer.customer_id")
    gold_ext = hub / "model" / "extensions" / "party-gold-ext.ttl"
    gold_ext.write_text(
        gold_ext.read_text(encoding="utf-8")
        + '\n<https://example.test/ontology/party> kairos-ext:securityNotRequired "x" .\n',
        encoding="utf-8",
    )
    result = _emit(hub, monkeypatch)

    assert result.exit_code != 0
    assert "security.conflicting-declaration" in result.output


def _config(product_security: object = None, security: object = None) -> dict:
    product: dict = {"name": "customers", "domains": ["party"]}
    if product_security is not None:
        product["security"] = product_security
    gold: dict = {"products": [product]}
    if security is not None:
        gold["security"] = security
    return {"gold": gold}


def test_product_waiver_needs_a_reason():
    with pytest.raises(GoldContractError, match="needs a 'reason'"):
        parse_gold_products(_config({"required": False}))


def test_product_security_takes_only_known_keys():
    with pytest.raises(GoldContractError, match="takes only 'required' and 'reason'"):
        parse_gold_products(_config({"required": True, "who": "me"}))


def test_gold_security_mode_is_closed():
    with pytest.raises(GoldContractError, match="'required' or 'optional'"):
        parse_gold_products(_config(security="yes"))


def test_product_level_required_without_hub_mode():
    (product,) = parse_gold_products(_config({"required": True}))
    assert product.security_required is True
    assert product.security_waiver == ""
    (plain,) = parse_gold_products(_config())
    assert plain.security_required is False


def test_hub_snapshot_observes_the_security_overlay_and_mode(tmp_path: Path):
    from kairos_ontology.core.hub_inspection import gather_hub_input_snapshot
    from kairos_ontology.core.next_actions import InputStatus

    plain = gather_hub_input_snapshot(_hub(tmp_path / "plain"), ["party"])
    assert plain.security_required is False
    assert plain.domains[0].security_policy is InputStatus.MISSING

    secured = gather_hub_input_snapshot(
        _entitled_hub(tmp_path / "secured", "Customer.customer_id"), ["party"]
    )
    assert secured.security_required is True
    assert secured.domains[0].security_policy is InputStatus.PRESENT

    required = gather_hub_input_snapshot(
        _hub(tmp_path / "required", gold={"security": "required"}), ["party"]
    )
    assert required.security_required is True
    assert required.domains[0].security_policy is InputStatus.MISSING
