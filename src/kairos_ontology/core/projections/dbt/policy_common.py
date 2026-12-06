# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Shared authored-value helpers for policy normalization (leaf module).

Extracted from ``policy_normalize`` so the Gold security module (DD-263) can reuse
them without importing the normalizer, which imports it back.
"""

from __future__ import annotations

from enum import Enum
from typing import TypeVar

from .diagnostics import Diagnostic
from .policy_specs import (
    AuthoredValuesFact,
    EffectiveValue,
    PolicyProvenance,
    PolicySource,
)

E = TypeVar("E", bound=Enum)


class PolicyNormalizationError(ValueError):
    """An actionable, deterministic authored-policy failure."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        rule_id: str,
        resource_uri: str = "",
        predicate_uri: str = "",
    ) -> None:
        self.code = code
        self.rule_id = rule_id
        self.resource_uri = resource_uri
        self.predicate_uri = predicate_uri
        stage = (
            "preparation"
            if code.startswith("prep.")
            else (
                "identity"
                if code.startswith(("identity.", "lineage."))
                else (
                    "runtime"
                    if code.startswith(("incremental.", "runtime.", "hash."))
                    else (
                        "temporal_fk"
                        if code.startswith(("temporal.", "fk.", "foreign-key."))
                        else (
                            "adapter"
                            if code.startswith(("adapter.", "capability."))
                            else (
                                "quality"
                                if code.startswith(("dq.", "quality."))
                                else "gold"
                                if code.startswith("gold.")
                                else "normalization"
                            )
                        )
                    )
                )
            )
        )
        owner_skill = {
            "preparation": "kairos-design-source",
            "identity": "kairos-design-silver",
            "runtime": "kairos-design-silver",
            "temporal_fk": "kairos-design-silver",
            "adapter": "kairos-execute-validate",
            "quality": "kairos-design-silver",
            "gold": "kairos-design-gold",
        }.get(stage, "kairos-execute-validate")
        self.diagnostic = Diagnostic(
            code=code,
            message=message,
            rule_id=rule_id,
            resource_uri=resource_uri,
            predicate_uri=predicate_uri,
            stage=stage,
            owner_skill=owner_skill,
            evidence=tuple(
                item
                for item in (
                    f"resource:{resource_uri}" if resource_uri else "",
                    f"predicate:{predicate_uri}" if predicate_uri else "",
                    f"rule:{rule_id}",
                )
                if item
            ),
            remediation=f"Resolve {code} with {owner_skill}.",
        )
        location = resource_uri or "<project>"
        predicate = f" ({predicate_uri})" if predicate_uri else ""
        super().__init__(f"{code}: {message} at {location}{predicate} [{rule_id}]")


def _error(
    code: str,
    message: str,
    fact: AuthoredValuesFact | None,
    rule_id: str,
    *,
    resource_uri: str = "",
) -> PolicyNormalizationError:
    return PolicyNormalizationError(
        code,
        message,
        rule_id=rule_id,
        resource_uri=fact.resource_uri if fact is not None else resource_uri,
        predicate_uri=fact.predicate_uri if fact is not None else "",
    )


def _single(
    fact: AuthoredValuesFact | None,
    label: str,
    rule_id: str,
) -> str:
    if fact is None or not fact.values:
        raise _error(
            "policy.missing-value",
            f"{label} is required",
            fact,
            rule_id,
        )
    if len(fact.values) != 1:
        raise _error(
            "policy.contradictory-values",
            f"{label} must have exactly one value; found {fact.values!r}",
            fact,
            rule_id,
        )
    value = fact.values[0].strip()
    if not value:
        raise _error(
            "policy.empty-value",
            f"{label} cannot be empty",
            fact,
            rule_id,
        )
    return value


def _optional_single(
    fact: AuthoredValuesFact | None,
    label: str,
    rule_id: str,
) -> str | None:
    if fact is None:
        return None
    return _single(fact, label, rule_id)


def _many(
    fact: AuthoredValuesFact | None,
    label: str,
    rule_id: str,
    *,
    required: bool = True,
    split_commas: bool = False,
) -> tuple[str, ...]:
    if fact is None or not fact.values:
        if required:
            raise _error("policy.missing-value", f"{label} is required", fact, rule_id)
        return ()
    values: list[str] = []
    for raw in fact.values:
        candidates = raw.split(",") if split_commas else (raw,)
        values.extend(item.strip() for item in candidates if item.strip())
    result = tuple(dict.fromkeys(values))
    if required and not result:
        raise _error("policy.empty-value", f"{label} cannot be empty", fact, rule_id)
    return result


def _provenance(
    fact: AuthoredValuesFact,
    rule_id: str,
    *,
    source: PolicySource = PolicySource.AUTHORED,
    evidence: tuple[str, ...] = (),
) -> PolicyProvenance:
    return PolicyProvenance(
        source=source,
        rule_id=rule_id,
        resource_uri=fact.resource_uri,
        predicate_uri=fact.predicate_uri,
        evidence=evidence,
    )


def _effective(
    value: object,
    fact: AuthoredValuesFact,
    rule_id: str,
    *,
    source: PolicySource = PolicySource.AUTHORED,
    evidence: tuple[str, ...] = (),
) -> EffectiveValue:
    return EffectiveValue(value, _provenance(fact, rule_id, source=source, evidence=evidence))


def _default(value: object, rule_id: str, evidence: str) -> EffectiveValue:
    return EffectiveValue(
        value,
        PolicyProvenance(
            source=PolicySource.DEFAULT,
            rule_id=rule_id,
            evidence=(evidence,),
        ),
    )


def _enum(
    fact: AuthoredValuesFact,
    enum_type: type[E],
    label: str,
    rule_id: str,
) -> EffectiveValue[E]:
    raw = _single(fact, label, rule_id)
    try:
        value = enum_type(raw)
    except ValueError as exc:
        supported = ", ".join(item.value for item in enum_type)
        raise _error(
            "policy.unsupported-value",
            f"unsupported {label} {raw!r}; expected one of: {supported}",
            fact,
            rule_id,
        ) from exc
    return _effective(value, fact, rule_id)


def _bool(fact: AuthoredValuesFact, label: str, rule_id: str) -> EffectiveValue[bool]:
    raw = _single(fact, label, rule_id).lower()
    if raw not in {"true", "false"}:
        raise _error(
            "policy.unsupported-value",
            f"{label} must be the boolean true or false, not {raw!r}",
            fact,
            rule_id,
        )
    return _effective(raw == "true", fact, rule_id)


def _text(
    fact: AuthoredValuesFact,
    label: str,
    rule_id: str,
    *,
    source: PolicySource = PolicySource.AUTHORED,
) -> EffectiveValue[str]:
    return _effective(_single(fact, label, rule_id), fact, rule_id, source=source)


def _texts(
    fact: AuthoredValuesFact | None,
    label: str,
    rule_id: str,
    *,
    required: bool = True,
    split_commas: bool = False,
) -> EffectiveValue[tuple[str, ...]]:
    if fact is None:
        if required:
            raise _error("policy.missing-value", f"{label} is required", fact, rule_id)
        return _default((), rule_id, f"No {label} was authored.")
    return _effective(
        _many(
            fact,
            label,
            rule_id,
            required=required,
            split_commas=split_commas,
        ),
        fact,
        rule_id,
    )
