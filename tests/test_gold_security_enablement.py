# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""DD-263 stage D: once a hub enables row-level security, every product declares it."""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from kairos_ontology.cli.main import cli
from kairos_ontology.core.projections.dbt.gold_connection import (
    GoldContractError,
    implicit_gold_product,
    parse_gold_products,
    security_module_enabled,
)
from tests.rls_synthetic.fixtures import party_hub, party_security_file


def _emit(hub: Path, monkeypatch, product: str = "party"):
    monkeypatch.chdir(hub)
    return CliRunner().invoke(cli, ["emit-gold", product, "--confirm-emit"])


def test_a_hub_that_never_enables_security_is_not_asked(tmp_path: Path, monkeypatch):
    hub = party_hub(tmp_path)
    assert security_module_enabled(hub) is False
    assert _emit(hub, monkeypatch).exit_code == 0


def test_required_hub_refuses_a_product_without_policy(tmp_path: Path, monkeypatch):
    hub = party_hub(tmp_path, gold={"security": "required"})
    assert security_module_enabled(hub) is True

    result = _emit(hub, monkeypatch)

    assert result.exit_code != 0
    assert "security.product-undeclared" in result.output


def test_a_product_policy_enables_the_module(tmp_path: Path):
    hub = party_hub(tmp_path, security="entitled", target="Customer.customer_id")
    assert security_module_enabled(hub) is True
    assert implicit_gold_product(hub, "party").security_required is True


def test_compile_check_fails_on_an_undeclared_product(tmp_path: Path, monkeypatch):
    hub = party_hub(tmp_path, gold={"security": "required"})
    monkeypatch.chdir(hub)
    result = CliRunner().invoke(cli, ["compile", "party", "--check"])

    assert result.exit_code == 1, result.output
    assert "security.product-undeclared" in result.output


def test_kairos_yaml_waiver_with_reason_passes(tmp_path: Path, monkeypatch):
    hub = party_hub(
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


def test_policy_and_waiver_together_conflict(tmp_path: Path, monkeypatch):
    hub = party_hub(
        tmp_path,
        security="entitled",
        target="Customer.customer_id",
        gold={
            "products": [
                {
                    "name": "customers",
                    "domains": ["party"],
                    "security": {"required": False, "reason": "public customer register"},
                }
            ],
        },
    )
    policy = party_security_file(hub)
    policy.write_text(
        policy.read_text(encoding="utf-8").replace(
            'securesProduct "party"', 'securesProduct "customers"'
        ),
        encoding="utf-8",
    )
    result = _emit(hub, monkeypatch, "customers")

    assert result.exit_code != 0
    assert "security.conflicting-declaration" in result.output


def test_a_waiver_in_a_domain_file_is_refused(tmp_path: Path, monkeypatch):
    """Waivers live in kairos.yaml only; the old ``securityNotRequired`` blocks."""
    hub = party_hub(tmp_path, gold={"security": "required"})
    (hub / "model" / "extensions" / "party-security-ext.ttl").write_text(
        "@prefix kairos-ext: <https://kairos.cnext.eu/ext#> .\n"
        "<https://example.test/ontology/party> kairos-ext:securityNotRequired "
        '"reference data" .\n',
        encoding="utf-8",
    )
    result = _emit(hub, monkeypatch)
    assert result.exit_code != 0
    assert "security.policy-in-domain-extension" in result.output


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


def test_hub_snapshot_observes_the_security_policies_and_mode(tmp_path: Path):
    from kairos_ontology.core.hub_inspection import gather_hub_input_snapshot

    plain = gather_hub_input_snapshot(party_hub(tmp_path / "plain"), ["party"])
    assert plain.security_required is False
    assert plain.security_policy_files == ()

    secured = gather_hub_input_snapshot(
        party_hub(tmp_path / "secured", security="entitled", target="Customer.customer_id"),
        ["party"],
    )
    assert secured.security_required is True
    assert secured.security_policy_files == ("model/security/party.ttl",)

    required = gather_hub_input_snapshot(
        party_hub(tmp_path / "required", gold={"security": "required"}), ["party"]
    )
    assert required.security_required is True
    assert required.security_policy_files == ()
