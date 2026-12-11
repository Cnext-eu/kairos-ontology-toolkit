# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""The semantic-model baseline of ``tests/scenarios/semantic-model-hub`` (Refs #1211).

The hub authors every semantic-model asset (measures, calendar roles, primary, excluded and
cross-filtered relationships, hidden and excluded columns, perspectives, a field parameter,
a calculation group, practice exceptions) over two Gold products that share a domain. Its
emitted output is committed under ``expected/``, so a change to where those assets are
authored (#1211 moves them from the domain extension to a product file) can be shown to
leave every semantic model as it was.

- :func:`emit` runs ``compile --all --emit`` and ``emit-gold <product>`` on a copy of the hub
  and returns the pinned files, path to bytes.
- :func:`digest` reduces one emitted ``definition/`` folder to what a reviewer reads:
  relationships with activation and filter direction, measures, columns, perspectives,
  calculation groups. It is committed beside the files, so a failure shows the semantic
  difference before the byte difference.

``uv run python -m tests.semantic_baseline --update`` rewrites ``expected/``. Review its diff:
a changed baseline is a changed semantic model.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from click.testing import CliRunner

HUB = Path(__file__).parent / "scenarios" / "semantic-model-hub"
EXPECTED = HUB / "expected"
PRODUCTS = ("invoicing", "customers", "invoicing-external")

#: What the emit is compared on. The product report is not pinned: #1211 changes it on
#: purpose (measure status, deferred and skipped references move or go), so the tests
#: assert on it by name instead.
_UNPINNED_SUFFIX = "-gold-product.json"

#: Any fixed value: only its stability matters (see ``core/determinism.py``).
_GENERATED_AT = "2026-01-01T00:00:00Z"


def model_name(product: str) -> str:
    """The ``.SemanticModel`` folder stem for *product*, as the renderer names it."""
    return "".join(item.capitalize() for item in product.replace("-", "_").split("_"))


def definition_path(product: str) -> str:
    """The pinned path of *product*'s ``definition`` folder."""
    return f"powerbi/{product}/{model_name(product)}.SemanticModel/definition"


@dataclass(frozen=True)
class Emission:
    """One emit of the hub."""

    #: The pinned files: path under ``expected/`` to bytes.
    files: dict[str, bytes]
    #: Each product's ``<product>-gold-product.json``, parsed.
    reports: dict[str, dict]
    #: Each command's CLI output, keyed by the command line.
    outputs: dict[str, str]


def emit(workdir: Path, hub: Path = HUB) -> Emission:
    """Emit *hub* in a copy under *workdir*.

    Raises ``AssertionError`` with the CLI output when a command fails. Findings do not
    raise: a semantic change must reach the digest, where it reads as one.
    """
    from kairos_ontology.cli.main import cli
    from kairos_ontology.core.hub_utils import publish_root

    copy = workdir / "hub"
    shutil.copytree(hub, copy, ignore=shutil.ignore_patterns("expected", ".kairos"))
    runner = CliRunner()
    outputs: dict[str, str] = {}
    previous = Path.cwd()
    saved = {key: os.environ.get(key) for key in ("KAIROS_SKILL_CONTEXT", "KAIROS_GENERATED_AT")}
    os.environ["KAIROS_SKILL_CONTEXT"] = "1"
    os.environ["KAIROS_GENERATED_AT"] = _GENERATED_AT
    try:
        os.chdir(copy)
        commands = [["compile", "--all", "--emit", "--confirm-emit"]]
        commands += [["emit-gold", product, "--confirm-emit"] for product in PRODUCTS]
        for command in commands:
            result = runner.invoke(cli, command)
            assert result.exit_code == 0, (command, result.output)
            outputs[" ".join(command)] = result.output
    finally:
        os.chdir(previous)
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    root = publish_root(copy)
    files: dict[str, bytes] = {}
    reports: dict[str, dict] = {}
    for product in PRODUCTS:
        for path in sorted((root / "powerbi" / product).rglob("*")):
            if not path.is_file():
                continue
            relative = path.relative_to(root).as_posix()
            if relative.endswith(_UNPINNED_SUFFIX):
                reports[product] = json.loads(path.read_text(encoding="utf-8"))
                continue
            files[relative] = path.read_bytes()
    gold = root / "medallion" / "dbt" / "models" / "gold"
    for path in sorted(gold.rglob("*")):
        if path.is_file():
            files[f"dbt/{path.relative_to(gold).as_posix()}"] = path.read_bytes()
    return Emission(files=files, reports=reports, outputs=outputs)


def digest(files: dict[str, bytes], product: str) -> dict:
    """The semantic content of *product*'s model, from its pinned files."""
    from kairos_ontology.core.tmdl_parser import parse_model_folder

    prefix = definition_path(product) + "/"
    with tempfile.TemporaryDirectory() as scratch:
        definition = Path(scratch) / "definition"
        for path, data in files.items():
            if path.startswith(prefix):
                target = definition / path[len(prefix) :]
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
        model = parse_model_folder(definition)
        text = {
            path[len(prefix) :]: data.decode("utf-8")
            for path, data in files.items()
            if path.startswith(prefix)
        }

    tables = {}
    for table in sorted(model.tables, key=lambda item: item.name):
        tables[table.name] = {
            "hidden": table.is_hidden,
            "columns": {
                column.name: {
                    "data_type": column.data_type,
                    "hidden": column.is_hidden,
                    "key": column.is_key,
                    "format": column.format_string,
                }
                for column in table.columns
            },
            "measures": {
                measure.name: {
                    "expression": measure.expression,
                    "format": measure.format_string,
                    "folder": measure.display_folder,
                    "hidden": measure.is_hidden,
                    "description": measure.description,
                    "lifecycle": measure.annotations.get("Kairos_Lifecycle", ""),
                }
                for measure in sorted(table.measures, key=lambda item: item.name)
            },
        }
    relationships = sorted(
        (
            {
                "from": f"{rel.from_table}.{rel.from_column}"
                if rel.from_table
                else rel.from_column,
                "to": f"{rel.to_table}.{rel.to_column}" if rel.to_table else rel.to_column,
                "active": rel.is_active,
                "cross_filter": rel.cross_filtering or "oneDirection",
                "from_cardinality": rel.from_cardinality or "many",
                "to_cardinality": rel.to_cardinality or "one",
            }
            for rel in model.relationships
        ),
        key=lambda item: (item["from"], item["to"]),
    )
    return {
        "model_tables": _model_refs(text.get("model.tmdl", "")),
        "tables": tables,
        "relationships": relationships,
        "perspectives": _perspectives(text.get("perspectives/perspectives.tmdl", "")),
        "calculation_groups": {
            name.removeprefix("calculationGroups/").removesuffix(".tmdl"): _calculation_group(body)
            for name, body in sorted(text.items())
            if name.startswith("calculationGroups/")
        },
        "parameters": {
            name.removeprefix("tables/").removesuffix(".tmdl"): _parameter(body)
            for name, body in sorted(text.items())
            if name.startswith("tables/") and "Kairos_ParameterKind" in body
        },
        "roles": sorted(name for name in text if name.startswith("roles/")),
    }


def _parameter(text: str) -> dict:
    """A parameter's kind and the lines of its item table (field parameter: NAMEOF rows)."""
    kind = ""
    items = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("annotation Kairos_ParameterKind"):
            kind = stripped.split("=", 1)[1].strip().strip('"')
        elif "NAMEOF(" in stripped:
            items.append(stripped.rstrip(","))
    return {"kind": kind, "items": items}


def _model_refs(text: str) -> list[str]:
    from kairos_ontology.core.tmdl_parser import parse_model_table_refs

    return parse_model_table_refs(text)


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] == "'":
        return value[1:-1].replace("''", "'")
    return value


