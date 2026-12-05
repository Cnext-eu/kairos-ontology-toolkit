# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Secure by design: an enabled hub's every Gold product declares its security (DD-263).

The module is enabled by a ``*-security-ext.ttl`` overlay anywhere in the hub, or by
``gold.security: required`` in ``kairos.yaml``. Then a product either has a security
policy or records why it needs none: ``security: {required: false, reason: ...}`` on a
declared product, or ``kairos-ext:securityNotRequired "<reason>"`` in exactly one domain
of the product. A hub that never enables the module is never asked.
"""

from __future__ import annotations

from ..gold_specs import GoldContractError, GoldSecuritySpec

_RULE = "DD-263-security"


def _fail(code: str, message: str) -> None:
    raise GoldContractError(code, message, rule_id=_RULE)


def check_security_declared(
    product_name: str,
    security: GoldSecuritySpec | None,
    *,
    required: bool,
    config_waiver: str,
    ttl_waivers: tuple[tuple[str, str], ...],
) -> None:
    """Raise unless the product has a policy or exactly one recorded waiver.

    *ttl_waivers* is ``(domain, reason)`` for every ``securityNotRequired`` of the
    product's domains.
    """
    if security is not None and (config_waiver or ttl_waivers):
        where = "kairos.yaml" if config_waiver else ", ".join(domain for domain, _ in ttl_waivers)
        _fail(
            "security.conflicting-declaration",
            (
                f"Gold product {product_name!r} has a security policy and also says it needs "
                f"none ({where}); remove one"
            ),
        )
    if len(ttl_waivers) > 1:
        _fail(
            "security.conflicting-declaration",
            (
                f"securityNotRequired is declared in several domains of Gold product "
                f"{product_name!r} ({', '.join(domain for domain, _ in ttl_waivers)}); "
                "declare it once, like the security policy itself"
            ),
        )
    if not required or security is not None or config_waiver or ttl_waivers:
        return
    _fail(
        "security.product-undeclared",
        (
            f"this hub enables row-level security, and Gold product {product_name!r} declares "
            "no security policy. Add one in a <domain>-security-ext.ttl, or record why every "
            "user may see all of its rows: security: {required: false, reason: ...} on the "
            'product in kairos.yaml, or kairos-ext:securityNotRequired "<reason>" on one '
            "domain's ontology"
        ),
    )
