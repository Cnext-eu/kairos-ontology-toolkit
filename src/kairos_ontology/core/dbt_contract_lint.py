# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Standalone lint for the hand-authored intermediate dbt layer (issue #504).

The toolkit generates Silver dbt models from the ``CompilePlan``, but the *hand-authored*
models under ``integration/transforms/dbt/models/`` -- ``stg_<source>__<entity>``,
``int_merged__<entity>``, ``int_<source>__<entity>`` -- had no validation of their own. Their
``meta.kairos`` contract was only ever checked indirectly, when an ``EntityBinding`` referenced
one via ``source.dbtModel`` **and** ``compile --check`` ran for that domain. The authoring flow
is "author stg_* -> author int_merged__ -> author properties YAML -> return to the mapping
skill -> bind", and there was nothing to run between the third and fourth steps: a wrong
``grain_key`` surfaced only once a binding existed to contradict it, potentially much later.

This module is that missing gate. It is deliberately **offline**: no dbt install, no adapter,
no warehouse connection -- distinguishing it from ``core/dbt_validation.py``, which shells out
to real ``dbt`` against the *emitted* project under ``ontology-hub-publish/medallion/dbt``.
The two commands validate different trees at different lifecycle stages and neither subsumes
the other.

Leaf module: no :mod:`kairos_ontology.cli` imports, so it stays unit-testable without Click
(the same rule :mod:`kairos_ontology.core.command_outcome` documents).
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .adapters import FABRIC_WAREHOUSE
from .dbt_contracts import (
    NOT_NULL_COLUMNS_TEST,
    DbtContractError,
    DbtContractModel,
    canonical_adapters,
    scan_dbt_contracts,
)
from .hub_utils import is_scaffold_placeholder_text
from .projections.dbt.capabilities import physical_canonical_type
from .projections.dbt.policy_specs import CanonicalTypeKind, CanonicalTypeSpec

SCHEMA_VERSION = 1

#: "Does this class IRI exist in the hub's ontology import closure?" -- injected by the CLI
#: so this module never depends on the ontology loader (see :func:`run_dbt_contract_lint`).
ClassResolver = Callable[[str], bool]

#: Prefix for per-source staging models. A stage is internal to one hand-authored transform
#: and is never itself a bindable virtual source, so it must NOT carry a ``meta.kairos`` block
#: (``scaffold-staging`` deliberately writes stages without one).
_STAGE_PREFIX = "stg_"
#: Prefixes for intermediate models, which *are* bindable and therefore must carry one.
_INTERMEDIATE_PREFIXES = ("int_merged__", "int_")

SEVERITY_ERROR = "error"
SEVERITY_WARNING = "warning"

#: Suffixes a seed's optional sibling column-docs document may use.
_SEED_PROPERTIES_SUFFIXES = ("*.yml", "*.yaml")


@dataclass(frozen=True)
class DbtContractFinding:
    """One lint verdict about one dbt properties document."""

    code: str
    severity: str
    message: str
    #: Hub-relative POSIX path when resolvable, else the absolute path as a string.
    path: str
    model: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "path": self.path,
            "model": self.model,
        }


@dataclass(frozen=True)
class DbtContractLintReport:
    """Every finding, plus what was actually scanned."""

    findings: tuple[DbtContractFinding, ...] = ()
    contracted_models: tuple[str, ...] = ()
    scanned_documents: int = 0
    #: False when the hub has no authored dbt transform content at all -- neither an
    #: ``integration/transforms/dbt/models`` directory nor an authored seed CSV. An empty
    #: report then means "nothing authored yet", not "everything is clean".
    transforms_present: bool = True
    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def errors(self) -> tuple[DbtContractFinding, ...]:
        return tuple(f for f in self.findings if f.severity == SEVERITY_ERROR)

    @property
    def warnings(self) -> tuple[DbtContractFinding, ...]:
        return tuple(f for f in self.findings if f.severity == SEVERITY_WARNING)

    @property
    def passed(self) -> bool:
        """Warnings never fail the command; only errors do.

        Items 7/8 (a stage carrying ``meta.kairos``, an intermediate missing one) and the
        unreferenced-model check are naming/wiring advice about a tree the author may be
        mid-way through building, so they must not block. Everything else is a broken
        contract that will fail at bind time anyway, reported earlier.
        """
        return not self.errors

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "passed": self.passed,
            "transforms_present": self.transforms_present,
            "scanned_documents": self.scanned_documents,
            "contracted_models": list(self.contracted_models),
            "findings": [finding.to_dict() for finding in self.findings],
            "notes": list(self.notes),
        }


def _relative(path: Path, hub_root: Path) -> str:
    try:
        return path.resolve().relative_to(hub_root.resolve()).as_posix()
    except ValueError:
        return str(path)


def _bound_dbt_model_names(hub_root: Path) -> set[str]:
    """Names every ``EntityBinding`` selects via ``source.dbtModel.name``.

    Read with a plain YAML load rather than the compiler's ``load_entity_binding``: this is an
    advisory cross-reference, and a binding that fails to load is ``compile --check``'s problem
    to report, not this lint's. An unreadable binding is simply skipped.
    """

    names: set[str] = set()
    bindings_dir = hub_root / "integration" / "bindings"
    if not bindings_dir.is_dir():
        return names
    for path in sorted(bindings_dir.glob("*.binding.yaml")):
        try:
            document = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, yaml.YAMLError):
            continue
        if not isinstance(document, dict):
            continue
        source = document.get("source")
        dbt_model = source.get("dbtModel") if isinstance(source, dict) else None
        name = dbt_model.get("name") if isinstance(dbt_model, dict) else None
        if isinstance(name, str) and name.strip():
            names.add(name.strip())
    return names


