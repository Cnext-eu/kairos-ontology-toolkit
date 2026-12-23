# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Focused resolution of contracted dbt models as v5 compiler source symbols."""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

from .. import yaml_io
from ..dbt_contracts import SUPPORTED_ADAPTERS, canonical_adapters, combined_not_null_columns
from ..projections.dbt.policy_normalize import _source_type
from .adapter import ResolvedColumn, ResolvedRelation
from .bindings import EntityBinding
from .result import CompileDiagnostic, CompileError, SourceLocation

#: Distinct SQL texts the scanners below remember (#1221). ``compile --all`` reads the same
#: model SQL through five consumers per domain -- scope resolution, the dependency walk,
#: bound columns, bound relations and the plan-time closure -- and on a 17-domain hub that
#: was 14,675 hand-scans of a few hundred files. The functions are pure in their text and
#: return immutable values (``str``, ``frozenset``, frozen :class:`SourceExtraction`), so the
#: text is the whole key: an edited file is different text, nothing can go stale, and no
#: reset hook is needed. The bound keeps a long-lived process (the MCP server) from growing
#: without limit.
_SQL_TEXT_CACHE_SIZE = 2048

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
#: Single-argument ``ref('model')`` calls in authored contracted SQL. Public because the
#: compiler's plan-time closure walk (``kernel.py``) and lineage tracing
#: (``dbt_lineage.py``) must select dependencies with exactly the same rule this
#: resolution-time walk uses; prefer :func:`extract_refs`, which also strips Jinja
#: comments first. ``dbt_bundle.py``/``dbt_validation.py`` keep their own regexes
#: **permanently** (#586 stage b evaluated merging them and declined): this is a
#: *selection* rule that must mirror dbt's own resolution -- case-sensitive, because Jinja
#: is, and single-argument -- while theirs are deliberately over-broad *validation* rules
#: accepting IGNORECASE spellings and two-argument package refs. See the DD amendment for
#: #586 stage (b) for why merging in either direction loses something real. The two do
#: share :func:`strip_jinja_comments`.
REF_RE = re.compile(r"\bref\s*\(\s*['\"]([^'\"]+)['\"]\s*\)")
#: Positional ``source('name', 'table')`` calls with both arguments captured;
#: ``[^'\"]+`` admits dotted table names such as ``DtbBooking.sample``. Prefer
#: :func:`extract_sources`, which also recognizes dbt's keyword form, strips Jinja
#: comments first, and reports calls it could not resolve statically.
SOURCE_RE = re.compile(r"\bsource\s*\(\s*['\"]([^'\"]+)['\"]\s*,\s*['\"]([^'\"]+)['\"]\s*\)")
#: dbt also accepts ``source(source_name='x', table_name='y')`` in either keyword order.
_SOURCE_KW_NAME_FIRST_RE = re.compile(
    r"\bsource\s*\(\s*source_name\s*=\s*['\"]([^'\"]+)['\"]\s*,"
    r"\s*table_name\s*=\s*['\"]([^'\"]+)['\"]\s*\)"
)
_SOURCE_KW_TABLE_FIRST_RE = re.compile(
    r"\bsource\s*\(\s*table_name\s*=\s*['\"]([^'\"]+)['\"]\s*,"
    r"\s*source_name\s*=\s*['\"]([^'\"]+)['\"]\s*\)"
)
#: Every ``source(`` call site, whatever its argument shape. ``\b`` deliberately does not
#: match a macro whose name merely ends in ``source`` (``my_source(``, ``foo_source(``):
#: ``_`` is a word character, so there is no boundary before ``source`` there. Counted
#: against SQL-comment-stripped text (see :func:`strip_sql_comments`), because prose that
#: merely *names* the function is not a call site.
_SOURCE_CALL_RE = re.compile(r"\bsource\s*\(")
_JINJA_COMMENT_RE = re.compile(r"\{#.*?#\}", re.DOTALL)
_TRANSFORMS_PARTS = ("integration", "transforms", "dbt")

#: Author-facing description of what static ``source()`` extraction supports, used by the
#: ``dbt-source.source-unparsed`` diagnostic in both closure walks.
SUPPORTED_SOURCE_FORMS = (
    "supported forms are source('name', 'table') and "
    "source(source_name='name', table_name='table'); dynamic arguments "
    "(var(), variables, string concatenation, macro-generated names) cannot be "
    "resolved at compile time -- pass literal source and table names"
)


def strip_jinja_comments(text: str) -> str:
    """Remove ``{# ... #}`` blocks, which dbt never renders.

    Applied before every ``ref()``/``source()`` extraction so a commented-out call can
    never create a phantom dependency or a false blocking source diagnostic.
    """
    return _JINJA_COMMENT_RE.sub("", text)


