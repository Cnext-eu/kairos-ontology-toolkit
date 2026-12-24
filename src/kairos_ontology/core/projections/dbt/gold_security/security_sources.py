# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""The dbt source catalog for a product's grant tables (DD-263, DD-265).

The semantic model reads the grant tables straight from the warehouse, so dbt never
builds them. Declaring them as a source still matters: the dataplatform rebinds it to the
physical schema in its own ``_sources.yml`` (``validate-source-bindings`` checks that), and
dbt runs the tests below before the model is refreshed, so a missing table fails the build
instead of every user's report, a blank grant is reported, and a filtered column whose
values differ only by case is reported (``kairos_case_collision``, shipped in the macro
pack).

Logical only, like the Silver catalogs: the dataplatform owns database and schema; the
authored schema rides along in ``meta`` so whoever binds it can see what the hub expects.
"""

from __future__ import annotations

import re

import yaml

from ..gold_specs import (
    GoldGrantDimensionSpec,
    GoldGrantTableSpec,
    GoldSecuritySpec,
    GoldTableSpec,
)
from ..policy_specs import GoldTableRole


def grant_source_name(product_name: str) -> str:
    """``<product>_grants``, safe as a dbt source name."""
    return re.sub(r"[^a-z0-9_]", "_", product_name.lower()) + "_grants"


#: Where the product step writes every product's grant catalog: one folder for all
#: products, so a declared product's name never becomes a Gold domain folder.
GRANT_SOURCES_DIR = "models/gold/security"
_SUFFIX = "_grants__sources.yml"


def grant_sources_path(product_name: str) -> str:
    return f"{GRANT_SOURCES_DIR}/_{product_name}{_SUFFIX}"


def product_of(file_name: str) -> str | None:
    """The product a file in :data:`GRANT_SOURCES_DIR` belongs to, or None when it is not
    a grant catalog."""
    if file_name.startswith("_") and file_name.endswith(_SUFFIX):
        return file_name[1 : -len(_SUFFIX)]
    return None


_WARN = {"config": {"severity": "warn"}}
#: Reads Gold, not the grant table, so the product's rows are not what it judges.
_UNSCOPED_TESTS = frozenset({"kairos_case_collision"})


def _sql_string(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _product_rows(security: GoldSecuritySpec, grant: GoldGrantTableSpec) -> str:
    """The ``where`` that keeps this product's rows of a grant table, or empty (DD-274).

    The semantic model compares text ignoring case and a Fabric warehouse does not by
    default, so both sides are lowered: the tests then judge the rows the filter reads.
    """
    if not grant.condition_column:
        return ""
    values = ", ".join(_sql_string(value.lower()) for value in security.condition_values)
    return f"lower({grant.condition_column}) in ({values})"


def _for_product(tests: list, where: str) -> list:
    """*tests* judged on this product's rows only; unchanged without a condition."""
    if not where:
        return tests
    scoped: list = []
    for test in tests:
        ((name, body),) = ({test: {}} if isinstance(test, str) else test).items()
        if name in _UNSCOPED_TESTS:
            scoped.append(test)
            continue
        config = dict(body.get("config", {}))
        own = config.get("where")
        config["where"] = f"{where} and {own}" if own else where
        scoped.append({name: {**body, "config": config}})
    return scoped


def _condition_column(security: GoldSecuritySpec, grant: GoldGrantTableSpec) -> list[dict]:
    """The condition column's own tests, on every row of the table (DD-274).

    A row whose condition is blank or padded applies in no product, which warns like a
    blank dimension. No row at all for this product's values is most often a value
    misspelled in the policy, and closes the product for every user.
    """
    if not grant.condition_column:
        return []
    return [
        {
            "name": grant.condition_column,
            "description": (
                "The data product a grant row is for. This product reads the rows holding "
                f"{', '.join(repr(value) for value in security.condition_values)}; a row "
                "with another value, or a blank, grants nothing here."
            ),
            "tests": [
                {"not_null": dict(_WARN)},
                {"kairos_not_blank": dict(_WARN)},
                {"kairos_not_padded": dict(_WARN)},
                {
                    "kairos_condition_value_present": {
                        "arguments": {"values": list(security.condition_values)},
                        **_WARN,
                    }
                },
            ],
        }
    ]