def _sentinel_fields(kairos_meta: Any) -> tuple[str, ...]:
    """Return the ``meta.kairos`` fields still holding a ``<CONFIRM_...>`` scaffold sentinel.

    Reads the **raw, pre-parse** block on purpose. ``scaffold-staging`` writes an
    ``int_merged__`` contract as a sentinel skeleton so a human must confirm the irreducible
    judgment -- but every one of those sentinels is *also* structurally invalid
    (``<CONFIRM_TARGET_CLASS>`` is not an IRI, ``<CONFIRM_SUPPORTED_ADAPTER>`` is not a known
    adapter, ``<CONFIRM_GRAIN_KEY_COLUMN>`` names no contracted column), so parsing rejects it
    before anything can notice it *is* a sentinel. Checking post-parse would make this whole
    function unreachable and leave the author with "your IRI is invalid" when the real answer
    is "you have not filled in the scaffold yet".
    """

    if not isinstance(kairos_meta, dict):
        return ()
    unconfirmed = [
        key
        for key in ("target_class", "virtual_source_iri", "grain")
        if is_scaffold_placeholder_text(kairos_meta.get(key))
    ]
    for key in ("grain_key", "supported_adapters"):
        value = kairos_meta.get(key)
        if isinstance(value, list):
            unconfirmed.extend(
                f"{key}[{index}]"
                for index, item in enumerate(value)
                if is_scaffold_placeholder_text(item)
            )
    return tuple(unconfirmed)


#: Case-insensitive occurrences of this substring are what `dbt-fabric`'s materialization
#: macro counts when it decides a model has a "nested CTE". It is a substring count over
#: the whole compiled text, comments included -- not a parse -- so two mentions of the
#: word "with" in a comment fail a model with no CTEs at all.
_FABRIC_WITH_SUBSTRING = re.compile(r"with\s", re.IGNORECASE)


#: Type spellings that are *canonical vocabulary*, not SQL, on a given adapter -- valid in a
#: binding's `externalReference.key[].type` and in a dbt contract's `data_type`, but rejected
#: by the engine as a `CAST` target. Mapped to the canonical kind they mean, so the physical
#: spelling to suggest comes from the one adapter type registry rather than a second table
#: (`None` where the adapter has no equivalent at all).
#:
#: A denylist, deliberately, not an allowlist derived from that registry: T-SQL has dozens of
#: perfectly valid types the registry never names -- `nvarchar`, `tinyint`, `uniqueidentifier`,
#: `money`, `datetimeoffset`, `smalldatetime` -- and flagging those would drown the real
#: findings. This way the rule reports only spellings that are known-wrong, and stays silent
#: on everything it has no opinion about. Only `fabric-warehouse` is populated: a Databricks
#: row is a natural extension, but there is no reported evidence behind one and guessing at it
#: would reintroduce exactly the false positives this shape exists to avoid.
_UNCASTABLE_TYPES: dict[str, dict[str, CanonicalTypeKind | None]] = {
    FABRIC_WAREHOUSE: {
        "bool": CanonicalTypeKind.BOOLEAN,
        "boolean": CanonicalTypeKind.BOOLEAN,
        "double": CanonicalTypeKind.FLOAT64,
        "float64": CanonicalTypeKind.FLOAT64,
        "int16": CanonicalTypeKind.INT16,
        "int32": CanonicalTypeKind.INT32,
        "int64": CanonicalTypeKind.INT64,
        "json": CanonicalTypeKind.JSON,
        "string": CanonicalTypeKind.STRING,
        # T-SQL *has* a `timestamp` -- it is a rowversion synonym, which is why the engine
        # says "explicit conversion ... is not allowed" rather than "not a defined system
        # type". Wrong either way, and never what an author casting a datetime meant.
        "timestamp": CanonicalTypeKind.TIMESTAMP,
        "variant": None,
    }
}

#: A denied spelling in cast-target position: immediately after `AS`, immediately before the
#: closing paren. Tight enough that a column *named* `timestamp` or a `varchar(8000)` never
#: matches, and it needs no bracket matching, so a nested cast is caught like any other.
_CAST_TARGET = re.compile(r"\bas\s+(\w+)\s*\)", re.IGNORECASE)


