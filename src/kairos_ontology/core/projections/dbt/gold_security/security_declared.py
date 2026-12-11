# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Secure by design: an enabled hub's every data product declares its security (DD-263).

The module is enabled by any ``model/security/*.ttl``, or by ``gold.security: required``
in ``kairos.yaml``. Then a product either has a security policy in ``model/security/``
or records why it needs none: ``security: {required: false, reason: ...}`` on the product
in ``kairos.yaml``. A hub that never enables the module is never asked.
"""

from __future__ import annotations

from ..gold_specs import GoldContractError
from ..policy_specs import SecurityPolicySpec

_RULE = "DD-263-security"


def _fail(code: str, message: str) -> None:
    raise GoldContractError(code, message, rule_id=_RULE)


def check_security_declared(
    product_name: str,
    security: SecurityPolicySpec | None,
    *,
    required: bool,
    config_waiver: str,
) -> None:
    """Raise unless the product has a policy or a waiver in ``kairos.yaml``, not both."""
    if security is not None and config_waiver:
        _fail(
            "security.conflicting-declaration",
            (
                f"Data product {product_name!r} has a security policy "
                f"({security.source_path or security.resource_uri}) and kairos.yaml says it "
                "needs none; remove one"
            ),
        )
    if not required or security is not None or config_waiver:
        return
    _fail(
        "security.product-undeclared",
        (
            f"this hub enables row-level security, and data product {product_name!r} declares "
            "no security policy. Add one in model/security/ "
            f'(kairos-ext:securesProduct "{product_name}"), or record why every user may '
            "see all of its rows: security: {required: false, reason: ...} on the product "
            "in kairos.yaml (declare the product there if it is a domain standing alone)"
        ),
    )
