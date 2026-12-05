# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Normalize a bound security fact into an effective, fail-closed security policy.

A policy without entitlement tables is the DD-113 placeholder and is normalized exactly
as before. A policy with entitlement tables is a DD-263 dynamic policy: the placeholder's
free-text fields become optional, and ``identityExpression`` becomes required.
"""

from __future__ import annotations

import re

from ..policy_common import PolicyNormalizationError, _bool, _default, _text, _texts
from ..policy_specs import (
    AuthoredValuesFact,
    EffectiveValue,
    EntitlementKeyType,
    EntitlementLookupSpec,
    EntitlementTableFact,
    EntitlementTableSpec,
    EntitlementTargetFact,
    EntitlementTargetSpec,
    IdentityExpression,
    SecurityFact,
    SecurityPolicySpec,
)

_RULE = "DD-113-security"
_DYNAMIC_RULE = "DD-263-security"
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_QUALIFIED = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*$")


def _public_tables(fact: SecurityFact) -> tuple[tuple[str, str], ...]:
    """``securityPublicTable "<table>: <reason>"``; the reason is not optional."""
    result: dict[str, str] = {}
    for value in _values(fact.public_tables):
        table, separator, reason = value.partition(":")
        table, reason = table.strip(), reason.strip()
        if not separator or not _IDENTIFIER.fullmatch(table) or not reason:
            raise _fail(
                "security.invalid-public-table",
                (
                    f"securityPublicTable {value!r} must read \"<table>: <reason>\": "
                    "say why every user of the policy may see all of its rows"
                ),
                fact.resource_uri,
            )
        if table.casefold() in {name.casefold() for name in result}:
            raise _fail(
                "security.invalid-public-table",
                f"securityPublicTable names {table!r} twice",
                fact.resource_uri,
            )
        result[table] = reason
    return tuple(sorted(result.items()))


def _fail(code: str, message: str, resource_uri: str) -> PolicyNormalizationError:
    return PolicyNormalizationError(code, message, rule_id=_DYNAMIC_RULE, resource_uri=resource_uri)


def _values(fact: AuthoredValuesFact | None) -> tuple[str, ...]:
    if fact is None:
        return ()
    return tuple(value.strip() for value in fact.values if value.strip())


def _one(fact: AuthoredValuesFact | None, label: str, resource_uri: str, code: str) -> str:
    values = _values(fact)
    if len(values) != 1:
        raise _fail(code, f"{label} needs exactly one value, found {list(values)!r}", resource_uri)
    return values[0]


def _optional_text(fact: AuthoredValuesFact, label: str, *, dynamic: bool) -> EffectiveValue[str]:
    """The placeholder's free-text fields: required without entitlement tables."""
    if dynamic and not _values(fact):
        return _default("", _DYNAMIC_RULE, f"No {label} was authored; DD-263 does not need one.")
    return _text(fact, label, _RULE)


def _identifier(value: str, label: str, resource_uri: str) -> str:
    if not _IDENTIFIER.fullmatch(value):
        raise _fail(
            "security.invalid-entitlement-table",
            f"{label} {value!r} is not a plain identifier",
            resource_uri,
        )
    return value