def _uncastable_findings(scan, hub_root: Path) -> list[DbtContractFinding]:
    """Flag `cast(... as <canonical-only-type>)` in hand-authored model SQL (#778).

    dbt does not abstract SQL dialects: a model body reaches the engine verbatim, and
    neither `dbt parse` nor `dbt compile` looks at it, so a hub running
    `validate-dbt --structural-only` never sees a dialect error at all. This closes the one
    slice of that gap which is deterministic from the text.

    The confusion the rule exists for is real and narrow. `boolean` and `timestamp` are both
    legitimate *canonical kinds* in the toolkit's own vocabulary -- correct in a binding's
    `externalReference.key[].type`, and correct in a dbt contract's `data_type`, where
    dbt-fabric translates `boolean` to `bit`. They are wrong only in a SQL cast, and the two
    fields sit next to each other in the same authored file.
    """
    findings: list[DbtContractFinding] = []
    for model in scan.models:
        adapters = canonical_adapters(model.supported_adapters) or ()
        denied: dict[str, CanonicalTypeKind | None] = {}
        for adapter in adapters:
            denied.update(_UNCASTABLE_TYPES.get(adapter, {}))
        if not denied:
            continue
        try:
            sql = model.sql_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for match in _CAST_TARGET.finditer(sql):
            spelling = match.group(1).lower()
            if spelling not in denied:
                continue
            kind = denied[spelling]
            suggestion = ""
            if kind is not None:
                for adapter in adapters:
                    if spelling not in _UNCASTABLE_TYPES.get(adapter, {}):
                        continue
                    try:
                        physical = physical_canonical_type(adapter, CanonicalTypeSpec(kind))
                    except ValueError:  # pragma: no cover -- registry covers every kind
                        continue
                    suggestion = f" Use {physical.lower()!r} on {adapter}."
                    break
            line = sql.count(chr(10), 0, match.start()) + 1
            findings.append(
                DbtContractFinding(
                    code="dbt-contract.dialect-uncastable-type",
                    severity=SEVERITY_ERROR,
                    message=(
                        f"model {model.name!r} line {line}: {spelling!r} is a canonical type "
                        "name, not a SQL type the declared adapter can cast to, so the model "
                        "fails at run time however cleanly it parses."
                        + suggestion
                        + " `kairos_safe_cast` takes an adapter-correct target type if you "
                        "want TRY_CAST semantics. Note the neighbouring contract "
                        "`data_type:` takes canonical names and is likely already right -- "
                        "the two fields read from different vocabularies."
                    ),
                    path=_relative(model.sql_path, hub_root),
                    model=model.name,
                )
            )
    return findings


def _dialect_findings(scan, hub_root: Path) -> list[DbtContractFinding]:
    """Adapter-dialect rules over hand-authored model SQL (DD-215).

    Deliberately narrow. dbt does not abstract SQL dialects -- a model body is passed to
    the engine verbatim, and neither ``dbt parse`` nor ``dbt compile`` looks at it -- so
    the hub has no offline way to catch a dialect error in general. Identifying, say, a
    bare bit column in predicate position needs to know *predicate position*, which needs
    a real parser; that is a deliberate non-goal here rather than an oversight, and the
    complete gate for it is ``dbt build --empty`` against a real warehouse downstream.

    What belongs here is the narrow class of rules that are deterministic from the text
    alone. Today that is exactly one: `dbt-fabric`'s own substring-counting nested-CTE
    detector, which is a property of the adapter's macro rather than of SQL.
    """
    findings: list[DbtContractFinding] = []
    for model in scan.models:
        # Every scanned model already enforces its contract -- `_parse_contract` rejects
        # one that does not -- so reaching dbt-fabric's macro is a given here.
        if FABRIC_WAREHOUSE not in (canonical_adapters(model.supported_adapters) or ()):
            continue
        try:
            sql = model.sql_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        # 1-based line of each hit, so the author can see which ones are comments (#758):
        # the count alone said "3" and left them grepping for a CTE that was not there.
        hit_lines = [
            sql.count("\n", 0, match.start()) + 1 for match in _FABRIC_WITH_SUBSTRING.finditer(sql)
        ]
        occurrences = len(hit_lines)
        if occurrences > 1:
            where = ", ".join(str(line) for line in hit_lines)
            findings.append(
                DbtContractFinding(
                    code="dbt-contract.dialect-fabric-nested-cte",
                    severity=SEVERITY_ERROR,
                    message=(
                        f"model {model.name!r}: 'with' appears {occurrences} times "
                        f"(lines {where}) and the model enforces its contract on "
                        "fabric-warehouse, which allows one CTE opener. dbt-fabric's "
                        "materialization macro counts that substring across the whole "
                        "file -- the scan includes comments -- to detect a nested CTE, and "
                        "refuses to build the model. Reduce it to at most one, rewording "
                        "comments if that is where the extras are."
                    ),
                    path=_relative(model.sql_path, hub_root),
                    model=model.name,
                )
            )
    return findings


#: A SQL ``join`` keyword, matched on comment-stripped text (#949).
_JOIN_KEYWORD = re.compile(r"\bjoin\b", re.IGNORECASE)


def _layering_findings(transforms_dir: Path, hub_root: Path) -> list[DbtContractFinding]:
    """The three-layer rule, as warnings, over every hand-authored model's SQL (#949).

    ``stg_<source>__*`` cleans and casts one source table and joins nothing;
    ``int_<source>__*`` holds that source's joins, filters, rankings and code mapping;
    ``int_merged__*`` only combines ``int_<source>__*`` models and never calls
    ``source()``. On one hub 21 of 26 merge models read raw tables and applied one
    source's rules beside the union, so a source's interpretation was spread across every
    merge model and adding a source meant editing all of them.

    Warnings so an existing hub can migrate model by model; the rule is judged from the
    SQL text, with Jinja and SQL comments stripped, using the compiler's own ``source()``
    extractor so the two can never disagree about what a model reads.
    """
    from .compiler.dbt_source import extract_sources, strip_jinja_comments, strip_sql_comments

    models_dir = transforms_dir / "models"
    findings: list[DbtContractFinding] = []
    for path in sorted(models_dir.rglob("*.sql")):
        name = path.stem
        if not (name.startswith("int_merged__") or name.startswith("stg_")):
            continue
        try:
            sql = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if name.startswith("int_merged__"):
            sources = extract_sources(sql)
            if sources.pairs or sources.unparsed:
                read = ", ".join(f"{a}.{b}" for a, b in sorted(sources.pairs)) or "unresolved"
                findings.append(
                    DbtContractFinding(
                        code="dbt-contract.merge-model-reads-source",
                        severity=SEVERITY_WARNING,
                        message=(
                            f"merge model {name!r} calls source() ({read}). An int_merged__ "
                            "model only combines int_<source>__ models; move each source's "
                            "joins, filters and rules into its own int_<source>__ model and "
                            "ref() those here, so adding a source never means editing "
                            "every merge model."
                        ),
                        path=_relative(path, hub_root),
                        model=name,
                    )
                )
        elif _JOIN_KEYWORD.search(strip_sql_comments(strip_jinja_comments(sql))):
            findings.append(
                DbtContractFinding(
                    code="dbt-contract.staging-model-joins",
                    severity=SEVERITY_WARNING,
                    message=(
                        f"staging model {name!r} joins. A stg_ model is a 1:1 clean and "
                        "cast of one source table; put the join in the source's "
                        "int_<source>__ model."
                    ),
                    path=_relative(path, hub_root),
                    model=name,
                )
            )
    return findings


