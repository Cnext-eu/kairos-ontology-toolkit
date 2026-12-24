# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Normalize bound security facts into one fail-closed policy per data product (DD-263).

A policy in ``model/security/`` names its product with ``securesProduct`` and generates
its row filters from grant tables (DD-265), so it needs at least one ``grantTable`` and
an ``identityExpression``. Three families of terms are refused with
``security.retired-term``: the DD-113 placeholder terms (``entitlementSource``,
``identityMapping``, ``filterDirection``, ``securityBinding``), the old domain links
(``securityPolicy``, ``securityNotRequired``), and the entitlement-table terms of DD-263,
which grant tables replaced.

:func:`normalize_product_policies` normalizes every policy of the hub and keeps going
after a failure, so each policy's authoring error is reported, not only the first.
"""

from __future__ import annotations

import re

from dataclasses import dataclass

from ..policy_common import PolicyNormalizationError
from ..policy_specs import (
    AuthoredValuesFact,
    GrantColumnType,
    GrantLookupSpec,
    GrantTargetFact,
    GrantTargetSpec,
    GrantDimensionFact,
    GrantDimensionSpec,
    GrantTableFact,
    GrantTableSpec,
    IdentityExpression,
    SecurityFact,
    SecurityPolicySpec,
)

_RULE = "DD-263-security"
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_QUALIFIED = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*$")


def _table_reasons(
    values: tuple[str, ...], term: str, code: str, why: str, uri: str
) -> tuple[tuple[str, str], ...]:
    """``"<table>: <reason>"`` values of *term*, sorted; the reason is not optional."""
    result: dict[str, str] = {}
    for value in values:
        table, separator, reason = value.partition(":")
        table, reason = table.strip(), reason.strip()
        if not separator or not _IDENTIFIER.fullmatch(table) or not reason:
            raise _fail(code, f'{term} {value!r} must read "<table>: <reason>": {why}', uri)
        if table.casefold() in {name.casefold() for name in result}:
            raise _fail(code, f"{term} names {table!r} twice", uri)
        result[table] = reason
    return tuple(sorted(result.items()))


def _public_tables(fact: SecurityFact) -> tuple[tuple[str, str], ...]:
    """``securityPublicTable "<table>: <reason>"``; the reason is not optional."""
    return _table_reasons(
        _values(fact.public_tables),
        "securityPublicTable",
        "security.invalid-public-table",
        "say why every user of the policy may see all of its rows",
        fact.resource_uri,
    )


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


def _identifier(
    value: str,
    label: str,
    resource_uri: str,
    code: str = "security.invalid-grant-table",
) -> str:
    if not _IDENTIFIER.fullmatch(value):
        raise _fail(code, f"{label} {value!r} is not a plain identifier", resource_uri)
    return value


def _key_type(
    fact: AuthoredValuesFact | None,
    uri: str,
    code: str,
    term: str = "grantColumnType",
) -> GrantColumnType:
    raw_type = _values(fact)
    if len(raw_type) > 1:
        raise _fail(code, f"{term} has several values {list(raw_type)!r}", uri)
    try:
        return GrantColumnType(raw_type[0]) if raw_type else GrantColumnType.STRING
    except ValueError:
        raise _fail(
            code,
            f"{term} {raw_type[0]!r} is not one of: string, integer",
            uri,
        ) from None


def _normalize_target(fact: GrantTargetFact, table_uri: str) -> GrantTargetSpec:
    columns = tuple(sorted(set(_values(fact.columns))))
    if not columns:
        raise _fail(
            "security.invalid-target",
            "a grant dimension needs at least one targetColumn",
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
            "declare one grantTarget per table",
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
        return GrantTargetSpec(columns=columns)
    if not all(len(part) == 1 for part in lookup_parts):
        raise _fail(
            "security.invalid-lookup",
            "a lookup needs exactly one lookupTable, lookupKeyColumn and lookupReturnColumn",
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
    return GrantTargetSpec(
        columns=columns,
        lookup=GrantLookupSpec(
            table=table,
            key_column=key,
            return_column=returned,
            condition_column=condition_column[0] if condition_column else "",
            condition_values=condition_values,
        ),
    )


def _normalize_grant_table(fact: GrantTableFact, policy_wildcard: str) -> GrantTableSpec:
    """One row per grant, one column per dimension (DD-265).

    With several dimensions each needs a wildcard: a dimension that can never be "any"
    would force every grant to name a value for it, which is never what a grant table
    means. A list (one dimension) may have none; an integer list has one only when it
    declares it.
    """
    uri = fact.resource_uri
    code = "security.invalid-grant-table"
    schema = _identifier(_one(fact.schema, "grantSchema", uri, code), "schema", uri, code)
    name = _identifier(_one(fact.table_name, "grantTableName", uri, code), "table", uri, code)
    user = _identifier(
        _one(fact.user_column, "grantUserColumn", uri, code), "user column", uri, code
    )
    # A plain list (one user, one value per row) has no grant id; it is only ever used by
    # the uniqueness test of the source.
    grant_id = ""
    if _values(fact.grant_id_column):
        grant_id = _identifier(
            _one(fact.grant_id_column, "grantIdColumn", uri, code), "grant id column", uri, code
        )
    if not fact.dimensions:
        raise _fail(
            "security.grant-dimension-missing",
            f"grant table {schema}.{name} declares no grantDimension",
            uri,
        )
    taken = {user.casefold()}
    if grant_id:
        if grant_id.casefold() in taken:
            raise _fail(code, "the user column and the grant id column must differ", uri)
        taken.add(grant_id.casefold())
    dimensions: list[GrantDimensionSpec] = []
    for item in fact.dimensions:
        column = _identifier(
            _one(item.key_column, "a grantDimension's grantColumn", uri, code),
            "dimension column",
            uri,
            code,
        )
        if column.casefold() in taken:
            raise _fail(
                code,
                f"grant table {schema}.{name} uses column {column!r} twice; a dimension "
                "column is neither the user column, the grant id nor another dimension",
                uri,
            )
        taken.add(column.casefold())
        key_type = _key_type(item.key_type, uri, code, "grantColumnType")
        wildcard = _table_wildcard(item, key_type, policy_wildcard, uri, "grantWildcard")
        if not wildcard and len(fact.dimensions) > 1:
            # A list may do without one: it then simply has no "every value". A grant
            # with several conditions must be able to leave each of them open.
            raise _fail(
                "security.grant-wildcard-missing",
                (
                    f"dimension {column!r} of grant table {schema}.{name} is an integer "
                    'and has no wildcard, so no grant could leave it open; declare an integer '
                    'grantWildcard on the dimension, such as "-1"'
                ),
                uri,
            )
        targets = _dimension_targets(item, column, f"{schema}.{name}", uri)
        if any(target.lookup is not None for target in targets) and len(fact.dimensions) > 1:
            # A list (one dimension) looks its values up once, as a set. A grant with
            # several conditions is tested row by row, where a lookup would run for every
            # row and every grant; that form is not generated (DD-265).
            raise _fail(
                "security.grant-lookup-with-other-dimensions",
                (
                    f"dimension {column!r} of grant table {schema}.{name} uses a lookup, and "
                    "the table has other dimensions. A grant with several conditions is "
                    "matched on one row of its target table, so each condition must be a "
                    "column of that table. Bring the value onto the table in Gold; or, if "
                    "it must stay a lookup, give it a grant table of its own with this one "
                    "dimension (the two tables are then ANDed, which no longer keeps this "
                    "value together with the others)"
                ),
                uri,
            )
        not_applicable = _table_reasons(
            _values(item.not_applicable),
            f"grantNotApplicable of dimension {column!r}",
            "security.invalid-grant-not-applicable",
            "say why the grant is not matched on this dimension there",
            uri,
        )
        dimensions.append(
            GrantDimensionSpec(
                column=column,
                key_type=key_type,
                wildcard=wildcard,
                targets=targets,
                not_applicable=not_applicable,
            )
        )
    condition = ""
    if _values(fact.condition_column):
        condition = _identifier(
            _one(fact.condition_column, "grantConditionColumn", uri, code),
            "condition column",
            uri,
            code,
        )
        if condition.casefold() in taken:
            raise _fail(
                code,
                f"grant table {schema}.{name} uses column {condition!r} twice; the "
                "condition column is neither the user column, the grant id nor a dimension",
                uri,
            )
    return GrantTableSpec(
        resource_uri=uri,
        schema=schema,
        table_name=name,
        user_column=user,
        grant_id_column=grant_id,
        dimensions=tuple(sorted(dimensions, key=lambda item: item.column.casefold())),
        condition_column=condition,
    )


def _condition_values(fact: SecurityFact, grants: tuple[GrantTableSpec, ...]) -> tuple[str, ...]:
    """The policy's ``grantConditionValue``, checked against its grant tables (DD-274).

    The column is a fact about the table and the value one about the product, so a
    shared grant table keeps one declaration. A column without a value is refused and
    never read whole: the product would take every other product's grants.
    """
    # The comparison ignores case, so two spellings of a value are one value.
    spellings = {item.casefold(): item for item in sorted(_values(fact.condition_values))}
    values = tuple(spellings[key] for key in sorted(spellings))
    scoped = [f"{item.schema}.{item.table_name}" for item in grants if item.condition_column]
    if scoped and not values:
        raise _fail(
            "security.invalid-grant-condition",
            (
                f"grant table {', '.join(scoped)} has a grantConditionColumn, but the policy "
                "declares no grantConditionValue, so it cannot tell which rows are for this "
                'data product. Add kairos-ext:grantConditionValue "<value>" to the policy'
            ),
            fact.resource_uri,
        )
    if values and not scoped:
        raise _fail(
            "security.invalid-grant-condition",
            (
                f"the policy declares grantConditionValue {list(values)!r}, but none of its "
                "grant tables has a grantConditionColumn to compare it with. Declare the "
                "column on each grant table whose rows name their data product, or remove "
                "the value"
            ),
            fact.resource_uri,
        )
    return values


def _dimension_targets(
    fact: GrantDimensionFact, column: str, table: str, uri: str
) -> tuple[GrantTargetSpec, ...]:
    """What a dimension is matched with: one target per Gold table the grant table filters.

    The usual case is one table, written on the dimension itself (``targetColumn``). A
    grant table that filters several tables gives each dimension one ``grantTarget`` per
    table instead.
    """
    direct = fact.target
    written = any(
        _values(part)
        for part in (
            direct.columns,
            direct.lookup_table,
            direct.lookup_key_column,
            direct.lookup_return_column,
            direct.lookup_condition_column,
            direct.lookup_condition_values,
        )
    )
    if fact.targets and written:
        raise _fail(
            "security.invalid-grant-table",
            (
                f"dimension {column!r} of grant table {table} has a targetColumn of its own "
                "and grantTarget nodes; write the target on the dimension (one Gold table) "
                "or as one grantTarget per table, not both"
            ),
            uri,
        )
    targets = tuple(_normalize_target(item, uri) for item in fact.targets or (direct,))
    tables = [item.columns[0].split(".", 1)[0].casefold() for item in targets]
    if len(set(tables)) != len(tables):
        raise _fail(
            "security.invalid-target",
            f"dimension {column!r} of grant table {table} targets one table twice; "
            "list every column of a table in one grantTarget",
            uri,
        )
    return tuple(sorted(targets, key=lambda item: item.columns))


def _table_wildcard(
    fact: GrantDimensionFact,
    key_type: GrantColumnType,
    policy_wildcard: str,
    uri: str,
    term: str = "grantWildcard",
) -> str:
    """The dimension's own wildcard, else the policy's for text; an integer dimension has
    none unless it declares an integer one."""
    own = _values(fact.wildcard)
    if len(own) > 1:
        raise _fail(
            "security.invalid-wildcard",
            f"{term} has several values {list(own)!r}",
            uri,
        )
    if key_type is GrantColumnType.INTEGER:
        if not own:
            return ""
        if not re.fullmatch(r"-?[0-9]+", own[0]):
            raise _fail(
                "security.invalid-wildcard",
                f"{term} {own[0]!r} on an integer key must be an integer, such as -1",
                uri,
            )
        return own[0]
    return own[0] if own else policy_wildcard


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
    """Terms that are no longer read: refused, so a hub that still has them is told how."""
    if fact.retired_terms:
        raise _fail(
            "security.retired-term",
            (
                f"{', '.join(fact.retired_terms)} belong to the retired placeholder policy "
                "and are no longer read. Remove them; a policy filters rows from grant "
                "tables (grantTable, identityExpression). To keep a column from a role, "
                "exclude it from Gold (goldExcludeColumn) or publish it in a separate product"
            ),
            fact.resource_uri,
        )
    if fact.retired_entitlement_terms:
        raise _fail(
            "security.retired-term",
            (
                f"{', '.join(fact.retired_entitlement_terms)} are entitlement-table terms; "
                "grant tables replaced them (DD-265). An entitlement table is a grant table "
                "with one dimension: declare it as kairos-ext:GrantTable with grantSchema, "
                "grantTableName, grantUserColumn and one grantDimension [ grantColumn "
                '"<the key column>" ; targetColumn "<Table.column>" ], move a lookup onto '
                "that dimension, give one grantTarget per table when it filters several, "
                "and link it from the policy with grantTable. entitlementKeyType becomes "
                "grantColumnType and entitlementWildcard becomes grantWildcard. Put "
                "dimensions that go together (company with mode) in one grant table"
            ),
            fact.resource_uri,
        )


def _product(fact: SecurityFact) -> str:
    values = _values(fact.products)
    if not values:
        raise _fail(
            "security.policy-without-product",
            'a security policy must name its data product: kairos-ext:securesProduct "<product>"',
            fact.resource_uri,
        )
    if len(values) > 1:
        raise _fail(
            "security.policy-without-product",
            (
                f"a security policy secures one data product, not {list(values)!r}; declare "
                "one policy per product (they can share grant tables)"
            ),
            fact.resource_uri,
        )
    return values[0]


def _role(fact: SecurityFact) -> str:
    values = _values(fact.role_policies)
    if len(values) > 1:
        raise _fail(
            "security.several-roles",
            (
                f"rolePolicy names {list(values)!r}; a policy generates one role. Power BI "
                "unions a user's roles, so every role must carry every filter and a second "
                "role could never differ. Assign several groups to the one role instead"
            ),
            fact.resource_uri,
        )
    if values and not _IDENTIFIER.fullmatch(values[0].replace(" ", "_")):
        raise _fail(
            "security.invalid-role",
            f"rolePolicy {values[0]!r} is not a valid name",
            fact.resource_uri,
        )
    return values[0] if values else "Reader"


def check_security_placement(misplaced: tuple[str, ...], ontology_uri: str) -> None:
    """Refuse security authored in a domain file (DD-263).

    Security is read only from ``model/security/``. A policy left in
    ``<domain>-gold-ext.ttl`` or the retired ``<domain>-security-ext.ttl`` would otherwise
    be dropped without a word, and the product would ship with no row filter.
    """
    if not misplaced:
        return
    raise _fail(
        "security.policy-in-domain-extension",
        (
            f"security is authored in a domain file ({', '.join(misplaced)}), but it is "
            "read only from model/security/*.ttl, one policy per data product named with "
            'kairos-ext:securesProduct "<product>". Move the policy there; a product that '
            "needs no security is waived in kairos.yaml"
        ),
        ontology_uri,
    )


def _fail_closed(fact: SecurityFact) -> None:
    values = {value.casefold() for value in _values(fact.fail_closed)}
    if values - {"true", "1"}:
        raise _fail(
            "security.not-fail-closed",
            "failClosed is optional and can only be true: a generated policy always fails closed",
            fact.resource_uri,
        )


def normalize_security(fact: SecurityFact) -> SecurityPolicySpec:
    _refuse_retired(fact)
    product = _product(fact)
    _fail_closed(fact)
    if not fact.grant_tables:
        raise _fail(
            "security.grant-table-missing",
            (
                "a security policy declares no grantTable, so no row filter would be "
                "generated; add one, or waive the product in kairos.yaml "
                "(gold.products[].security: {required: false, reason: ...})"
            ),
            fact.resource_uri,
        )
    identity = _identity(fact)
    wildcard_values = _values(fact.wildcard)
    if len(wildcard_values) > 1:
        raise _fail(
            "security.invalid-wildcard",
            f"grantWildcard has several values {list(wildcard_values)!r}",
            fact.resource_uri,
        )
    wildcard = wildcard_values[0] if wildcard_values else "*"
    grants = tuple(_normalize_grant_table(item, wildcard) for item in fact.grant_tables)
    locations = [f"{item.schema}.{item.table_name}".casefold() for item in grants]
    if len(set(locations)) != len(locations):
        raise _fail(
            "security.duplicate-grant-table",
            "the same warehouse grant table is declared twice",
            fact.resource_uri,
        )
    return SecurityPolicySpec(
        resource_uri=fact.resource_uri,
        product=product,
        role=_role(fact),
        identity_expression=identity,
        grant_tables=grants,
        positive_tests=_values(fact.positive_tests),
        negative_tests=_values(fact.negative_tests),
        test_evidence=_values(fact.test_evidence),
        source_path=fact.source_path,
        wildcard=wildcard,
        protected_tables=tuple(sorted(set(_values(fact.protected_tables)))),
        public_tables=_public_tables(fact),
        condition_values=_condition_values(fact, grants),
    )


@dataclass(frozen=True, slots=True)
class SecurityFinding:
    """A policy authoring error: its code, message, policy IRI and file."""

    code: str
    message: str
    resource_uri: str
    source_path: str
    #: The product the policy names, or empty when it names none (it then blocks all).
    product: str = ""


@dataclass(frozen=True, slots=True)
class ProductSecurity:
    """Every product's policy, and every authoring error, of one hub (DD-263)."""

    policies: dict[str, SecurityPolicySpec]
    findings: tuple[SecurityFinding, ...] = ()

    def findings_for(self, product: str) -> tuple[SecurityFinding, ...]:
        """The errors that block *product*: its own, and those of policies naming none."""
        return tuple(item for item in self.findings if item.product in ("", product))