@lru_cache(maxsize=_SQL_TEXT_CACHE_SIZE)
def strip_sql_comments(text: str) -> str:
    """Remove ``-- ...`` line comments and ``/* ... */`` blocks, sparing string literals.

    Used **only** to count ``source(`` call sites, never to extract pairs (#939). The
    distinction is not fussiness: dbt renders Jinja before SQL is parsed, so a
    ``{{ source('a', 'b') }}`` written inside a SQL comment still registers a real node
    dependency, and dropping it from :func:`extract_sources`' pairs would emit a project
    whose source is undeclared -- exactly the failure #584 fails closed on. Dropping it
    from the *count* only ever costs a diagnostic.

    That asymmetry is what makes a hand-written scanner safe here. It tracks ``'`` and
    ``"`` so a literal containing ``--`` (``where code = 'A--B'``) is not truncated, and
    skips ``/* ... */`` so an apostrophe in prose (``/* don't */``) cannot leave it
    believing the rest of the file is a string. It does not model backslash escapes or
    dialect-specific dollar quoting; on text they would mis-scan, the worst outcome is a
    call site that goes uncounted, which is the same direction of failure as the bug this
    replaces -- fail open, never a false ``dbt-source.source-unparsed``.
    """
    out: list[str] = []
    index = 0
    length = len(text)
    quote: str | None = None
    while index < length:
        char = text[index]
        if quote is not None:
            # Doubled quotes ('' inside '...') need no special case: the first closes the
            # literal and the second immediately reopens it, which lands on the same state.
            out.append(char)
            if char == quote:
                quote = None
            index += 1
        elif char in "'\"":
            quote = char
            out.append(char)
            index += 1
        elif text.startswith("--", index):
            newline = text.find("\n", index)
            if newline < 0:
                break
            index = newline  # the newline itself survives, so line structure is kept
        elif text.startswith("/*", index):
            end = text.find("*/", index + 2)
            index = length if end < 0 else end + 2
        else:
            out.append(char)
            index += 1
    return "".join(out)


@lru_cache(maxsize=_SQL_TEXT_CACHE_SIZE)
def extract_refs(text: str) -> frozenset[str]:
    """Return the ``ref('<name>')`` targets *text* selects, Jinja comments stripped.

    The single selection authority shared by :func:`_dependency_sql_paths`' filesystem walk
    and ``kernel._dbt_dependency_closures``' plan walk, so the two can never disagree about
    which dependencies a closure has (#586 stage b collapsed the two identical
    ``REF_RE.findall(strip_jinja_comments(...))`` call sites onto this).
    """
    return frozenset(REF_RE.findall(strip_jinja_comments(text)))


#: Keys inside a test definition whose values are prose or metadata, never a dependency.
_TEST_PROSE_KEYS = frozenset({"description", "meta", "docs"})


def _test_strings(value: object) -> list[str]:
    """Every string value in one test definition, prose and metadata keys skipped.

    Covers each spelling dbt accepts: a bare test name, ``{relationships: {to: ...}}``,
    dbt 1.10's ``{relationships: {arguments: {to: ...}}}`` and ``{name:/test_name: ...}``.
    """
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [
            text
            for key, item in value.items()
            if key not in _TEST_PROSE_KEYS
            for text in _test_strings(item)
        ]
    if isinstance(value, list):
        return [text for item in value for text in _test_strings(item)]
    return []


def _entry_test_refs(entry: dict[str, Any]) -> frozenset[str]:
    """The ``ref()`` targets in one properties entry's tests, entry and column level."""
    columns = entry.get("columns")
    holders = (
        [entry, *(column for column in columns if isinstance(column, dict))]
        if isinstance(columns, list)
        else [entry]
    )
    refs: set[str] = set()
    for holder in holders:
        for key in ("data_tests", "tests"):
            tests = holder.get(key)
            if isinstance(tests, list):
                for text in _test_strings(tests):
                    refs |= extract_refs(text)
    return frozenset(refs)


@lru_cache(maxsize=_SQL_TEXT_CACHE_SIZE)
def _properties_entry_refs(text: str) -> tuple[tuple[str, frozenset[str]], ...]:
    try:
        document = yaml_io.safe_load(text)
    except yaml.YAMLError:
        return ()
    if not isinstance(document, dict):
        return ()
    found: dict[str, set[str]] = {}
    for section in ("models", "seeds"):
        entries = document.get(section)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if isinstance(entry, dict) and isinstance(entry.get("name"), str):
                found.setdefault(entry["name"], set()).update(_entry_test_refs(entry))
    return tuple((name, frozenset(refs)) for name, refs in sorted(found.items()) if refs)