#: A read of the warehouse clock, in either adapter's spelling or the toolkit's own macros
#: (DD-268 §4). Matched on comment-stripped SQL, case-insensitively.
_CLOCK_READ = re.compile(
    r"\b(getdate|getutcdate|sysdatetime|sysutcdatetime|sysdatetimeoffset|now|unix_timestamp"
    r"|kairos_current_date|kairos_current_timestamp)\s*\(\)"
    r"|\b(current_date|current_timestamp)\b",
    re.IGNORECASE,
)


def _clock_read_findings(transforms_dir: Path, hub_root: Path) -> list[DbtContractFinding]:
    """Warn on a clock read in any hand-authored model (DD-268 §4).

    Each model reads the clock when it runs, in the warehouse's zone, so a build that
    crosses midnight gives two models two different "todays", and no report can show which
    day a figure is as of. A model that feeds Silver also changes every day without a source
    change. Warnings, one per model, naming every spelling found.
    """
    from .compiler.dbt_source import strip_jinja_comments, strip_sql_comments

    models_dir = transforms_dir / "models"
    findings: list[DbtContractFinding] = []
    for path in sorted(models_dir.rglob("*.sql")):
        try:
            sql = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        found = sorted(
            {
                (match.group(1) or match.group(2)).lower()
                for match in _CLOCK_READ.finditer(strip_sql_comments(strip_jinja_comments(sql)))
            }
        )
        if not found:
            continue
        findings.append(
            DbtContractFinding(
                code="dbt-contract.clock-read",
                severity=SEVERITY_WARNING,
                message=(
                    f"model {path.stem!r} reads the clock ({', '.join(found)}). Each model "
                    "reads it when it runs, in the warehouse's zone, so a build that crosses "
                    "midnight disagrees with itself and no report shows the as-of day. Use "
                    "{{ kairos_as_of_date('<calendar zone>') }}, and compute ageing and "
                    "overdue columns in Gold from dim_date.day_offset rather than in a "
                    "model that feeds Silver (DD-268)."
                ),
                path=_relative(path, hub_root),
                model=path.stem,
            )
        )
    return findings


def _authored_seed_csvs(transforms_dir: Path) -> list[Path]:
    """Return every authored seed CSV under the transforms tree, sorted."""
    seeds_dir = transforms_dir / "seeds"
    if not seeds_dir.is_dir():
        return []
    try:
        return sorted(path for path in seeds_dir.rglob("*.csv") if path.is_file())
    except OSError:
        return []