def _normalize_target(fact: EntitlementTargetFact, table_uri: str) -> EntitlementTargetSpec:
    columns = tuple(sorted(set(_values(fact.columns))))
    if not columns:
        raise _fail(
            "security.invalid-target",
            "an entitlement target needs at least one targetColumn",
            table_uri,
        )
    for column in columns:
        if not _QUALIFIED.fullmatch(column):
            raise _fail(
                "security.invalid-target",
                f"targetColumn {column!r} must read Table.column",
                table_uri,
            )
    if len({column.split(".", 1)[0].casefold() for column in columns}) != 1:
        raise _fail(
            "security.invalid-target",
            f"the target columns {list(columns)!r} must all be on one table; "
            "declare one entitlementTarget per table",
            table_uri,
        )
    lookup_parts = (
        _values(fact.lookup_table),
        _values(fact.lookup_key_column),
        _values(fact.lookup_return_column),
    )
    condition_column = _values(fact.lookup_condition_column)
    condition_values = tuple(sorted(set(_values(fact.lookup_condition_values))))
    if not any(lookup_parts) and not condition_column and not condition_values:
        return EntitlementTargetSpec(columns=columns)
    if not all(len(part) == 1 for part in lookup_parts):
        raise _fail(
            "security.invalid-lookup",
            "a lookup needs exactly one lookupTable, lookupKeyColumn and lookupReturnColumn",
            table_uri,
        )
    if len(columns) != 1:
        raise _fail(
            "security.invalid-lookup",
            "a lookup target has exactly one targetColumn, matched against lookupReturnColumn",
            table_uri,
        )
    if bool(condition_column) != bool(condition_values) or len(condition_column) > 1:
        raise _fail(
            "security.invalid-lookup",
            "lookupConditionColumn and lookupConditionValue go together, with one column",
            table_uri,
        )
    table, key, returned = (part[0] for part in lookup_parts)
    for value, label in ((table, "lookupTable"), (key, "lookupKeyColumn")):
        if not _IDENTIFIER.fullmatch(value):
            raise _fail(
                "security.invalid-lookup", f"{label} {value!r} is not an identifier", table_uri
            )
    if not _IDENTIFIER.fullmatch(returned):
        raise _fail(
            "security.invalid-lookup",
            f"lookupReturnColumn {returned!r} is not an identifier",
            table_uri,
        )
    return EntitlementTargetSpec(
        columns=columns,
        lookup=EntitlementLookupSpec(
            table=table,
            key_column=key,
            return_column=returned,
            condition_column=condition_column[0] if condition_column else "",
            condition_values=condition_values,
        ),
    )


def _normalize_table(fact: EntitlementTableFact) -> EntitlementTableSpec:
    uri = fact.resource_uri
    code = "security.invalid-entitlement-table"
    schema = _identifier(_one(fact.schema, "entitlementSchema", uri, code), "schema", uri)
    name = _identifier(_one(fact.table_name, "entitlementTableName", uri, code), "table", uri)
    user = _identifier(
        _one(fact.user_column, "entitlementUserColumn", uri, code), "user column", uri
    )
    key = _identifier(_one(fact.key_column, "entitlementKeyColumn", uri, code), "key column", uri)
    if user.casefold() == key.casefold():
        raise _fail(code, "the user column and the key column must differ", uri)
    raw_type = _values(fact.key_type)
    if len(raw_type) > 1:
        raise _fail(code, f"entitlementKeyType has several values {list(raw_type)!r}", uri)
    try:
        key_type = EntitlementKeyType(raw_type[0]) if raw_type else EntitlementKeyType.STRING
    except ValueError:
        raise _fail(
            code,
            f"entitlementKeyType {raw_type[0]!r} is not one of: string, integer",
            uri,
        ) from None
    if not fact.targets:
        raise _fail(
            "security.entitlement-target-missing",
            f"entitlement table {schema}.{name} declares no entitlementTarget",
            uri,
        )
    targets = tuple(_normalize_target(item, uri) for item in fact.targets)
    target_tables = [item.columns[0].split(".", 1)[0].casefold() for item in targets]
    if len(set(target_tables)) != len(target_tables):
        raise _fail(
            "security.invalid-target",
            f"entitlement table {schema}.{name} targets one table twice; "
            "list every column of a table in one entitlementTarget",
            uri,
        )
    return EntitlementTableSpec(
        resource_uri=uri,
        schema=schema,
        table_name=name,
        user_column=user,
        key_column=key,
        key_type=key_type,
        targets=targets,
    )