def properties_entry_refs(text: str) -> dict[str, frozenset[str]]:
    """Map each ``models:``/``seeds:`` entry a properties document declares to its test refs.

    A ``ref()`` in a published properties document -- a ``relationships`` test's ``to:``,
    or any other generic test argument -- is a dependency of the entry it sits in (#1270):
    dbt disables the test when its target is not in the project. Only string values under
    ``data_tests``/``tests`` count, at entry and column level; YAML comments, descriptions
    and ``meta`` never do. An unparseable document has no entries. Entries without a test
    ``ref()`` are left out. Shared by both closure walks so they agree.
    """
    return dict(_properties_entry_refs(text))


@dataclass(frozen=True, slots=True)
class SourceExtraction:
    """Result of scanning one authored SQL text for ``source()`` calls."""

    #: Distinct ``(source_name, table_name)`` pairs resolved statically.
    pairs: frozenset[tuple[str, str]]
    #: Number of ``source(`` call sites whose arguments could not be resolved.
    unparsed: int


@lru_cache(maxsize=_SQL_TEXT_CACHE_SIZE)
def extract_sources(text: str) -> SourceExtraction:
    """Extract ``source()`` pairs and count the call sites that could not be resolved.

    Recognizes the positional form and dbt's keyword form in either argument order, and
    strips Jinja comments first. The single extraction authority shared by
    ``resolve_scope``'s filesystem walk and the plan-time closure walk, so the two can
    never disagree about which sources a closure reads.

    #584's acceptance criteria require compilation to fail clearly when declarations are
    missing, so this reports *unparsed* call sites rather than skipping them: a
    ``source()`` call the compiler cannot read is exactly the case where no catalog entry
    would be emitted and the generated project would fail offline ``dbt parse`` with no
    compile-time diagnostic at all. Callers turn a non-zero count into
    ``dbt-source.source-unparsed``. Counting matched *spans* (not deduplicated pairs)
    keeps a file that legitimately repeats one identical call from looking unparsed.

    Call sites are counted against text with SQL comments stripped as well (#939). A
    line comment that names the function -- ``-- the two source() calls are written out
    rather than generated`` -- used to count as one unreadable call site, so a model
    whose calls were all literal and all resolved was rejected with a message that named
    a defect it did not have and a fix its author could not apply. Pairs are still
    extracted from Jinja-stripped text only; :func:`strip_sql_comments` explains why the
    two must differ.
    """
    rendered = strip_jinja_comments(text)
    pairs = {(match.group(1), match.group(2)) for match in SOURCE_RE.finditer(rendered)}
    matched = len(SOURCE_RE.findall(rendered))
    for match in _SOURCE_KW_NAME_FIRST_RE.finditer(rendered):
        pairs.add((match.group(1), match.group(2)))
        matched += 1
    for match in _SOURCE_KW_TABLE_FIRST_RE.finditer(rendered):
        pairs.add((match.group(2), match.group(1)))
        matched += 1
    call_sites = len(_SOURCE_CALL_RE.findall(strip_sql_comments(rendered)))
    return SourceExtraction(frozenset(pairs), max(call_sites - matched, 0))


def extract_source_pairs(text: str) -> frozenset[tuple[str, str]]:
    """Return only the statically resolvable ``source()`` pairs.

    For best-effort, non-blocking consumers such as ``dbt_lineage``'s reporting walk;
    compile-path callers use :func:`extract_sources` so unparsed calls fail closed.
    """
    return extract_sources(text).pairs


def _is_absolute_http_iri(value: object) -> bool:
    """Return True when *value* is an absolute ``http(s)://`` IRI with a netloc.

    The same shape rule ``dbt_contracts.py``'s ``_is_http_iri`` applies at bundle time;
    duplicated (rather than imported) because that module's helper takes no non-string
    fast path and this one is called on raw, untrusted YAML values.
    """

    if not isinstance(value, str):
        return False
    parsed = urlparse(value)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def _failure(binding: EntityBinding, code: str, message: str, pointer: str) -> CompileError:
    return CompileError(
        [
            CompileDiagnostic(
                code=code,
                message=message,
                location=SourceLocation(
                    path=binding.source_path or "<binding>",
                    pointer=f"/source/dbtModel/{pointer}",
                ),
            )
        ]
    )