def _seed_findings(transforms_dir: Path, hub_root: Path) -> list[DbtContractFinding]:
    """Advisory (and one blocking) checks over ``integration/transforms/dbt/seeds/``.

    Seeds are hand-maintained reference data, so the checks are deliberately shallow: they
    catch the three mistakes that silently produce a broken or undocumented emitted project
    without trying to validate the data itself.
    """

    findings: list[DbtContractFinding] = []
    seeds_dir = transforms_dir / "seeds"
    seed_paths = _authored_seed_csvs(transforms_dir)
    seed_stems = {path.stem for path in seed_paths}
    # A seed's dbt name is its file name, whatever subfolder it sits in (#1145).
    seed_by_stem: dict[str, list[Path]] = {}
    for path in seed_paths:
        seed_by_stem.setdefault(path.stem, []).append(path)

    # --- two seeds sharing one name (ERROR) ------------------------------------------------
    # dbt refuses to parse a project with two seeds of one name, and nothing else catches
    # it: their paths differ, so the bundle's path check lets both through.
    for stem, paths in sorted(seed_by_stem.items()):
        if len(paths) > 1:
            findings.append(
                DbtContractFinding(
                    code="dbt-contract.seed-duplicate-name",
                    severity=SEVERITY_ERROR,
                    message=(
                        f"seed {stem!r} is authored more than once "
                        f"({', '.join(_relative(path, hub_root) for path in paths)}); dbt "
                        "names a seed by its file name whatever its folder, so keep one"
                    ),
                    path=_relative(paths[1], hub_root),
                    model=stem,
                )
            )

    # --- unreadable / headerless seed data (warning) ---------------------------------------
    for path in seed_paths:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            findings.append(
                DbtContractFinding(
                    code="dbt-contract.seed-unreadable",
                    severity=SEVERITY_WARNING,
                    message=(
                        f"seed CSV could not be read as UTF-8 ({exc}); dbt seeds must be "
                        "UTF-8 text, and a cp1252/UTF-16 export will fail the compile that "
                        "carries it"
                    ),
                    path=_relative(path, hub_root),
                    model=path.stem,
                )
            )
            continue
        header = next((line for line in text.splitlines() if line.strip()), "")
        if not header:
            findings.append(
                DbtContractFinding(
                    code="dbt-contract.seed-unreadable",
                    severity=SEVERITY_WARNING,
                    message=(
                        "seed CSV has no header row; dbt names a seed's columns from its "
                        "first line, so an empty file materializes an unusable relation"
                    ),
                    path=_relative(path, hub_root),
                    model=path.stem,
                )
            )

    # --- seed name collides with an authored model name (ERROR) ----------------------------
    # Not advisory, unlike the rest of this block: dbt resolves ref() in ONE resource
    # namespace, so two resources sharing a name make the generated project fail to parse
    # outright. dbt_bundle now hard-fails the same case, and a lint that called it a warning
    # would disagree with the build it is meant to pre-empt.
    models_dir = transforms_dir / "models"
    model_stems: dict[str, Path] = {}
    if models_dir.is_dir():
        for path in sorted(models_dir.rglob("*.sql")):
            model_stems.setdefault(path.stem, path)
    for stem in sorted(seed_stems & set(model_stems)):
        findings.append(
            DbtContractFinding(
                code="dbt-contract.seed-model-collision",
                severity=SEVERITY_ERROR,
                message=(
                    f"seed {stem!r} has the same name as the authored model "
                    f"{_relative(model_stems[stem], hub_root)}; dbt models and seeds share "
                    "one ref() namespace, so rename one of them"
                ),
                path=_relative(seed_by_stem[stem][0], hub_root),
                model=stem,
            )
        )

    # --- seed docs YAML naming a seed that does not exist (warning) ------------------------
    seed_entries: list[tuple[Path, dict]] = []
    if seeds_dir.is_dir():
        docs_paths = sorted(
            path
            for pattern in _SEED_PROPERTIES_SUFFIXES
            for path in seeds_dir.rglob(pattern)
            if path.is_file()
        )
        for path in docs_paths:
            try:
                document = yaml.safe_load(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, yaml.YAMLError) as exc:
                findings.append(
                    DbtContractFinding(
                        code="dbt-contract.seed-docs-unmatched",
                        severity=SEVERITY_WARNING,
                        message=f"seed column-docs document could not be parsed: {exc}",
                        path=_relative(path, hub_root),
                    )
                )
                continue
            entries = (
                [entry for entry in document.get("seeds") or [] if isinstance(entry, dict)]
                if isinstance(document, dict)
                else []
            )
            seed_entries.extend((path, entry) for entry in entries)
            declared = [entry.get("name") for entry in entries]
            unmatched = sorted(
                str(name)
                for name in declared
                if isinstance(name, str) and name.strip() and name not in seed_stems
            )
            if unmatched:
                findings.append(
                    DbtContractFinding(
                        code="dbt-contract.seed-docs-unmatched",
                        severity=SEVERITY_WARNING,
                        message=(
                            f"seed column docs describe {', '.join(repr(n) for n in unmatched)}, "
                            "which match no authored seeds/<name>.csv; the docs are stale or the "
                            "name is a typo, and dbt will ignore them"
                        ),
                        path=_relative(path, hub_root),
                        model=unmatched[0] if len(unmatched) == 1 else None,
                    )
                )
            elif not declared and path.stem not in seed_stems:
                findings.append(
                    DbtContractFinding(
                        code="dbt-contract.seed-docs-unmatched",
                        severity=SEVERITY_WARNING,
                        message=(
                            "seed column-docs document declares no seeds: entries and its stem "
                            "matches no authored seeds/<name>.csv; dbt will ignore it"
                        ),
                        path=_relative(path, hub_root),
                    )
                )

    # --- crosswalk seeds against the reference seed they map to (ERROR, DD-257) ----------
    findings.extend(
        _crosswalk_findings(
            seed_entries,
            {path.stem: path for path in reversed(seed_paths)},
            model_stems,
            hub_root,
        )
    )
    return findings


#: ``ref('name')`` / ``ref("name")`` as a dbt ``relationships`` test's ``to:`` value.
_REF_CALL = re.compile(r"""^\s*ref\(\s*['"]([^'"]+)['"]\s*\)\s*$""")


def _seed_column_values(path: Path, column: str) -> list[tuple[int, str]] | None:
    """``(line, value)`` for every row of *column* in a seed CSV; ``None`` when absent."""
    try:
        reader = csv.DictReader(io.StringIO(path.read_text(encoding="utf-8")))
        if reader.fieldnames is None or column not in reader.fieldnames:
            return None
        return [(index + 2, (row.get(column) or "")) for index, row in enumerate(reader)]
    except (OSError, UnicodeError, csv.Error):
        return None


def _relationships_tests(column: dict) -> list[dict]:
    """The ``relationships`` tests on a seed column, in either dbt spelling.

    dbt reads ``data_tests:`` (and the older ``tests:``); the test's arguments sit directly
    under ``relationships:`` or, from dbt 1.10, under ``relationships: {arguments: ...}``.
    """
    found = []
    for key in ("data_tests", "tests"):
        for test in column.get(key) or []:
            if isinstance(test, dict) and isinstance(test.get("relationships"), dict):
                args = test["relationships"]
                if isinstance(args.get("arguments"), dict):
                    args = args["arguments"]
                found.append(args)
    return found


