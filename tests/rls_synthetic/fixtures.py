# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Shared hub and policy builders for the DD-263 security tests.

Security is authored per Gold product in ``model/security/*.ttl`` (DD-263). Two small
bases, each mutated per test:

- the acme ``client`` gold extension (``tests/scenarios/acme-hub``) in a scratch hub whose
  ``model/security/client.ttl`` secures product ``client``: :func:`client_policy`,
  :func:`write_client`, :func:`with_policy`, :func:`generate_client`;
- a copy of ``tests/scenarios/v5-hub`` with a ``party`` Gold product and, optionally,
  ``model/security/party.ttl``: :func:`party_hub`.

The committed end-to-end hub, the one the Fabric run deploys, is ``tests/scenarios/rls-hub``.
Test modules import from here, never from each other.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import yaml

from kairos_ontology.core.projections.dbt.gold_specs import GoldTableSpec
from kairos_ontology.core.projections.dbt.policy_specs import GoldTableRole
from tests.test_gold_projector import _DIRECT_LAKE_HUB_ROOT, _generate, _gold_text, _write_gold

# --- acme `client` product ------------------------------------------------------------

ROLES = "client/Client.SemanticModel/definition/roles/security.tmdl"
TABLES = "client/Client.SemanticModel/definition/tables"
MODEL = "client/Client.SemanticModel/definition/model.tmdl"
REPORT = "client/client-gold-product.json"

#: The prefixes at the head of every ``model/security/client.ttl`` :func:`with_policy`
#: writes.
SECURITY_HEADER = """@prefix acme: <https://acme.example/ontology/client#> .
@prefix kairos-ext: <https://kairos.cnext.eu/ext#> .

"""


def policy_block(
    *,
    identity: str = "objectId",
    tables: tuple[str, ...] = ("CountryPermissions",),
    extra: str = "",
) -> str:
    """A dynamic ``acme:ClientSecurity`` policy over the named entitlement tables."""
    linked = " , ".join(f"acme:{name}" for name in tables)
    return f"""acme:ClientSecurity a kairos-ext:SecurityPolicy ;
    kairos-ext:securesProduct "client" ;
    kairos-ext:rolePolicy "ClientReader" ;
    kairos-ext:identityExpression "{identity}" ;
{extra}    kairos-ext:entitlementTable {linked} ;
    kairos-ext:positiveSecurityTest "authorized-client-reader" ;
    kairos-ext:negativeSecurityTest "unauthorized-client-reader" ;
    kairos-ext:securityTestEvidence "security-run:client-access-v1" ;
    kairos-ext:failClosed true .
"""


def entitlement_ttl(name: str, key: str, target: str, *, extra: str = "") -> str:
    """One ``acme:<name>`` entitlement table in schema ``permissions``."""
    return f"""
acme:{name} a kairos-ext:EntitlementTable ;
    kairos-ext:entitlementSchema "permissions" ;
    kairos-ext:entitlementTableName "{name}" ;
    kairos-ext:entitlementUserColumn "user_reference" ;
    kairos-ext:entitlementKeyColumn "{key}" ;
{extra}    kairos-ext:entitlementTarget [ {target} ] .
"""


def with_policy(block: str) -> str:
    """A ``model/security/client.ttl`` declaring *block*."""
    return SECURITY_HEADER + block


def client_security_file(hub: Path) -> Path:
    return hub / "model" / "security" / "client.ttl"


def write_client(tmp_path: Path, security: str, *, gold: str | None = None) -> Path:
    """Make *tmp_path* a scratch hub: ``model/security/client.ttl`` (*security*), the
    Direct Lake ``kairos.yaml`` and a ``client-gold-ext.ttl``.

    The gold extension is the acme one unless *gold* is given. Returns its path; pass it
    to :func:`generate_client`, which uses its folder as the hub.
    """
    policy = client_security_file(tmp_path)
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(security, encoding="utf-8")
    config = tmp_path / "kairos.yaml"
    if not config.is_file():
        config.write_text(
            (_DIRECT_LAKE_HUB_ROOT / "kairos.yaml").read_text(encoding="utf-8"), encoding="utf-8"
        )
    return _write_gold(tmp_path, "client", _gold_text("client") if gold is None else gold)


def generate_client(gold_path: Path, **kwargs) -> dict[str, str]:
    """The acme ``client`` product, its policy read from the hub beside *gold_path*."""
    kwargs.setdefault("hub_root", gold_path.parent)
    return _generate("client", gold_path=gold_path, **kwargs)


def client_policy(
    tmp_path: Path,
    *,
    identity: str = "objectId",
    extra: str = "",
    table_extra: str = "",
    target: str = 'kairos-ext:targetColumn "Client.country"',
) -> Path:
    """The acme ``client`` product with one policy on ``CountryPermissions``."""
    block = policy_block(identity=identity, extra=extra) + entitlement_ttl(
        "CountryPermissions", "country_reference", target, extra=table_extra
    )
    return write_client(tmp_path, with_policy(block))


# --- v5-hub `party` product -----------------------------------------------------------

V5_HUB = Path(__file__).parents[1] / "scenarios" / "v5-hub"

PARTY_GOLD_EXT = """
@prefix party: <https://example.test/ontology/party#> .
@prefix kairos-ext: <https://kairos.cnext.eu/ext#> .

<https://example.test/ontology/party>
  kairos-ext:goldSchema "gold" ;
  kairos-ext:goldProductProfile "dimensional-powerbi-v1" .

party:Customer
  kairos-ext:goldTableType "dimension" ;
  kairos-ext:goldTableName "dim_customer" ;
  kairos-ext:goldSourceModel "customer" ;
  kairos-ext:goldSourceVersion "1.0.0" ;
  kairos-ext:dimensionExposure "current-only" ;
  kairos-ext:dimensionVersionBinding "current" .
"""

PARTY_SECURITY = """
@prefix party: <https://example.test/ontology/party#> .
@prefix kairos-ext: <https://kairos.cnext.eu/ext#> .

party:PartySecurity a kairos-ext:SecurityPolicy ;
    kairos-ext:securesProduct "party" ;
    kairos-ext:rolePolicy "Reader" ;
    kairos-ext:identityExpression "{identity}" ;
    kairos-ext:positiveSecurityTest "authorized-reader" ;
    kairos-ext:negativeSecurityTest "unauthorized-reader" ;
    kairos-ext:securityTestEvidence "security-run:party-v1" ;
    kairos-ext:failClosed true .
"""

PARTY_ENTITLEMENT = """
party:PartySecurity kairos-ext:entitlementTable party:CustomerPermissions .

party:CustomerPermissions a kairos-ext:EntitlementTable ;
    kairos-ext:entitlementSchema "permissions" ;
    kairos-ext:entitlementTableName "CustomerPermissions" ;
    kairos-ext:entitlementUserColumn "user_reference" ;
    kairos-ext:entitlementKeyColumn "customer_reference" ;
    kairos-ext:entitlementTarget [ kairos-ext:targetColumn "{target}" ] .
"""


def party_security_file(hub: Path) -> Path:
    return hub / "model" / "security" / "party.ttl"


def party_hub(
    tmp_path: Path,
    *,
    security: str | None = None,
    identity: str = "objectId",
    target: str = "Customer.customer_id",
    gold: dict | None = None,
    gold_ext_extra: str = "",
) -> Path:
    """A ``v5-hub`` copy at ``tmp_path/hub`` with a ``party`` Gold product.

    *security*: ``None`` (no policy), ``"overlay"`` (a policy without entitlement table,
    which fails closed) or ``"entitled"`` (the policy plus ``CustomerPermissions`` on
    *target*), written to ``model/security/party.ttl``. *gold* is merged into
    ``kairos.yaml``'s ``gold`` section.
    """
    if security not in (None, "overlay", "entitled"):
        raise ValueError(f"security must be None, 'overlay' or 'entitled', not {security!r}")
    hub = tmp_path / "hub"
    shutil.copytree(V5_HUB, hub)
    extensions = hub / "model" / "extensions"
    extensions.mkdir(parents=True, exist_ok=True)
    (extensions / "party-gold-ext.ttl").write_text(
        PARTY_GOLD_EXT + gold_ext_extra, encoding="utf-8"
    )
    if security is not None:
        policy = PARTY_SECURITY.format(identity=identity)
        if security == "entitled":
            policy += PARTY_ENTITLEMENT.format(target=target)
        party_security_file(hub).parent.mkdir(parents=True, exist_ok=True)
        party_security_file(hub).write_text(policy, encoding="utf-8")
    if gold:
        config_path = hub / "kairos.yaml"
        config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        config["gold"].update(gold)
        config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    return hub


# --- spec objects ---------------------------------------------------------------------


def table_spec(name: str, role: GoldTableRole) -> GoldTableSpec:
    """A columnless Gold table spec, for graph-level unit tests."""
    return GoldTableSpec(
        resource_uri=f"urn:test#{name}",
        name=name,
        schema_name="gold",
        role=role,
        source_model=name,
        source_version="1.0.0",
        columns=(),
        primary_key=f"{name}_sk",
    )