def _resolve_authored_path(
    binding: EntityBinding,
    hub_root: Path,
    authored: str,
    *,
    suffixes: frozenset[str],
    pointer: str,
) -> Path:
    relative = Path(authored)
    if relative.is_absolute() or ".." in relative.parts:
        raise _failure(
            binding,
            "dbt-source.unsafe-path",
            f"dbt {pointer} must be a repository-relative path",
            pointer,
        )
    resolved = (hub_root / relative).resolve()
    transforms = hub_root.joinpath(*_TRANSFORMS_PARTS).resolve()
    models = (transforms / "models").resolve()
    if (
        not resolved.is_relative_to(models)
        or resolved.suffix.lower() not in suffixes
        or not resolved.is_file()
    ):
        raise _failure(
            binding,
            "dbt-source.path-unresolved",
            (
                f"dbt {pointer} must resolve to an existing {sorted(suffixes)} file "
                f"under integration/transforms/dbt/models"
            ),
            pointer,
        )
    return resolved


def _load_contract(binding: EntityBinding, path: Path) -> dict[str, Any]:
    try:
        document = yaml_io.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise _failure(
            binding,
            "dbt-source.contract-invalid",
            f"could not parse dbt output contract: {exc}",
            "contractPath",
        ) from exc
    if not isinstance(document, dict) or document.get("version") != 2:
        raise _failure(
            binding,
            "dbt-source.contract-invalid",
            "authoritative dbt output contract must be a version: 2 mapping",
            "contractPath",
        )
    models = document.get("models")
    if not isinstance(models, list):
        raise _failure(
            binding,
            "dbt-source.contract-invalid",
            "authoritative dbt output contract must declare a models list",
            "contractPath",
        )
    return document


def _record_closure_member(binding: EntityBinding, resolved: dict[str, Path], path: Path) -> bool:
    """Record *path* in the closure under its casefolded stem for collision detection.

    Returns ``False`` when exactly this path is already recorded (the walk skips it).
    Two *different* artifacts whose stems collide case-insensitively raise: dbt models
    and seeds share one ``ref()`` namespace and the emitted-project collision checks are
    case-insensitive, so such a pair could never emit safely.
    """
    key = path.stem.casefold()
    previous = resolved.get(key)
    if previous is None:
        resolved[key] = path
        return True
    if previous != path:
        raise _failure(
            binding,
            "dbt-source.dependency-unresolved",
            (
                f"dbt name {path.stem!r} resolves to more than one authored dependency: "
                f"{previous.name!r} and {path.name!r}"
            ),
            "sqlPath",
        )
    return False


#: Suffixes a seed's optional sibling column-docs document may use, in dbt's own
#: preference order. Shared with ``kernel``'s plan walk via ``SEED_PROPERTIES_SUFFIXES``.
SEED_PROPERTIES_SUFFIXES = (".yml", ".yaml")


def _record_seed_docs(
    binding: EntityBinding, seed_docs: dict[str, Path], seed_path: Path
) -> str | None:
    """Record *seed_path*'s sibling ``<name>.yml``/``.yaml`` column docs, if authored.

    Authoring both spellings for one seed is rejected rather than silently resolved: dbt
    would load both documents and report a duplicate ``seeds:`` entry, and picking one here
    would emit a project that disagrees with the hub. Returns the document's text, so the
    walk can follow the ``ref()`` calls its tests make (#1270).
    """
    matches = [
        candidate
        for suffix in SEED_PROPERTIES_SUFFIXES
        if (candidate := seed_path.with_suffix(suffix)).is_file()
    ]
    if len(matches) > 1:
        raise _failure(
            binding,
            "dbt-source.dependency-ambiguous",
            (
                f"dbt seed {seed_path.stem!r} has more than one column-docs document "
                f"({', '.join(sorted(path.name for path in matches))}); author exactly one"
            ),
            "sqlPath",
        )
    text: str | None = None
    for match in matches:
        try:
            text = match.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise _failure(
                binding,
                "dbt-source.dependency-unresolved",
                (
                    f"could not read dbt seed column-docs document {match}: {exc} "
                    "(seed properties YAML must be UTF-8)"
                ),
                "sqlPath",
            ) from exc
        seed_docs[match.stem.casefold()] = match.resolve()
    return text