#: The suffix of a reference list's hub-owned extension seed (DD-257): ``<list>_local``.
_LOCAL_SEED_SUFFIX = "_local"


def _model_reference_seeds(model_path: Path, seed_paths: dict[str, Path]) -> list[str] | None:
    """The seeds a model reads, when it reads nothing but seeds; ``None`` otherwise.

    A hub serves a reference list as Silver sees it, shipped plus local, through a model
    such as ``int_reference__transport_mode_code`` that unions the generated seed with its
    ``_local`` sibling (DD-257). Such a model can be read offline through the seeds it
    ``ref()``\\s. A model that reads a source or another model cannot, and is left to dbt.
    """
    from .compiler.dbt_source import extract_refs, extract_sources

    try:
        text = model_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    refs = extract_refs(text)
    sources = extract_sources(text)
    if not refs or sources.pairs or sources.unparsed or not refs <= set(seed_paths):
        return None
    return sorted(refs)


def _crosswalk_findings(
    seed_entries: list[tuple[Path, dict]],
    seed_paths: dict[str, Path],
    model_paths: dict[str, Path],
    hub_root: Path,
) -> list[DbtContractFinding]:
    """Check crosswalk seeds against the reference list their ``relationships`` test names.

    A crosswalk maps one source system's codes to a reference list's codes (DD-257). Its
    docs declare the target the dbt way, so dbt checks it at build time too::

        columns:
          - name: rec19_code
            data_tests:
              - relationships: {to: "ref('int_reference__transport_mode_code')", field: code}

    Every non-empty value must occur in the list's *field* column. An empty cell is a code
    left unmapped on purpose, which dbt's ``relationships`` test also ignores. The list is
    read offline (#1156):

    - a target that is an authored seed is read with its ``<target>_local`` extension seed,
      since the governed list is shipped plus local. A code found only in the extension
      passes, but dbt's test against the generated seed alone would fail at build, so it is
      reported as ``crosswalk-targets-shipped-only``;
    - a target that is a model is read through the seeds it ``ref()``\\s when it reads
      nothing but seeds, the shape of a list's union model. Any other model is left to dbt.
    """
    findings: list[DbtContractFinding] = []
    for docs_path, entry in seed_entries:
        name = entry.get("name")
        if not isinstance(name, str) or name not in seed_paths:
            continue
        for column in entry.get("columns") or []:
            if not isinstance(column, dict) or not isinstance(column.get("name"), str):
                continue
            for args in _relationships_tests(column):
                match = _REF_CALL.match(str(args.get("to") or ""))
                target_field = args.get("field")
                if match is None or not isinstance(target_field, str):
                    continue
                target = match.group(1)
                where = f"{name}.{column['name']} → {target}.{target_field}"
                local = f"{target}{_LOCAL_SEED_SUFFIX}"
                if target in seed_paths:
                    list_seeds = [target] + ([local] if local in seed_paths else [])
                elif target in model_paths:
                    list_seeds = _model_reference_seeds(model_paths[target], seed_paths)
                    if list_seeds is None:
                        continue
                else:
                    findings.append(
                        DbtContractFinding(
                            code="dbt-contract.crosswalk-unresolved",
                            severity=SEVERITY_WARNING,
                            message=(
                                f"{where}: the relationships test names {target!r}, which "
                                "is no authored seed or model, so dbt cannot resolve it"
                            ),
                            path=_relative(docs_path, hub_root),
                            model=name,
                        )
                    )
                    continue
                values = _seed_column_values(seed_paths[name], column["name"])
                allowed_by_seed = {
                    seed: _seed_column_values(seed_paths[seed], target_field)
                    for seed in list_seeds
                }
                lacking = [seed for seed, rows in allowed_by_seed.items() if rows is None]
                if lacking and target not in seed_paths:
                    # A model may rename the column it reads; only dbt can check it then.
                    continue
                if values is None or lacking:
                    missing = (
                        f"{name}.csv has no column {column['name']!r}"
                        if values is None
                        else f"{lacking[0]}.csv has no column {target_field!r}"
                    )
                    findings.append(
                        DbtContractFinding(
                            code="dbt-contract.crosswalk-unresolved",
                            severity=SEVERITY_WARNING,
                            message=f"{where}: {missing}, so the crosswalk cannot be checked",
                            path=_relative(docs_path, hub_root),
                            model=name,
                        )
                    )
                    continue
                known_by_seed = {
                    seed: {value for _, value in rows or []}
                    for seed, rows in allowed_by_seed.items()
                }
                known = set().union(*known_by_seed.values())
                read = " + ".join(f"{seed}.{target_field}" for seed in list_seeds)
                unknown = [(line, value) for line, value in values if value and value not in known]
                if unknown:
                    findings.append(
                        DbtContractFinding(
                            code="dbt-contract.crosswalk-unknown-code",
                            severity=SEVERITY_ERROR,
                            message=(
                                f"{where}: {_shown_codes(unknown)} not found in {read}. A code "
                                "the crosswalk maps to must exist in the reference list; leave "
                                "the cell empty for a code that is unmapped on purpose"
                            ),
                            path=_relative(seed_paths[name], hub_root),
                            model=name,
                        )
                    )
                local_only = [
                    (line, value)
                    for line, value in values
                    if value
                    and target in seed_paths
                    and value not in known_by_seed[target]
                    and value in known_by_seed.get(local, set())
                ]
                if local_only:
                    findings.append(
                        DbtContractFinding(
                            code="dbt-contract.crosswalk-targets-shipped-only",
                            severity=SEVERITY_WARNING,
                            message=(
                                f"{where}: {_shown_codes(local_only)} exist only in {local}, "
                                f"so dbt's relationships test against ref('{target}') fails at "
                                "build. Point the test at the model that unions the list with "
                                f"its extension (such as int_reference__{target}), the list as Silver "
                                "sees it"
                            ),
                            path=_relative(docs_path, hub_root),
                            model=name,
                        )
                    )
    return findings


