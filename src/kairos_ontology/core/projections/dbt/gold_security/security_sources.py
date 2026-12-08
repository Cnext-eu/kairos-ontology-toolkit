# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""The dbt source catalog for a product's entitlement tables (DD-263).

The semantic model reads the entitlement tables straight from the warehouse, so dbt never
builds them. Declaring them as a source still matters: the dataplatform rebinds it to the
physical schema in its own ``_sources.yml`` (``validate-source-bindings`` checks that), and
dbt runs the tests below before the model is refreshed, so an empty key or a missing table
fails the build instead of every user's report, and a filtered column whose values differ
only by case is reported (``kairos_case_collision``, shipped in the macro pack).

Logical only, like the Silver catalogs: the dataplatform owns database and schema; the
authored schema rides along in ``meta`` so whoever binds it can see what the hub expects.
"""

from __future__ import annotations

import re

import yaml

from ..gold_specs import (
    GoldEntitlementTableSpec,
    GoldGrantDimensionSpec,
    GoldGrantTableSpec,
    GoldSecuritySpec,
    GoldTableSpec,
)
from ..policy_specs import GoldTableRole


def entitlement_source_name(product_name: str) -> str:
    """``<product>_entitlements``, safe as a dbt source name."""
    return re.sub(r"[^a-z0-9_]", "_", product_name.lower()) + "_entitlements"


#: Where the product step writes every product's entitlement catalog: one folder for all
#: products, so a declared product's name never becomes a Gold domain folder.
ENTITLEMENT_SOURCES_DIR = "models/gold/security"


def entitlement_sources_path(product_name: str) -> str:
    return f"{ENTITLEMENT_SOURCES_DIR}/_{product_name}_entitlements__sources.yml"


def _wildcard_where(item: GoldEntitlementTableSpec) -> str:
    if item.key_tmdl_type == "string":
        return f"{item.key_column} <> '{item.wildcard.replace(chr(39), chr(39) * 2)}'"
    return f"{item.key_column} <> {item.wildcard}"


def _key_relationships(
    item: GoldEntitlementTableSpec,
    tables: tuple[GoldTableSpec, ...],
) -> list[dict]:
    """A warn-level ``relationships`` test from the granted key to each dimension it filters.

    Only a direct, single-column target on a dimension: there every granted key should be
    a row of the dimension, and one that is not is a typo or a deleted party. A fact or
    bridge target is skipped -- a customer with no jobs yet is a valid grant -- and so is
    a lookup, whose key lives in a bridge for the same reason. The wildcard is excluded.
    """
    roles = {table.name: table.role for table in tables}
    tests = []
    for target in item.targets:
        if (
            target.lookup is not None
            or len(target.columns) != 1
            or roles.get(target.table_name) is not GoldTableRole.DIMENSION
        ):
            continue
        config: dict = {"severity": "warn"}
        if item.wildcard:
            config["where"] = _wildcard_where(item)
        tests.append(
            {
                "relationships": {
                    "arguments": {
                        "to": f"ref('{target.table_name}')",
                        "field": target.columns[0],
                    },
                    "config": config,
                }
            }
        )
    return tests


def _case_collisions(item: GoldEntitlementTableSpec, seen: set[tuple[str, str]]) -> list[dict]:
    """A warn-level ``kairos_case_collision`` test per column the filter compares (#1181).

    Power BI compares text case-insensitively, so values of a filtered column that differ
    only by case are one key to the row filter: a grant ``BE`` also shows the rows with
    ``be``. The test returns each value spelled more than one way. It covers a direct
    target's columns and a lookup's key column, of a text key only (an integer cannot
    collide), and each column once per product: *seen* is shared across the product's
    entitlement tables. A uniqueness test would be wrong here: a target need not be a key.
    """
    if item.key_tmdl_type != "string":
        return []
    columns: list[tuple[str, str]] = []
    for target in item.targets:
        if target.lookup is not None:
            columns.append((target.lookup.table_name, target.lookup.key_column))
        else:
            columns.extend((target.table_name, column) for column in target.columns)
    tests = []
    for table, column in columns:
        if (table, column) in seen:
            continue
        seen.add((table, column))
        tests.append(
            {
                "kairos_case_collision": {
                    "arguments": {"to": f"ref('{table}')", "field": column},
                    "config": {"severity": "warn"},
                }
            }
        )
    return tests


_WARN = {"config": {"severity": "warn"}}


def _dimension_tests(
    dimension: GoldGrantDimensionSpec,
    roles: dict[str, GoldTableRole],
    seen: set[tuple[str, str]],
) -> list:
    """The warn-level tests of one grant dimension column (DD-265).

    Only the wildcard means "any", so a null or blank value is a loader mistake. The row
    filter already ignores such a grant, so these warn: the build reports the rows, and
    a grant that grants nothing does not stop a deploy. The others are the tests of an
    entitlement key: a value no row of a dimension has, and compared values that differ
    only by case (#1181).
    """
    tests: list = [{"not_null": dict(_WARN)}]
    if dimension.tmdl_type == "string":
        tests.append({"kairos_not_blank": dict(_WARN)})
        literal = "'" + dimension.wildcard.replace("'", "''") + "'"
    else:
        literal = dimension.wildcard
    # Per Gold table the dimension is matched on. With a lookup the value is compared with
    # the lookup's key column, and a value with no lookup row yet is a valid grant, as for
    # an entitlement table.
    compared: list[tuple[str, str]] = []
    for target in dimension.targets:
        if target.lookup is not None:
            compared.append((target.lookup.table_name, target.lookup.key_column))
            continue
        compared.extend((target.table_name, column) for column in target.columns)
        if len(target.columns) == 1 and roles.get(target.table_name) is GoldTableRole.DIMENSION:
            tests.append(
                {
                    "relationships": {
                        "arguments": {
                            "to": f"ref('{target.table_name}')",
                            "field": target.columns[0],
                        },
                        "config": {
                            "severity": "warn",
                            "where": f"{dimension.column} <> {literal}",
                        },
                    }
                }
            )
    if dimension.tmdl_type == "string":
        for table, column in compared:
            if (table, column) in seen:
                continue
            seen.add((table, column))
            tests.append(
                {
                    "kairos_case_collision": {
                        "arguments": {"to": f"ref('{table}')", "field": column},
                        "config": {"severity": "warn"},
                    }
                }
            )
    return tests


def _grant_source(
    product_name: str,
    grant: GoldGrantTableSpec,
    security: GoldSecuritySpec,
    roles: dict[str, GoldTableRole],
    seen: set[tuple[str, str]],
) -> dict:
    return {
        "name": grant.table_name,
        "description": (
            f"Grant table read by the {product_name} semantic model's row-level security: "
            "one row per grant, one column per dimension. A row is visible when any of "
            "the user's grants matches it on every dimension; only a dimension's wildcard "
            "means any value, and a blank grants nothing. Loaded by the dataplatform."
        ),
        "meta": {
            "kairos_entitlement_schema": grant.schema,
            "kairos_security_policy": security.resource_uri,
        },
        "columns": [
            {
                "name": grant.user_column,
                "description": "The user identity the role compares with "
                f"{security.identity_expression or 'the identity expression'}.",
                "tests": ["not_null"],
            },
            *(
                [
                    {
                        "name": grant.grant_id_column,
                        "description": "Identifies the grant among the user's grants.",
                        "tests": ["not_null"],
                    }
                ]
                if grant.grant_id_column
                else []
            ),
            *(
                {
                    "name": dimension.column,
                    "description": (
                        f"Dimension of the grant; {dimension.wildcard!r} means any value."
                    ),
                    "tests": _dimension_tests(dimension, roles, seen),
                }
                for dimension in grant.dimensions
            ),
        ],
        "tests": [
            {
                "dbt_utils.unique_combination_of_columns": {
                    # Without a grant id, the same grant loaded twice is a duplicate row.
                    "arguments": {
                        "combination_of_columns": [
                            grant.user_column,
                            *(
                                [grant.grant_id_column]
                                if grant.grant_id_column
                                else [item.column for item in grant.dimensions]
                            ),
                        ]
                    },
                    "config": {"severity": "warn"},
                }
            }
        ],
    }


def entitlement_sources_yaml(
    product_name: str,
    security: GoldSecuritySpec | None,
    gold_tables: tuple[GoldTableSpec, ...] = (),
) -> str | None:
    """The catalog, or None when the product has no entitlement or grant tables."""
    if security is None or not (security.entitlement_tables or security.grant_tables):
        return None
    seen: set[tuple[str, str]] = set()
    tables = []
    for item in sorted(security.entitlement_tables, key=lambda entry: entry.table_name):
        tables.append(
            {
                "name": item.table_name,
                "description": (
                    f"Entitlement table read by the {product_name} semantic model's "
                    "row-level security: one row per user and granted key"
                    + (f" ({item.wildcard!r} grants all)" if item.wildcard else "")
                    + ". Loaded by the dataplatform."
                ),
                "meta": {
                    "kairos_entitlement_schema": item.schema,
                    "kairos_security_policy": security.resource_uri,
                },
                "columns": [
                    {
                        "name": item.user_column,
                        "description": "The user identity the role compares with "
                        f"{security.identity_expression or 'the identity expression'}.",
                        "tests": ["not_null"],
                    },
                    {
                        "name": item.key_column,
                        "description": "The business key granted to the user.",
                        "tests": [
                            "not_null",
                            *_key_relationships(item, gold_tables),
                            *_case_collisions(item, seen),
                        ],
                    },
                ],
                "tests": [
                    {
                        "dbt_utils.unique_combination_of_columns": {
                            "arguments": {
                                "combination_of_columns": [item.user_column, item.key_column]
                            },
                            "config": {"severity": "warn"},
                        }
                    }
                ],
            }
        )
    roles = {table.name: table.role for table in gold_tables}
    tables.extend(
        _grant_source(product_name, grant, security, roles, seen)
        for grant in sorted(security.grant_tables, key=lambda entry: entry.table_name)
    )
    document = {
        "version": 2,
        "sources": [
            {
                "name": entitlement_source_name(product_name),
                "description": (
                    f"Entitlement tables of the {product_name} Gold product (DD-263). "
                    "Rebind to the physical schema in the dataplatform's _sources.yml."
                ),
                "tables": tables,
            }
        ],
    }
    header = (
        "# Physical database/schema binding is defined in the dataplatform repo's "
        "_sources.yml.\n"
        "# This source declaration provides logical table references and tests.\n"
    )
    return header + yaml.safe_dump(document, sort_keys=False, allow_unicode=True)