def _dependency_sql_paths(
    binding: EntityBinding,
    hub_root: Path,
    selected_path: Path,
) -> tuple[Path, ...]:
    """Resolve the selected model's transitive authored ``ref()`` closure.

    Returns model ``.sql`` paths plus any authored seed ``.csv`` leaves under
    ``integration/transforms/dbt/seeds/`` (#586): a ``ref()`` may target a dbt seed,
    which terminates that branch of the walk (seed CSVs are never text-scanned). A
    selected seed also pulls in its optional sibling ``seeds/<name>.yml``/``.yaml``
    column-docs document (#586 stage b), which is dbt's plain ``seeds:`` properties form
    and never a ``meta.kairos`` contract. ``ref()`` names match authored stems exactly, as
    dbt itself does.

    A ``ref()`` in a test of a recorded model's properties entry (in any
    ``models/**/*.yml``) or of a recorded seed's column docs is an extra edge (#1270):
    published properties travel with their resource, and dbt disables a test whose target
    is not in the project. Such an edge pulls in an authored model or seed exactly as a
    SQL ``ref()`` does; one that matches nothing authored is skipped, because its target
    may be a toolkit-generated Silver model (the plan walk warns when it is not).
    """
    models_dir = hub_root.joinpath(*_TRANSFORMS_PARTS, "models")
    seeds_dir = hub_root.joinpath(*_TRANSFORMS_PARTS, "seeds")
    # One directory scan per walk (not one glob per ref), indexed by the REAL on-disk
    # stem. Keying the index this way makes the exact-match contract dbt itself applies
    # explicit in the data structure, independent of whether the underlying filesystem or
    # glob implementation happens to be case-sensitive.
    model_index: dict[str, tuple[Path, ...]] = {}
    # Test refs per declared model name, unioned over every models properties document.
    model_properties_refs: dict[str, set[str]] = {}
    if models_dir.is_dir():
        for model_path in sorted(models_dir.rglob("*.sql")):
            model_index[model_path.stem] = (*model_index.get(model_path.stem, ()), model_path)
        for properties_path in sorted(models_dir.rglob("*")):
            if properties_path.suffix.lower() not in SEED_PROPERTIES_SUFFIXES:
                continue
            try:
                properties_text = properties_path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                continue
            for name, refs in properties_entry_refs(properties_text).items():
                model_properties_refs.setdefault(name, set()).update(refs)
    seed_index: dict[str, tuple[Path, ...]] = {}
    if seeds_dir.is_dir():
        for seed_path in sorted(seeds_dir.rglob("*.csv")):
            seed_index[seed_path.stem] = (*seed_index.get(seed_path.stem, ()), seed_path)
    resolved: dict[str, Path] = {}
    # Seed column-docs YAML is kept OUT of `resolved`: it shares its seed's stem, and
    # `resolved` is stem-keyed precisely to catch two *resources* claiming one dbt name.
    # A properties document is not a resource -- the CSV owns the name, the YAML describes
    # it -- so the pair must not read as a collision.
    seed_docs: dict[str, Path] = {}
    pending = [selected_path]

    def record_seed(seed_path: Path) -> None:
        if not _record_closure_member(binding, resolved, seed_path):
            return
        # Seed CSVs are never scanned for refs, but their bytes ARE carried on the plan and
        # emitted, so an unreadable/undecodable seed (e.g. a cp1252 Excel export) must fail
        # here as a binding diagnostic rather than crash provenance collection later.
        try:
            seed_path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise _failure(
                binding,
                "dbt-source.dependency-unresolved",
                (
                    f"could not read dbt seed dependency {seed_path}: {exc} "
                    "(seed CSVs must be UTF-8)"
                ),
                "sqlPath",
            ) from exc
        docs_text = _record_seed_docs(binding, seed_docs, seed_path)
        if docs_text is not None:
            for ref_name in sorted(properties_entry_refs(docs_text).get(seed_path.stem, ())):
                resolve(ref_name, from_properties=True)

    def resolve(ref_name: str, *, from_properties: bool) -> None:
        sql_matches = model_index.get(ref_name, ())
        seed_matches = seed_index.get(ref_name, ())
        if sql_matches and seed_matches:
            raise _failure(
                binding,
                "dbt-source.dependency-ambiguous",
                (
                    f"dbt ref({ref_name!r}) resolves to both an authored model SQL file "
                    "and an authored seed CSV file; dbt model and seed names share one "
                    "namespace, so rename one of them"
                ),
                "sqlPath",
            )
        if len(sql_matches) == 1:
            pending.append(sql_matches[0].resolve())
            return
        if len(seed_matches) == 1:
            record_seed(seed_matches[0].resolve())
            return
        if from_properties and not sql_matches and not seed_matches:
            # Nothing authored: possibly a generated Silver model, which the plan walk
            # checks against the generated artifacts.
            return
        raise _failure(
            binding,
            "dbt-source.dependency-unresolved",
            (
                f"dbt ref({ref_name!r}) must resolve to exactly one authored SQL file "
                "under integration/transforms/dbt/models or exactly one authored seed "
                "CSV file under integration/transforms/dbt/seeds (names match "
                "case-exactly)"
            ),
            "sqlPath",
        )

    while pending:
        path = pending.pop()
        if not _record_closure_member(binding, resolved, path):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise _failure(
                binding,
                "dbt-source.dependency-unresolved",
                f"could not read dbt SQL dependency {path}: {exc}",
                "sqlPath",
            ) from exc
        if extract_sources(text).unparsed:
            # #584 fails closed on a source() call it cannot read rather than emitting a
            # project with an undeclared source. Checked here (and in the plan walk) so
            # both closure walks share one verdict.
            raise _failure(
                binding,
                "dbt-source.source-unparsed",
                (
                    f"dbt SQL dependency {path.name} contains a source() call whose "
                    f"arguments could not be resolved statically: {SUPPORTED_SOURCE_FORMS}"
                ),
                "sqlPath",
            )
        for ref_name in sorted(extract_refs(text)):
            resolve(ref_name, from_properties=False)
        for ref_name in sorted(model_properties_refs.get(path.stem, ())):
            resolve(ref_name, from_properties=True)
    return tuple(
        sorted(
            (*resolved.values(), *seed_docs.values()),
            key=lambda path: path.as_posix(),
        )
    )


