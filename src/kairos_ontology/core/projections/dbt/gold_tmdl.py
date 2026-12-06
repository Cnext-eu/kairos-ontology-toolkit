# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Small TMDL and DAX text helpers shared by the Gold renderers (leaf module).

Extracted from ``gold_render`` so the Gold security module (DD-263) can render
roles and entitlement tables without importing the renderer, which imports it back.
"""

from __future__ import annotations

import hashlib
import re

from .gold_connection import (
    UNRESOLVED_DATABRICKS_HOSTNAME,
    UNRESOLVED_DATABRICKS_HTTP_PATH,
    GoldDatabricksConnectionSpec,
)
from .gold_specs import GoldPhysicalPlan

# #619 Bugs 4/6: the shared M named expression every Direct Lake partition's
# `expressionSource` points at. TMDL names containing spaces/hyphens must be
# single-quoted (Bug 6) wherever they are referenced.
_DIRECT_LAKE_EXPRESSION_NAME = "DirectLake - Kairos Gold"


def _guid(seed: str) -> str:
    value = hashlib.sha256(seed.encode("utf-8")).hexdigest()
    return f"{value[:8]}-{value[8:12]}-{value[12:16]}-{value[16:20]}-{value[20:32]}"


def _quoted(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


#: Control characters other than the line breaks replaced below. TMDL carries them, but
#: BPA's AVOID_INVALID_DESCRIPTION_CHARACTERS flags them and no reader wants them (DD-238).
_TMDL_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _tmdl_text(value: str) -> str:
    text = value.replace('"', '""').replace("\r", " ").replace("\n", " ")
    return _TMDL_CONTROL.sub("", text)


def _partition(
    table_name: str,
    schema_name: str,
    physical: GoldPhysicalPlan,
    connection: GoldDatabricksConnectionSpec | None,
) -> list[str]:
    return _entity_partition(table_name, table_name, schema_name, physical, connection)


def _entity_partition(
    partition_name: str,
    table_name: str,
    schema_name: str,
    physical: GoldPhysicalPlan,
    connection: GoldDatabricksConnectionSpec | None,
) -> list[str]:
    """Render a partition named *partition_name* reading warehouse table *table_name*.

    The two differ only for a model table that reads a table under another name -- an
    entitlement table or a security lookup copy (DD-263); ``_partition`` passes one name.
    """
    if physical.semantic_mode == "directLake":
        return [
            f"\tpartition {partition_name} = entity",
            "\t\tmode: directLake",
            "\t\tsource",
            f'\t\t\tentityName: "{table_name}"',
            f'\t\t\tschemaName: "{schema_name}"',
            f"\t\t\texpressionSource: '{_DIRECT_LAKE_EXPRESSION_NAME}'",
            "",
        ]
    # A Power Query partition must name a host and HTTP path that ``parameter.yml``
    # rewrites per environment (issue #283). The hub's default environment's values are
    # emitted, or -- when the hub declares none (DD-255) -- the unresolved placeholders,
    # which the deploy must replace from the dataplatform's dbt target.
    if connection is None:
        hostname, http_path = UNRESOLVED_DATABRICKS_HOSTNAME, UNRESOLVED_DATABRICKS_HTTP_PATH
    else:
        hostname = connection.default.server_hostname
        http_path = connection.default.http_path
    return [
        f"\tpartition {partition_name} = m",
        "\t\tmode: directQuery",
        "\t\tsource =",
        "\t\t\tlet",
        f'\t\t\t\tSource = Databricks.Catalogs("{hostname}", "{http_path}")',
        f'\t\t\tin Source{{[Name="{schema_name}.{table_name}"]}}[Data]',
        "",
    ]


def _dax_string(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def _dax_column(table: str, column: str) -> str:
    return f"{_quoted(table)}[{column}]"
