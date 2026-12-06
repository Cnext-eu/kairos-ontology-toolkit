# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Normalize a bound security fact into an effective, fail-closed security policy (DD-263).

Every policy generates its row filters from entitlement tables, so it needs at least one
``entitlementTable`` and an ``identityExpression``. The DD-113 placeholder terms
(``entitlementSource``, ``identityMapping``, ``filterDirection``, ``securityBinding``)
are refused with ``security.retired-term``.
"""

from __future__ import annotations

import re

from ..policy_common import PolicyNormalizationError, _bool, _texts
from ..policy_specs import (
    AuthoredValuesFact,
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

_RULE = "DD-263-security"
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
    return PolicyNormalizationError(code, message, rule_id=_RULE, resource_uri=resource_uri)


def _values(fact: AuthoredValuesFact | None) -> tuple[str, ...]:
    if fact is None:
        return ()
    return tuple(value.strip() for value in fact.values if value.strip())


def _one(fact: AuthoredValuesFact | None, label: str, resource_uri: str, code: str) -> str:
    values = _values(fact)
    if len(values) != 1:
        raise _fail(code, f"{label} needs exactly one value, found {list(values)!r}", resource_uri)
    return values[0]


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


def _identity(fact: SecurityFact) -> IdentityExpression:
    values = _values(fact.identity_expression)
    if not values:
        raise _fail(
            "security.identity-expression-missing",
            "a security policy needs identityExpression (upn, objectId or upnOrObjectId)",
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


def _refuse_retired(fact: SecurityFact) -> None:
    """The DD-113 placeholder terms: refused, so a hub that still has them is told how."""
    if not fact.retired_terms:
        return
    raise _fail(
        "security.retired-term",
        (
            f"{', '.join(fact.retired_terms)} belong to the retired placeholder policy and "
            "are no longer read. Remove them; a policy filters rows from entitlement tables "
            "(entitlementTable, identityExpression). To keep a column from a role, exclude "
            "it from Gold (goldExcludeColumn) or publish it in a separate product"
        ),
        fact.resource_uri,
    )


def normalize_security(fact: SecurityFact) -> SecurityPolicySpec:
    _refuse_retired(fact)
    fail_closed = _bool(fact.fail_closed, "security fail-closed flag", _RULE)
    if not fail_closed.value:
        raise _fail(
            "security.not-fail-closed",
            "a security policy must set failClosed true",
            fact.resource_uri,
        )
    if not fact.entitlement_tables:
        raise _fail(
            "security.entitlement-table-missing",
            (
                "a security policy declares no entitlementTable, so no row filter would be "
                "generated; add one, or record why the product needs no security "
                "(securityNotRequired)"
            ),
            fact.resource_uri,
        )
    identity = _identity(fact)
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
        role_policies=_texts(fact.role_policies, "security role policies", _RULE),
        positive_tests=_texts(fact.positive_tests, "positive security tests", _RULE),
        negative_tests=_texts(fact.negative_tests, "negative security tests", _RULE),
        test_evidence=_texts(fact.test_evidence, "security test evidence", _RULE),
        fail_closed=fail_closed,
        identity_expression=identity,
        entitlement_tables=tables,
        wildcard=wildcard_values[0] if wildcard_values else "*",
        protected_tables=tuple(sorted(set(_values(fact.protected_tables)))),
        public_tables=_public_tables(fact),
    )
    if not result.test_evidence.value:
        raise _fail(
            "security.test-evidence-missing",
            "security policy requires positive/negative test evidence",
            fact.resource_uri,
        )
    return result


def check_security_placement(misplaced: tuple[str, ...], ontology_uri: str) -> None:
    """Refuse security authored in ``<domain>-gold-ext.ttl`` (DD-263).

    Security is read only from ``<domain>-security-ext.ttl``. A policy left in the Gold
    extension would otherwise be dropped without a word, and the product would ship with
    no row filter.
    """
    if not misplaced:
        return
    raise _fail(
        "security.policy-in-gold-extension",
        (
            f"the Gold extension authors security ({', '.join(misplaced)}), which is read "
            "only from <domain>-security-ext.ttl. Move the policy, its links and any "
            "securityNotRequired there"
        ),
        ontology_uri,
    )


def check_security_linked(linked: SecurityFact | None, policies: tuple) -> None:
    """Refuse a policy that no domain ontology links (DD-263).

    A policy only applies through ``kairos-ext:securityPolicy`` on the ontology; an
    unlinked one means the author expects row filtering that would never be generated.
    """
    if linked is not None:
        return
    for policy in policies:
        if isinstance(policy, SecurityFact):
            raise _fail(
                "security.unlinked-policy",
                "this security policy is not linked from the ontology with "
                "kairos-ext:securityPolicy, so no role would be generated",
                policy.resource_uri,
            )