def resolve_dbt_model_dependency_paths(
    binding: EntityBinding, hub_root: str | Path
) -> tuple[Path, ...]:
    """Return the selected contracted model's validated transitive SQL closure."""
    model_ref = binding.source.dbt_model
    if model_ref is None:
        raise _failure(
            binding,
            "dbt-source.missing",
            "binding does not select source.dbtModel",
            "name",
        )
    root = Path(hub_root).resolve()
    selected_path = _resolve_authored_path(
        binding,
        root,
        model_ref.sql_path,
        suffixes=frozenset({".sql"}),
        pointer="sqlPath",
    )
    return _dependency_sql_paths(binding, root, selected_path)


def _selected_model(binding: EntityBinding, document: dict[str, Any]) -> dict[str, Any]:
    model_ref = binding.source.dbt_model
    assert model_ref is not None
    matches = [
        model
        for model in document["models"]
        if isinstance(model, dict) and model.get("name") == model_ref.name
    ]
    if len(matches) != 1:
        raise _failure(
            binding,
            "dbt-source.model-unresolved",
            (
                f"dbt model {model_ref.name!r} must occur exactly once in its "
                "authoritative output contract"
            ),
            "name",
        )
    return matches[0]


def _contract_columns(
    binding: EntityBinding, model: dict[str, Any], grain_key: tuple[str, ...]
) -> tuple[ResolvedColumn, ...]:
    raw_columns = model.get("columns")
    if not isinstance(raw_columns, list) or not raw_columns:
        raise _failure(
            binding,
            "dbt-source.columns-invalid",
            "authoritative dbt output contract must declare non-empty output columns",
            "contractPath",
        )
    columns: list[ResolvedColumn] = []
    seen: set[str] = set()
    # DD-271: a model-level `kairos_not_null_columns` declares its columns not null exactly
    # as a `not_null` test on each would.
    combined = combined_not_null_columns(model)
    for index, raw in enumerate(raw_columns):
        if not isinstance(raw, dict):
            raise _failure(
                binding,
                "dbt-source.columns-invalid",
                f"dbt output column {index} must be a mapping",
                "contractPath",
            )
        name = raw.get("name")
        data_type = raw.get("data_type")
        if not isinstance(name, str) or not _IDENTIFIER.fullmatch(name) or name.casefold() in seen:
            raise _failure(
                binding,
                "dbt-source.columns-invalid",
                f"dbt output column {index} has a missing, invalid, or duplicate name",
                "contractPath",
            )
        if not isinstance(data_type, str) or _source_type(data_type) is None:
            raise _failure(
                binding,
                "dbt-source.type-invalid",
                f"dbt output column {name!r} has unsupported data_type {data_type!r}",
                "contractPath",
            )
        seen.add(name.casefold())
        tests = raw.get("data_tests", raw.get("tests", []))
        constraints = raw.get("constraints", [])
        if not isinstance(tests, list) or not isinstance(constraints, list):
            raise _failure(
                binding,
                "dbt-source.columns-invalid",
                f"dbt output column {name!r} tests and constraints must be lists",
                "contractPath",
            )
        declared_not_null = (
            name in combined
            or any(
                test == "not_null" or (isinstance(test, dict) and "not_null" in test)
                for test in tests
            )
            or any(
                isinstance(constraint, dict) and constraint.get("type") == "not_null"
                for constraint in constraints
            )
        )
        columns.append(
            ResolvedColumn(
                name=name,
                data_type=data_type,
                nullable=name not in grain_key and not declared_not_null,
                is_primary_key=name in grain_key,
            )
        )
    return tuple(columns)