def _named_product(fact: SecurityFact) -> str:
    values = _values(fact.products)
    return values[0] if len(values) == 1 else ""


def normalize_product_policies(
    facts: tuple[SecurityFact, ...],
    *,
    retired: tuple[tuple[str, str], ...] = (),
) -> ProductSecurity:
    """Normalize every policy; one per product. *retired* is ``(file, terms)`` per file
    that still uses a domain link (``securityPolicy``, ``securityNotRequired``)."""
    findings = [
        SecurityFinding(
            "security.retired-term",
            (
                f"{terms} no longer link security to a domain: a policy names its product "
                'with kairos-ext:securesProduct "<product>", and a product that needs no '
                "security is waived in kairos.yaml"
            ),
            "",
            path,
        )
        for path, terms in retired
    ]
    policies: dict[str, SecurityPolicySpec] = {}
    owners: dict[str, list[SecurityFact]] = {}
    for fact in facts:
        owners.setdefault(_named_product(fact), []).append(fact)
    for product, declared in sorted(owners.items()):
        if product and len(declared) > 1:
            names = ", ".join(sorted(item.resource_uri for item in declared))
            findings.extend(
                SecurityFinding(
                    "security.duplicate-product-policy",
                    (
                        f"Data product {product!r} has {len(declared)} security policies "
                        f"({names}); declare one"
                    ),
                    item.resource_uri,
                    item.source_path,
                    product,
                )
                for item in declared
            )
            continue
        for fact in declared:
            try:
                policies[product] = normalize_security(fact)
            except PolicyNormalizationError as exc:
                findings.append(
                    SecurityFinding(
                        exc.code,
                        str(exc).removeprefix(f"{exc.code}: "),
                        fact.resource_uri,
                        fact.source_path,
                        product,
                    )
                )
    return ProductSecurity(policies=dict(sorted(policies.items())), findings=tuple(findings))