def _dimension_tests(
    dimension: GoldGrantDimensionSpec,
    roles: dict[str, GoldTableRole],
    seen: set[tuple[str, str]],
) -> list:
    """The warn-level tests of one grant dimension column (DD-265).

    Only the wildcard means "any", so a null or blank value is a loader mistake. The row
    filter already ignores such a grant, so these warn: the build reports the rows, and
    a grant that grants nothing does not stop a deploy. The others find values that can
    never match as intended: one with a space around it (#1200), one no row of a dimension
    has, and compared values that differ only by case, which are one value to the filter
    (#1181).
    """
    tests: list = [{"not_null": dict(_WARN)}]
    if dimension.tmdl_type == "string":
        tests.append({"kairos_not_blank": dict(_WARN)})
        tests.append({"kairos_not_padded": dict(_WARN)})
        literal = "'" + dimension.wildcard.replace("'", "''") + "'"
    else:
        literal = dimension.wildcard
    # Per Gold table the dimension is matched on. With a lookup the value is compared with
    # the lookup's key column, and a value with no lookup row yet is a valid grant.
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
                            **(
                                {"where": f"{dimension.column} <> {literal}"}
                                if dimension.wildcard
                                else {}
                            ),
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


def _user_tests(security: GoldSecuritySpec) -> list:
    """The user column's tests: a user is required; a value that can match no one, because
    it is padded or is not the kind of identity the role compares, warns (#1200)."""
    return [
        "not_null",
        {"kairos_not_padded": dict(_WARN)},
        {
            "kairos_user_identity_format": {
                "arguments": {"identity": security.identity_expression},
                **_WARN,
            }
        },
    ]


def _grant_source(
    product_name: str,
    grant: GoldGrantTableSpec,
    security: GoldSecuritySpec,
    roles: dict[str, GoldTableRole],
    seen: set[tuple[str, str]],
) -> dict:
    where = _product_rows(security, grant)
    return {
        "name": grant.table_name,
        "description": (
            f"Grant table read by the {product_name} semantic model's row-level security: "
            "one row per grant, one column per dimension. A row is visible when any of "
            "the user's grants matches it on every dimension; only a dimension's wildcard "
            "means any value, and a blank grants nothing. Loaded by the dataplatform."
        ),
        "meta": {
            "kairos_grant_schema": grant.schema,
            "kairos_security_policy": security.resource_uri,
        },
        "columns": [
            {
                "name": grant.user_column,
                "description": "The user identity the role compares with "
                f"{security.identity_expression or 'the identity expression'}.",
                "tests": _for_product(_user_tests(security), where),
            },
            *(
                [
                    {
                        "name": grant.grant_id_column,
                        "description": "Identifies the grant among the user's grants.",
                        "tests": _for_product(["not_null"], where),
                    }
                ]
                if grant.grant_id_column
                else []
            ),
            *_condition_column(security, grant),
            *(
                {
                    "name": dimension.column,
                    "description": (
                        f"Dimension of the grant; {dimension.wildcard!r} means any value."
                    ),
                    "tests": _for_product(_dimension_tests(dimension, roles, seen), where),
                }
                for dimension in grant.dimensions
            ),
        ],
        "tests": _for_product(
            [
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
            where,
        ),
    }


def grant_sources_yaml(
    product_name: str,
    security: GoldSecuritySpec | None,
    gold_tables: tuple[GoldTableSpec, ...] = (),
) -> str | None:
    """The catalog, or None when the product has no grant tables."""
    if security is None or not security.grant_tables:
        return None
    seen: set[tuple[str, str]] = set()
    roles = {table.name: table.role for table in gold_tables}
    tables = [
        _grant_source(product_name, grant, security, roles, seen)
        for grant in sorted(security.grant_tables, key=lambda entry: entry.table_name)
    ]
    document = {
        "version": 2,
        "sources": [
            {
                "name": grant_source_name(product_name),
                "description": (
                    f"Grant tables of the {product_name} data product (DD-265). "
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