def _kairos_meta(binding: EntityBinding, model: dict[str, Any]) -> dict[str, Any]:
    config = model.get("config")
    if (
        not isinstance(config, dict)
        or not isinstance(config.get("contract"), dict)
        or config["contract"].get("enforced") is not True
    ):
        raise _failure(
            binding,
            "dbt-source.contract-not-enforced",
            "selected dbt model must set config.contract.enforced: true",
            "contractPath",
        )
    meta = model.get("meta")
    kairos = meta.get("kairos") if isinstance(meta, dict) else None
    if not isinstance(kairos, dict):
        raise _failure(
            binding,
            "dbt-source.contract-invalid",
            "selected dbt model must declare meta.kairos output metadata",
            "contractPath",
        )
    return kairos


def resolve_dbt_model_source(
    binding: EntityBinding,
    hub_root: str | Path,
    *,
    dependency_paths: tuple[Path, ...] | None = None,
) -> ResolvedRelation:
    """Resolve one ``source.dbtModel`` to an adapter-compatible source relation.

    Resolution is intentionally independent of transformation candidate, synchronization, and
    execution-evidence registries. The binding's explicit SQL/YAML paths select one ordinary dbt
    model and its enforced physical output contract.

    *dependency_paths*, when the caller has already resolved the model's transitive SQL
    closure via :func:`resolve_dbt_model_dependency_paths`, skips repeating that walk here
    purely for its validation side effect.
    """

    model_ref = binding.source.dbt_model
    if model_ref is None:
        raise _failure(
            binding,
            "dbt-source.missing",
            "binding does not select source.dbtModel",
            "name",
        )
    root = Path(hub_root).resolve()
    sql_path = _resolve_authored_path(
        binding,
        root,
        model_ref.sql_path,
        suffixes=frozenset({".sql"}),
        pointer="sqlPath",
    )
    if dependency_paths is None:
        _dependency_sql_paths(binding, root, sql_path)
    contract_path = _resolve_authored_path(
        binding,
        root,
        model_ref.contract_path,
        suffixes=frozenset({".yml", ".yaml"}),
        pointer="contractPath",
    )
    if sql_path.stem != model_ref.name:
        raise _failure(
            binding,
            "dbt-source.model-unresolved",
            f"dbt sqlPath must name selected model {model_ref.name!r}",
            "sqlPath",
        )

    model = _selected_model(binding, _load_contract(binding, contract_path))
    kairos = _kairos_meta(binding, model)
    # Issue #397: this is the same meta.kairos.supported_adapters rule dbt_contracts.py's
    # stricter, bundle-time _parse_contract() already enforces (SUPPORTED_ADAPTERS
    # imported from there to avoid drift) — checking it here at compile time closes the
    # gap where a malformed contract passed `compile --check`/`--emit` and was only
    # caught later, by a separate tool, during `generate`/bundling.
    supported_adapters = kairos.get("supported_adapters")
    if (
        not isinstance(supported_adapters, list)
        or not supported_adapters
        or any(not isinstance(item, str) or not item.strip() for item in supported_adapters)
        or len(set(supported_adapters)) != len(supported_adapters)
        or canonical_adapters(supported_adapters) is None
    ):
        raise _failure(
            binding,
            "dbt-source.contract-invalid",
            "selected dbt model must declare a non-empty, valid "
            f"meta.kairos.supported_adapters (one or more of {sorted(SUPPORTED_ADAPTERS)})",
            "contractPath",
        )
    grain = kairos.get("grain")
    grain_key = kairos.get("grain_key")
    if not isinstance(grain, str) or not grain.strip():
        raise _failure(
            binding,
            "dbt-source.grain-invalid",
            "selected dbt model must declare a non-empty meta.kairos.grain",
            "contractPath",
        )
    if (
        not isinstance(grain_key, list)
        or not grain_key
        or any(not isinstance(item, str) or not item for item in grain_key)
        or len(set(grain_key)) != len(grain_key)
    ):
        raise _failure(
            binding,
            "dbt-source.grain-invalid",
            "selected dbt model must declare a unique, non-empty meta.kairos.grain_key",
            "contractPath",
        )
    contracted_key = tuple(grain_key)
    columns = _contract_columns(binding, model, contracted_key)
    names = {column.name for column in columns}
    if not set(contracted_key) <= names:
        raise _failure(
            binding,
            "dbt-source.grain-invalid",
            "dbt grain_key must contain only contracted output columns",
            "contractPath",
        )
    if binding.grain.columns != contracted_key:
        raise _failure(
            binding,
            "dbt-source.grain-mismatch",
            "EntityBinding grain columns must exactly match the contracted dbt grain_key",
            "contractPath",
        )
    if binding.identity.source_key != contracted_key:
        raise _failure(
            binding,
            "dbt-source.identity-mismatch",
            "EntityBinding sourceKey must exactly match the contracted dbt grain_key",
            "contractPath",
        )

    virtual_iri = kairos.get("virtual_source_iri")
    if not _is_absolute_http_iri(virtual_iri):
        raise _failure(
            binding,
            "dbt-source.contract-invalid",
            "selected dbt model must declare an absolute HTTP(S) virtual_source_iri",
            "contractPath",
        )
    # Issue #503: target_class was declared by the contract, written as a
    # `<CONFIRM_TARGET_CLASS>` sentinel by `scaffold-staging`, and required by
    # `dbt_contracts.py`'s bundle-time `_parse_contract` -- but never read here, so an
    # unconfirmed sentinel (or a plain typo) sailed through `compile --check`. Shape is
    # enforced here; the binding-vs-contract *identity* comparison needs a resolved class
    # URI and therefore lives in `validate_contract_target_class` below.
    target_class = kairos.get("target_class")
    if not _is_absolute_http_iri(target_class):
        raise _failure(
            binding,
            "dbt-source.contract-invalid",
            "selected dbt model must declare an absolute HTTP(S) meta.kairos.target_class",
            "contractPath",
        )
    assert isinstance(target_class, str)
    return ResolvedRelation(
        ref=model_ref.name,
        uri=virtual_iri,
        system_label="dbt",
        table_name=model_ref.name,
        columns=columns,
        database="",
        schema="",
        connection_type="dbt",
        system_uri=f"{virtual_iri}/source-system",
        target_class=target_class,
    )