def _shown_codes(rows: list[tuple[int, str]]) -> str:
    """At most five ``'code' (line n)`` mentions, with a count of the rest."""
    shown = ", ".join(f"{value!r} (line {line})" for line, value in rows[:5])
    return shown + (f" and {len(rows) - 5} more" if len(rows) > 5 else "")


def _per_column_not_null_findings(scan, hub_root: Path) -> list[DbtContractFinding]:
    """Advise one model-level null test where a model runs one query per column (DD-271).

    Advice, not a rule: a `not_null` per column checks the same thing, only at the cost of
    one warehouse query each, which on a wide table is most of a dbt build's test time. The
    compiler reads `kairos_not_null_columns` as declaring its columns not null, so moving
    them changes nothing in Silver.
    """
    findings: list[DbtContractFinding] = []
    for model in scan.models:
        names = [column.name for column in model.columns if column.plain_not_null_test]
        if len(names) < 2:
            continue
        findings.append(
            DbtContractFinding(
                code="dbt-contract.not-null-per-column",
                severity=SEVERITY_WARNING,
                message=(
                    f"contracted model {model.name!r} has {len(names)} not_null column tests, "
                    "and dbt runs one warehouse query for each. List those columns in one "
                    f"model-level test instead: data_tests: [{{{NOT_NULL_COLUMNS_TEST}: "
                    f"{{arguments: {{columns: [{', '.join(names)}]}}}}}}], and remove the "
                    "column tests. It checks the same columns in one query."
                ),
                path=_relative(model.properties_path, hub_root),
                model=model.name,
            )
        )
    return findings


