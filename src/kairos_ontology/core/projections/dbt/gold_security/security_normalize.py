# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Normalize a bound security fact into an effective, fail-closed security policy."""

from __future__ import annotations

from ..policy_common import PolicyNormalizationError, _bool, _text, _texts
from ..policy_specs import SecurityFact, SecurityPolicySpec


def normalize_security(fact: SecurityFact) -> SecurityPolicySpec:
    fail_closed = _bool(
        fact.fail_closed,
        "security fail-closed flag",
        "DD-113-security",
    )
    if not fail_closed.value:
        raise PolicyNormalizationError(
            "security.not-fail-closed",
            "RLS/OLS security policy must set failClosed true",
            rule_id="DD-113-security",
            resource_uri=fact.resource_uri,
        )
    result = SecurityPolicySpec(
        resource_uri=fact.resource_uri,
        entitlement_source=_text(
            fact.entitlement_source,
            "security entitlement source",
            "DD-113-security",
        ),
        identity_mapping=_text(
            fact.identity_mapping,
            "security identity mapping",
            "DD-113-security",
        ),
        role_policies=_texts(
            fact.role_policies,
            "security role policies",
            "DD-113-security",
        ),
        filter_direction=_text(
            fact.filter_direction,
            "security filter direction",
            "DD-113-security",
        ),
        bindings=_texts(
            fact.bindings,
            "security bindings",
            "DD-113-security",
        ),
        positive_tests=_texts(
            fact.positive_tests,
            "positive security tests",
            "DD-113-security",
        ),
        negative_tests=_texts(
            fact.negative_tests,
            "negative security tests",
            "DD-113-security",
        ),
        test_evidence=_texts(
            fact.test_evidence,
            "security test evidence",
            "DD-113-security",
        ),
        fail_closed=fail_closed,
    )
    if not result.test_evidence.value:
        raise PolicyNormalizationError(
            "security.test-evidence-missing",
            "security policy requires positive/negative test evidence",
            rule_id="DD-113-security",
            resource_uri=fact.resource_uri,
        )
    return result