def _identity(fact: SecurityFact, *, dynamic: bool) -> IdentityExpression | None:
    values = _values(fact.identity_expression)
    if not dynamic:
        if values:
            raise _fail(
                "security.entitlement-table-missing",
                "identityExpression is set but the policy declares no entitlementTable, "
                "so no dynamic filter would be generated",
                fact.resource_uri,
            )
        return None
    if not values:
        raise _fail(
            "security.identity-expression-missing",
            "a policy with entitlement tables needs identityExpression "
            "(upn, objectId or upnOrObjectId)",
            fact.resource_uri,
        )
    if len(values) > 1:
        raise _fail(
            "security.identity-expression-unknown",
            f"identityExpression has several values {list(values)!r}",
            fact.resource_uri,
        )
    try:
        return IdentityExpression(values[0])
    except ValueError:
        raise _fail(
            "security.identity-expression-unknown",
            f"identityExpression {values[0]!r} is not one of: upn, objectId, upnOrObjectId",
            fact.resource_uri,
        ) from None


def normalize_security(fact: SecurityFact) -> SecurityPolicySpec:
    fail_closed = _bool(
        fact.fail_closed,
        "security fail-closed flag",
        _RULE,
    )
    if not fail_closed.value:
        raise PolicyNormalizationError(
            "security.not-fail-closed",
            "RLS/OLS security policy must set failClosed true",
            rule_id=_RULE,
            resource_uri=fact.resource_uri,
        )
    dynamic = bool(fact.entitlement_tables)
    identity = _identity(fact, dynamic=dynamic)
    tables = tuple(_normalize_table(item) for item in fact.entitlement_tables)
    locations = [f"{item.schema}.{item.table_name}".casefold() for item in tables]
    if len(set(locations)) != len(locations):
        raise _fail(
            "security.duplicate-entitlement-table",
            "the same warehouse entitlement table is declared twice",
            fact.resource_uri,
        )
    wildcard_values = _values(fact.wildcard)
    if len(wildcard_values) > 1:
        raise _fail(
            "security.invalid-wildcard",
            f"entitlementWildcard has several values {list(wildcard_values)!r}",
            fact.resource_uri,
        )
    result = SecurityPolicySpec(
        resource_uri=fact.resource_uri,
        entitlement_source=_optional_text(
            fact.entitlement_source, "security entitlement source", dynamic=dynamic
        ),
        identity_mapping=_optional_text(
            fact.identity_mapping, "security identity mapping", dynamic=dynamic
        ),
        role_policies=_texts(
            fact.role_policies,
            "security role policies",
            _RULE,
        ),
        filter_direction=_optional_text(
            fact.filter_direction, "security filter direction", dynamic=dynamic
        ),
        bindings=_texts(
            fact.bindings if _values(fact.bindings) or not dynamic else None,
            "security bindings",
            _RULE,
            required=not dynamic,
        ),
        positive_tests=_texts(
            fact.positive_tests,
            "positive security tests",
            _RULE,
        ),
        negative_tests=_texts(
            fact.negative_tests,
            "negative security tests",
            _RULE,
        ),
        test_evidence=_texts(
            fact.test_evidence,
            "security test evidence",
            _RULE,
        ),
        fail_closed=fail_closed,
        identity_expression=identity,
        wildcard=wildcard_values[0] if wildcard_values else "*",
        entitlement_tables=tables,
        protected_tables=tuple(sorted(set(_values(fact.protected_tables)))),
        public_tables=_public_tables(fact),
    )
    if not result.test_evidence.value:
        raise PolicyNormalizationError(
            "security.test-evidence-missing",
            "security policy requires positive/negative test evidence",
            rule_id=_RULE,
            resource_uri=fact.resource_uri,
        )
    return result


def check_security_linked(linked: SecurityFact | None, policies: tuple) -> None:
    """Refuse a dynamic policy that no domain ontology links (DD-263).

    A policy only applies through ``kairos-ext:securityPolicy`` on the ontology. An
    unlinked placeholder renders nothing and stays tolerated (pre-DD-263 behaviour), but
    an unlinked policy with entitlement tables means the author expects row filtering
    that would silently never be generated.
    """
    if linked is not None:
        return
    for policy in policies:
        if isinstance(policy, SecurityFact) and policy.entitlement_tables:
            raise _fail(
                "security.unlinked-policy",
                "this security policy declares entitlement tables but no ontology links it "
                "with kairos-ext:securityPolicy, so no role would be generated",
                policy.resource_uri,
            )