def run_dbt_contract_lint(
    hub_root: Path,
    *,
    resolve_target_class: ClassResolver | None = None,
) -> DbtContractLintReport:
    """Lint every hand-authored dbt properties document under the hub's transforms tree.

    *resolve_target_class* answers "does this class IRI exist in the hub's ontology import
    closure?". It is injected rather than imported so this module stays free of the ontology
    loader's cost and of its failure modes -- a hub whose ontologies do not parse should still
    get the structural half of this lint. ``None`` skips the check and records a note, so an
    empty findings list is never mistaken for "target classes verified".
    """

    hub_root = Path(hub_root)
    transforms_dir = hub_root / "integration" / "transforms" / "dbt"
    findings: list[DbtContractFinding] = []
    notes: list[str] = []

    if not (transforms_dir / "models").is_dir():
        # #586 stage b: a seeds-only hub *does* have authored transform content, and
        # reporting transforms_present=False for it told the author "nothing authored yet"
        # about a tree they had just written. `scan_dbt_contracts` still needs models/, so
        # the seed checks run standalone here.
        seed_findings = _seed_findings(transforms_dir, hub_root)
        if not _authored_seed_csvs(transforms_dir):
            return DbtContractLintReport(
                transforms_present=False,
                notes=(
                    f"no hand-authored dbt models directory at "
                    f"{_relative(transforms_dir / 'models', hub_root)}; nothing to lint.",
                ),
            )
        seed_findings.sort(key=lambda item: (item.severity != SEVERITY_ERROR, item.path, item.code))
        return DbtContractLintReport(
            findings=tuple(seed_findings),
            notes=(
                f"no hand-authored dbt models directory at "
                f"{_relative(transforms_dir / 'models', hub_root)}; only authored seeds were "
                "linted.",
            ),
        )

    try:
        scan = scan_dbt_contracts(transforms_dir, hub_root)
    except DbtContractError as exc:
        return DbtContractLintReport(
            findings=(
                DbtContractFinding(
                    code="dbt-contract.transforms-unresolved",
                    severity=SEVERITY_ERROR,
                    message=str(exc),
                    path=_relative(transforms_dir, hub_root),
                ),
            ),
        )

    # --- Unconfirmed scaffold sentinels ----------------------------------------------------
    # Reported first, and from the *raw* inventory, because every sentinel is also
    # structurally invalid -- so this has to pre-empt the parse error below rather than
    # duplicate it. One root cause, one finding, and the actionable message wins.
    sentinel_models: set[str] = set()
    for stub in scan.inventory:
        unconfirmed = _sentinel_fields(stub.kairos_meta)
        if not unconfirmed:
            continue
        sentinel_models.add(stub.name)
        findings.append(
            DbtContractFinding(
                code="dbt-contract.unconfirmed-sentinel",
                severity=SEVERITY_ERROR,
                message=(
                    f"meta.kairos still holds scaffold placeholder(s) for "
                    f"{', '.join(unconfirmed)}; replace them with the confirmed values before "
                    "binding this model"
                ),
                path=_relative(stub.properties_path, hub_root),
                model=stub.name,
            )
        )

    # --- Contract parse failures (meta.kairos completeness, grain_key subset of columns,
    # --- config.contract.enforced, approved packages/macros, unique SQL pairing) -----------
    # #504 items 2, 4 and 6 are exactly what dbt_contracts._parse_contract already enforces;
    # the lint's job is to surface all of them at once rather than the first.
    for issue in scan.errors:
        if issue.model and issue.model in sentinel_models:
            continue  # already reported, more usefully, as an unconfirmed sentinel
        findings.append(
            DbtContractFinding(
                code="dbt-contract.invalid",
                severity=SEVERITY_ERROR,
                message=issue.message,
                path=_relative(issue.path, hub_root),
                model=issue.model or None,
            )
        )

    # --- item 5: virtual_source_iri uniqueness across every contracted model ---------------
    # The hub-wide half of issue #503. `compile --check` can only ever see one domain's
    # bindings, so this is the authoritative check and the compiler's message points here.
    by_iri: dict[str, list[DbtContractModel]] = {}
    for model in scan.models:
        by_iri.setdefault(model.virtual_source_iri, []).append(model)
    for iri, claimants in sorted(by_iri.items()):
        if len(claimants) < 2:
            continue
        names = ", ".join(sorted(model.name for model in claimants))
        for model in claimants:
            findings.append(
                DbtContractFinding(
                    code="dbt-contract.virtual-source-duplicate",
                    severity=SEVERITY_ERROR,
                    message=(
                        f"virtual_source_iri {iri!r} is declared by {len(claimants)} contracted "
                        f"models ({names}); it identifies one model's output, so each needs "
                        "its own."
                    ),
                    path=_relative(model.properties_path, hub_root),
                    model=model.name,
                )
            )

    # --- item 3: target_class resolves in the hub's ontology import closure ----------------
    if resolve_target_class is None:
        notes.append(
            "target_class resolution was not run (no ontology closure available); "
            "meta.kairos.target_class was checked for IRI shape only."
        )
    else:
        for model in scan.models:
            if is_scaffold_placeholder_text(model.target_class):
                continue  # reported as an unconfirmed sentinel below, not as a bad IRI
            if not resolve_target_class(model.target_class):
                findings.append(
                    DbtContractFinding(
                        code="dbt-contract.target-class-unresolved",
                        severity=SEVERITY_ERROR,
                        message=(
                            f"meta.kairos.target_class {model.target_class!r} does not resolve "
                            "to a class in the hub's ontology import closure"
                        ),
                        path=_relative(model.properties_path, hub_root),
                        model=model.name,
                    )
                )

    # --- items 7 and 8: layering conventions (warnings) -------------------------------------
    for stub in scan.inventory:
        if stub.name.startswith(_STAGE_PREFIX) and stub.has_kairos_meta:
            findings.append(
                DbtContractFinding(
                    code="dbt-contract.stage-declares-kairos-meta",
                    severity=SEVERITY_WARNING,
                    message=(
                        f"staging model {stub.name!r} declares a meta.kairos block; a stage is "
                        "internal to one hand-authored transform and is never a bindable "
                        "virtual source. Move the block to the int_ model it feeds."
                    ),
                    path=_relative(stub.properties_path, hub_root),
                    model=stub.name,
                )
            )
        is_intermediate = any(
            stub.name.startswith(prefix) for prefix in _INTERMEDIATE_PREFIXES
        ) and not stub.name.startswith(_STAGE_PREFIX)
        if is_intermediate and not stub.has_kairos_meta:
            findings.append(
                DbtContractFinding(
                    code="dbt-contract.intermediate-missing-kairos-meta",
                    severity=SEVERITY_WARNING,
                    message=(
                        f"intermediate model {stub.name!r} has no meta.kairos block, so no "
                        "EntityBinding can select it via source.dbtModel. Add one, or rename "
                        "it to stg_* if it is an internal stage."
                    ),
                    path=_relative(stub.properties_path, hub_root),
                    model=stub.name,
                )
            )

    # --- unreferenced contracted models (warning) ------------------------------------------
    bound = _bound_dbt_model_names(hub_root)
    for model in scan.models:
        if model.name not in bound:
            findings.append(
                DbtContractFinding(
                    code="dbt-contract.model-unbound",
                    severity=SEVERITY_WARNING,
                    message=(
                        f"contracted model {model.name!r} is not selected by any EntityBinding's "
                        "source.dbtModel; its contract is validated but nothing consumes it yet."
                    ),
                    path=_relative(model.properties_path, hub_root),
                    model=model.name,
                )
            )

    findings.extend(_per_column_not_null_findings(scan, hub_root))
    # --- adapter dialect rules over the authored SQL (DD-215) ------------------------------
    findings.extend(_dialect_findings(scan, hub_root))
    # --- the stg_ / int_<source>__ / int_merged__ layering rule (#949) ----------------------
    findings.extend(_layering_findings(transforms_dir, hub_root))
    findings.extend(_clock_read_findings(transforms_dir, hub_root))
    findings.extend(_uncastable_findings(scan, hub_root))

    # --- authored seeds (#586 stage b) -----------------------------------------------------
    findings.extend(_seed_findings(transforms_dir, hub_root))

    findings.sort(key=lambda item: (item.severity != SEVERITY_ERROR, item.path, item.code))
    return DbtContractLintReport(
        findings=tuple(findings),
        contracted_models=tuple(model.name for model in scan.models),
        scanned_documents=len({stub.properties_path for stub in scan.inventory}),
        notes=tuple(notes),
    )