def contract_target_class(binding: EntityBinding, hub_root: str | Path) -> str:
    """Return the selected dbt model's ``meta.kairos.target_class``.

    Re-reads the authoritative contract through the same helpers
    :func:`resolve_dbt_model_source` uses, so the two can never disagree about *which*
    model a binding selects. Callers are expected to have already run
    :func:`resolve_dbt_model_source` (the compiler does, immediately before), which is what
    guarantees the value is present and IRI-shaped -- the shape check is repeated here only
    so this function is safe to call standalone.
    """

    model_ref = binding.source.dbt_model
    if model_ref is None:
        raise _failure(
            binding,
            "dbt-source.missing",
            "binding does not select source.dbtModel",
            "name",
        )
    contract_path = _resolve_authored_path(
        binding,
        Path(hub_root).resolve(),
        model_ref.contract_path,
        suffixes=frozenset({".yml", ".yaml"}),
        pointer="contractPath",
    )
    kairos = _kairos_meta(binding, _selected_model(binding, _load_contract(binding, contract_path)))
    target_class = kairos.get("target_class")
    if not _is_absolute_http_iri(target_class):
        raise _failure(
            binding,
            "dbt-source.contract-invalid",
            "selected dbt model must declare an absolute HTTP(S) meta.kairos.target_class",
            "contractPath",
        )
    assert isinstance(target_class, str)
    return target_class


def check_target_class_match(
    binding: EntityBinding, declared_target_class: str, resolved_class_uri: str
) -> None:
    """Raise when *declared_target_class* disagrees with the binding's resolved class.

    Issue #503: the binding's ``target.class`` token and the contract's
    ``meta.kairos.target_class`` IRI are two independent declarations of the same fact, and
    nothing compared them -- a contracted model could claim to produce ``bsp_fin:RevenueLine``
    while the binding mapped its columns onto ``bsp_fin:InvoiceLine``, and the drift only
    surfaced as wrong data. Split out of :func:`validate_contract_target_class` so a caller
    that already has ``declared_target_class`` (e.g. from a ``ResolvedRelation`` computed
    earlier in the same compile) can compare without re-reading the contract file.
    """

    if declared_target_class != resolved_class_uri:
        raise _failure(
            binding,
            "dbt-source.target-mismatch",
            (
                f"EntityBinding target class {resolved_class_uri!r} does not match the "
                f"contracted dbt meta.kairos.target_class {declared_target_class!r}"
            ),
            "contractPath",
        )


def validate_contract_target_class(
    binding: EntityBinding, hub_root: str | Path, resolved_class_uri: str
) -> None:
    """Raise when the binding's resolved target class disagrees with the dbt contract.

    *resolved_class_uri* is the binding's ``target.class`` after prefix/scope resolution,
    which is why this cannot live inside :func:`resolve_dbt_model_source` -- that runs before
    the compiler has a ``ResolutionContext``.
    """

    declared = contract_target_class(binding, hub_root)
    check_target_class_match(binding, declared, resolved_class_uri)