def _perspectives(text: str) -> dict[str, dict[str, dict[str, list[str]]]]:
    """``perspective`` → ``perspectiveTable`` → its columns and measures."""
    result: dict[str, dict[str, dict[str, list[str]]]] = {}
    perspective: dict[str, dict[str, list[str]]] | None = None
    table: dict[str, list[str]] | None = None
    for line in text.splitlines():
        stripped = line.strip()
        keyword, _, rest = stripped.partition(" ")
        if keyword == "perspective":
            perspective = result.setdefault(_unquote(rest), {})
        elif keyword == "perspectiveTable" and perspective is not None:
            table = perspective.setdefault(_unquote(rest), {"columns": [], "measures": []})
        elif keyword == "perspectiveColumn" and table is not None:
            table["columns"].append(_unquote(rest))
        elif keyword == "perspectiveMeasure" and table is not None:
            table["measures"].append(_unquote(rest))
    return result


def _calculation_group(text: str) -> dict:
    """The table name, precedence and items (name and ordinal) of one calculation group."""
    group: dict = {"table": "", "precedence": None, "items": []}
    for line in text.splitlines():
        stripped = line.strip()
        if line.startswith("table "):
            group["table"] = _unquote(line[len("table ") :])
        elif stripped.startswith("precedence:"):
            group["precedence"] = int(stripped.split(":", 1)[1])
        elif stripped.startswith("calculationItem "):
            name = stripped[len("calculationItem ") :].split(" = ", 1)[0]
            group["items"].append({"name": _unquote(name), "ordinal": None})
        elif stripped.startswith("ordinal:") and group["items"]:
            group["items"][-1]["ordinal"] = int(stripped.split(":", 1)[1])
    return group


def render_digest(files: dict[str, bytes], product: str) -> str:
    """:func:`digest` as the committed JSON text."""
    return json.dumps(digest(files, product), indent=2, sort_keys=True) + "\n"


def digest_path(product: str) -> str:
    return f"digest/{product}.json"


def write_expected(files: dict[str, bytes]) -> None:
    """Replace ``expected/`` with *files* and every product's digest."""
    if EXPECTED.exists():
        shutil.rmtree(EXPECTED)
    for relative, data in files.items():
        target = EXPECTED / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    for product in PRODUCTS:
        target = EXPECTED / digest_path(product)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(render_digest(files, product).encode("utf-8"))


def read_expected() -> dict[str, bytes]:
    """The committed pinned files, excluding the digests."""
    return {
        path.relative_to(EXPECTED).as_posix(): path.read_bytes()
        for path in sorted(EXPECTED.rglob("*"))
        if path.is_file() and not path.relative_to(EXPECTED).as_posix().startswith("digest/")
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--update", action="store_true", help="rewrite expected/ from the current emit"
    )
    args = parser.parse_args(argv)
    if not args.update:
        parser.print_help()
        return 2
    with tempfile.TemporaryDirectory() as scratch:
        emission = emit(Path(scratch))
    write_expected(emission.files)
    print(f"wrote {len(emission.files)} pinned file(s), {len(PRODUCTS)} digest(s) to {EXPECTED}")
    noisy = [command for command, output in emission.outputs.items() if "finding(s)" in output]
    if noisy:
        print(f"warning: the hub no longer emits cleanly ({', '.join(noisy)}); the test fails")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
