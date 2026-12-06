# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Architecture guard for the optional Gold security module (DD-113, DD-263).

``core/projections/dbt/gold_security/`` holds everything that reads, checks or renders a
``kairos-ext:SecurityPolicy``. Two rules keep it an optional module rather than a tangle:

* only the Gold pipeline may import it -- Silver, the other projections and the CLI
  outside ``compile`` never reach semantic-model security;
* it imports only spec modules and the leaf helpers, never the binder, normalizer,
  shaper or renderer that call it, so the dependency points one way and cannot cycle.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parent.parent / "src" / "kairos_ontology"
_DBT = _SRC / "core" / "projections" / "dbt"
_PACKAGE = _DBT / "gold_security"

#: Modules allowed to import the security package, relative to ``src/kairos_ontology``.
_ALLOWED_IMPORTERS = {
    "core/projections/dbt/policy_bind.py",
    "core/projections/dbt/policy_normalize.py",
    "core/projections/dbt/gold_shape.py",
    "core/projections/dbt/gold_render.py",
    "core/projections/dbt/gold_assert.py",
    "core/projections/dbt/render.py",
    "cli/compile.py",
    # DD-263 stage D: the product-level "declared or waived" check needs the product config.
    "core/projections/medallion_gold_projector.py",
}

#: Modules the security package must never import: they call into it.
_CALLERS = ("policy_bind", "policy_normalize", "gold_shape", "gold_render", "render")

#: Leaf helper modules shared with the package; they must stay leaves.
_LEAVES = ("policy_common.py", "policy_rdf.py", "gold_tmdl.py")

_IMPORTS_PACKAGE = re.compile(r"^\s*(from|import)\s+[\w.]*gold_security\b")


def _relative(path: Path) -> str:
    return path.relative_to(_SRC).as_posix()


def _package_files() -> list[Path]:
    return sorted(_PACKAGE.glob("*.py"))


def test_package_exists_and_is_a_package():
    assert (_PACKAGE / "__init__.py").is_file()


def test_only_the_gold_pipeline_imports_the_security_package():
    offending = []
    for path in sorted(_SRC.rglob("*.py")):
        if _PACKAGE in path.parents:
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if _IMPORTS_PACKAGE.search(line) and _relative(path) not in _ALLOWED_IMPORTERS:
                offending.append(f"{_relative(path)}:{number}: {line.strip()}")
    assert not offending, (
        "gold_security is the optional semantic-model security module; only the Gold "
        "pipeline may import it:\n" + "\n".join(offending)
    )


@pytest.mark.parametrize("path", _package_files(), ids=lambda p: f"gold_security/{p.name}")
def test_security_package_never_imports_its_callers(path: Path):
    pattern = re.compile(
        r"^\s*from\s+\.\.(?:" + "|".join(_CALLERS) + r")\b"
        r"|^\s*from\s+[\w.]*projections\.dbt\.(?:" + "|".join(_CALLERS) + r")\b"
    )
    offending = [
        f"{path.name}:{number}: {line.strip()}"
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if pattern.search(line)
    ]
    assert not offending, (
        "gold_security must import only spec modules and leaf helpers:\n" + "\n".join(offending)
    )


@pytest.mark.parametrize("name", _LEAVES)
def test_leaf_helpers_stay_leaves(name: str):
    text = (_DBT / name).read_text(encoding="utf-8")
    forbidden = re.compile(
        r"^\s*from\s+\.(?:gold_security|" + "|".join(_CALLERS) + r")\b", re.MULTILINE
    )
    assert not forbidden.search(text), f"{name} must not import gold_security or its callers"


def test_package_init_imports_nothing():
    """An eager facade would pull every submodule (and its imports) into any importer."""
    text = (_PACKAGE / "__init__.py").read_text(encoding="utf-8")
    assert not re.search(r"^\s*(from|import)\s", text, re.MULTILINE)
