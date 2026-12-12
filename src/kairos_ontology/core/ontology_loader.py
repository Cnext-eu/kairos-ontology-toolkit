# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Canonical catalog-aware ontology closure loading (DD-103)."""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import tempfile
from collections import deque
from dataclasses import asdict, dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Iterable

from rdflib import Graph, Literal, OWL, RDF, URIRef

from .catalog_utils import CatalogResolver, _get_rdf_format

logger = logging.getLogger(__name__)

# Perf caching for load_ontology (see below). Purely a build cache: keys are content
# hashes or exact input tuples, so a hit can never serve semantically stale data -- a
# miss just falls back to the always-correct full parse. Never treat this as the
# lifecycle/decision state DD-133 forbids persisting; it holds no compile decisions,
# only reparseable RDF and derived diagnostics. --no-cache (compile_cmd) flips this off.
CACHE_ENABLED = True

# Separate from CACHE_ENABLED (which also gates cache *reads*, always safe -- a read
# is passive and never mutates the hub). Writing Tier B's on-disk cache is opt-in and
# defaults to OFF: load_ontology is called from ~35 places, many outside compile_cmd
# (tests, other CLI commands, direct library use) with no business writing into
# whatever directory happens to be passed as identity_root. Only compile_cmd's --emit
# path (the one place DD-133/140 already allow hub writes) turns this on explicitly.
CACHE_WRITE_ENABLED = False


@contextlib.contextmanager
def cache_write_scope(enabled: bool):
    """Temporarily set ``CACHE_WRITE_ENABLED``, restoring the previous value on exit.

    A bare module-level assignment (``ontology_loader.CACHE_WRITE_ENABLED = True``)
    would stay set for every later ``load_ontology`` call in the same process once one
    ``compile --emit`` runs -- including unrelated direct ``compile_domain(...)`` calls
    made by other tests or callers sharing that process, which then write into whatever
    directory they happen to pass, never expecting a write. Scoping the flag to exactly
    the call this context manager wraps, and restoring it afterwards no matter how the
    block exits, is what keeps it safe as global state.
    """
    global CACHE_WRITE_ENABLED
    previous = CACHE_WRITE_ENABLED
    CACHE_WRITE_ENABLED = enabled
    try:
        yield
    finally:
        CACHE_WRITE_ENABLED = previous

#: rdflib store backing each merged closure graph; see ``_load_ontology_uncached``.
CLOSURE_GRAPH_STORE = "SimpleMemory"

# Tier A: in-process memoization of full OntologyLoadResult objects, keyed on every
# load_ontology argument that can change the result. Lives only for this process's
# lifetime -- cleared implicitly on exit, never persisted.
_IN_PROCESS_CACHE: dict[tuple[Any, ...], "OntologyLoadResult"] = {}

# Tier A2: parsed source graphs, keyed on the file's content hash and RDF format (#598).
# Every domain's closure imports the same shared modules, and the reference corpus walk
# loads ~80 closures over one set of files, so without this each file was re-parsed (from
# Tier B's N-Triples, or from Turtle) once per closure that reached it -- 630 parses of
# ~140 files on a 15-domain hub. Content-addressed like Tier B, so a changed file is a miss
# by construction; in-process only, so nothing here outlives the command. The graphs are
# shared read-only: closures copy triples out with ``+=`` and never write back.
_SOURCE_GRAPH_CACHE: dict[tuple[str, str], Graph] = {}


def reset_in_process_caches() -> None:
    """Drop Tier A and A2; for tests and embedders that edit files between loads."""
    _IN_PROCESS_CACHE.clear()
    _SOURCE_GRAPH_CACHE.clear()


class SemanticProfile(str, Enum):
    """Supported ontology interpretation profiles."""

    ASSERTED = "asserted"
    RDFS = "rdfs"
    KAIROS_DESIGN = "kairos-design"
    OWL_RL = "owl-rl"


class ImportRequirement(str, Enum):
    """Whether an import must resolve for a complete closure."""

    REQUIRED = "required"
    OPTIONAL = "optional"


@dataclass(frozen=True)
class OntologyDiagnostic:
    """Structured ontology loading diagnostic."""

    level: str
    code: str
    message: str
    import_uri: str | None = None
    source_path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return a deterministic JSON-compatible representation."""
        return asdict(self)


@dataclass(frozen=True)
class ImportManifestEntry:
    """One parsed source in an ontology import closure."""

    ontology_iri: str | None
    source_path: str
    source_identity: str
    parent_import: str | None
    import_uri: str | None
    import_depth: int
    ontology_version: str | None
    source_sha256: str
    rdf_format: str
    requirement: ImportRequirement

    def to_dict(self) -> dict[str, Any]:
        """Return a deterministic JSON-compatible representation."""
        data = asdict(self)
        data["requirement"] = self.requirement.value
        return data


@dataclass(frozen=True)
class OntologyLoadResult:
    """Complete result of canonical ontology loading."""

    graph: Graph
    manifest: tuple[ImportManifestEntry, ...]
    diagnostics: tuple[OntologyDiagnostic, ...]
    complete: bool
    closure_hash: str
    profile: SemanticProfile
    semantic_index: Any | None = None
    sources: tuple["LoadedOntologySource", ...] = ()

    def warnings(self) -> list[str]:
        """Return warning-level diagnostic messages."""
        return [item.message for item in self.diagnostics if item.level == "warning"]

    def manifest_dicts(self) -> list[dict[str, Any]]:
        """Return manifest records in deterministic order."""
        return [entry.to_dict() for entry in self.manifest]


class OntologyLoadError(RuntimeError):
    """Raised when a required ontology closure cannot be loaded completely."""

    def __init__(self, message: str, result: OntologyLoadResult):
        super().__init__(message)
        self.result = result


@dataclass(frozen=True)
class LoadedOntologySource:
    """A parsed closure source retained for provenance without reparsing."""

    manifest: ImportManifestEntry
    graph: Graph


@dataclass(frozen=True)
class _PendingSource:
    path: Path
    import_uri: str | None
    parent_import: str | None
    depth: int
    requirement: ImportRequirement
    ancestors: tuple[Path, ...]


def _source_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _parse_cache_path(identity_root: Path, digest: str, rdf_format: str) -> Path:
    return identity_root / ".cache" / "ontology-parse" / f"{digest}-{rdf_format}.nt"


def _load_cached_source_graph(identity_root: Path, digest: str, rdf_format: str) -> Graph | None:
    """Return a previously parsed source file's triples, or ``None`` on any miss.

    Tier B: keyed on the file's own content hash (*digest*), so it is airtight by
    construction -- any change to that file's bytes changes the key and guarantees a
    miss, independent of every other file in the closure. Content-addressed filenames
    also make concurrent writers safe without locking: two processes racing to cache the
    same file content write identical bytes to the same path.
    """
    if not CACHE_ENABLED:
        return None
    cache_file = _parse_cache_path(identity_root, digest, rdf_format)
    if not cache_file.is_file():
        return None
    try:
        serialized = cache_file.read_text(encoding="utf-8")
    except OSError as exc:
        logger.warning("Ignoring unreadable ontology parse cache %s: %s", cache_file, exc)
        return None
    graph = Graph()
    try:
        graph.parse(data=serialized, format="nt")
    except Exception as exc:  # noqa: BLE001 - a corrupt cache entry must never break loading
        logger.warning("Ignoring corrupt ontology parse cache %s: %s", cache_file, exc)
        return None
    return graph


def _store_cached_source_graph(
    identity_root: Path, digest: str, rdf_format: str, graph: Graph
) -> None:
    if not CACHE_ENABLED or not CACHE_WRITE_ENABLED:
        return
    cache_file = _parse_cache_path(identity_root, digest, rdf_format)
    # Staged, then renamed into place. A bare write leaves a window in which the file
    # exists but is short, and N-Triples is line-oriented: a reader that arrives mid-write
    # gets a *valid* parse of an incomplete graph, which the reader cannot detect because
    # it only guards against parse errors. That is a silent wrong answer -- a closure
    # missing triples -- rather than a miss, and an interrupted emit is enough to cause it.
    # Content-addressed names make the bytes safe; only the rename makes them visible
    # atomically.
    staged: Path | None = None
    try:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=cache_file.parent,
            prefix=f".{cache_file.name}.",
            suffix=".partial",
            delete=False,
        ) as handle:
            staged = Path(handle.name)
            handle.write(graph.serialize(format="nt"))
        os.replace(staged, cache_file)
        staged = None
    except OSError as exc:
        logger.warning("Could not write ontology parse cache %s: %s", cache_file, exc)
    finally:
        if staged is not None:
            with contextlib.suppress(OSError):
                staged.unlink()


def _manifest_still_fresh(manifest: tuple["ImportManifestEntry", ...]) -> bool:
    """Return whether every manifest member's recorded content hash still matches disk.

    Re-hashing (not re-parsing) every closure file is what makes a Tier A cache hit
    safe: any edit that adds, removes, or changes an import necessarily changes the
    bytes of at least one already-visited file (you cannot add an ``owl:imports``
    triple without editing that file's text), so this check also catches closure
    membership changes, not just in-place content edits.
    """
    for entry in manifest:
        try:
            if _source_hash(Path(entry.source_path)) != entry.source_sha256:
                return False
        except OSError:
            return False
    return True


def _ontology_metadata(graph: Graph) -> tuple[str | None, str | None]:
    ontologies = sorted(
        (
            subject
            for subject in graph.subjects(RDF.type, OWL.Ontology)
            if isinstance(subject, URIRef)
        ),
        key=str,
    )
    if not ontologies:
        return None, None
    ontology = ontologies[0]
    version = graph.value(ontology, OWL.versionInfo)
    if version is None:
        version = graph.value(ontology, OWL.versionIRI)
    return str(ontology), str(version) if version is not None else None


def stable_value(graph, subject, predicate):
    """Return one object for ``(subject, predicate)``, chosen reproducibly (DD-175).

    ``Graph.value()`` returns an *arbitrary* object when a term carries more than
    one: it takes whatever graph iteration yields first, and that order differs
    between processes. Reference-model classes routinely carry several
    ``rdfs:comment`` triples — a local definition plus one pulled in through the
    import closure — so the same class described itself differently on each run.
    That text reaches the alignment prompt verbatim, which made the *prompt*
    unstable; no sampling seed can make an answer reproducible when the question
    changes. Measured on the live catalog: 46 of 2,706 resolved terms changed
    their comment between two consecutive runs.

    Preference order: an ``en`` literal, then any other language-tagged or plain
    literal, ties broken on the lexical value. This is a tie-break, not a merge —
    where several definitions genuinely apply, one is chosen, always the same one.
    """
    objects = list(graph.objects(subject, predicate))
    if not objects:
        return None
    if len(objects) == 1:
        return objects[0]

    def rank(obj):
        lang = getattr(obj, "language", None) if isinstance(obj, Literal) else None
        return (0 if lang == "en" else 1, str(lang or ""), str(obj))

    return min(objects, key=rank)


def _relative_identity(path: Path, identity_root: Path) -> str:
    try:
        return path.resolve().relative_to(identity_root.resolve()).as_posix()
    except ValueError:
        pass
    # Check if the path is inside the reference-models package
    try:
        from kairos_ontology_referencemodels import refmodels_root

        pkg_root = refmodels_root()
        if pkg_root.is_dir():
            try:
                return str(Path("ontology-reference-models") / path.resolve().relative_to(pkg_root.resolve())).replace(
                    "\\", "/"
                )
            except ValueError:
                pass
    except ImportError:
        pass
    return path.name


def _closure_hash(manifest: Iterable[ImportManifestEntry]) -> str:
    records = [
        {
            "identity": entry.source_identity,
            "ontology_iri": entry.ontology_iri,
            "version": entry.ontology_version,
            "sha256": entry.source_sha256,
        }
        for entry in manifest
    ]
    payload = json.dumps(
        sorted(records, key=lambda item: (item["identity"], item["sha256"])),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _empty_result(
    *,
    graph: Graph,
    manifest: list[ImportManifestEntry],
    diagnostics: list[OntologyDiagnostic],
    complete: bool,
    profile: SemanticProfile,
    sources: list[LoadedOntologySource] | None = None,
) -> OntologyLoadResult:
    ordered_manifest = tuple(
        sorted(manifest, key=lambda item: (item.import_depth, item.source_identity))
    )
    ordered_diagnostics = tuple(
        sorted(
            diagnostics,
            key=lambda item: (
                item.code,
                item.import_uri or "",
                item.source_path or "",
                item.message,
            ),
        )
    )
    return OntologyLoadResult(
        graph=graph,
        manifest=ordered_manifest,
        diagnostics=ordered_diagnostics,
        complete=complete,
        closure_hash=_closure_hash(ordered_manifest),
        profile=profile,
        sources=tuple(
            sorted(
                sources or [],
                key=lambda item: (
                    item.manifest.import_depth,
                    item.manifest.source_identity,
                ),
            )
        ),
    )


def load_ontology(
    ontology_path: Path,
    *,
    catalog_path: Path | None = None,
    profile: SemanticProfile | str = SemanticProfile.ASSERTED,
    degraded: bool = False,
    optional_imports: Iterable[str] = (),
    identity_root: Path | None = None,
) -> OntologyLoadResult:
    """Load a complete ontology import closure through one deterministic API.

    Tier A of the compile-perf cache (see module docstring-level comment near
    ``CACHE_ENABLED``): memoizes the full result in-process, keyed on every argument
    that can change it. This is what lets two calls for the same domain ontology within
    one compile invocation (``resolve_scope``'s ``_ontology_symbols`` and
    ``_relationship_target_class`` helpers) share one parse instead of two. A cache hit
    is only trusted after re-hashing every file the cached manifest recorded
    (``_manifest_still_fresh``) -- cheap relative to a Turtle parse, and what makes this
    safe even if a hub file changes between two calls within the same process. Tier B,
    the on-disk per-source-file parse cache, lives inside the uncached implementation
    below.
    """
    optional_materialized = tuple(str(uri) for uri in optional_imports)
    cache_key = None
    if CACHE_ENABLED:
        cache_key = (
            str(Path(ontology_path).resolve()),
            str(Path(catalog_path).resolve()) if catalog_path is not None else None,
            SemanticProfile(profile).value,
            degraded,
            tuple(sorted(optional_materialized)),
            str(Path(identity_root).resolve()) if identity_root is not None else None,
        )
        cached = _IN_PROCESS_CACHE.get(cache_key)
        if cached is not None and _manifest_still_fresh(cached.manifest):
            return cached
    result = _load_ontology_uncached(
        ontology_path,
        catalog_path=catalog_path,
        profile=profile,
        degraded=degraded,
        optional_imports=optional_materialized,
        identity_root=identity_root,
    )
    if cache_key is not None:
        _IN_PROCESS_CACHE[cache_key] = result
    return result


def _load_ontology_uncached(
    ontology_path: Path,
    *,
    catalog_path: Path | None = None,
    profile: SemanticProfile | str = SemanticProfile.ASSERTED,
    degraded: bool = False,
    optional_imports: Iterable[str] = (),
    identity_root: Path | None = None,
) -> OntologyLoadResult:
    """Load a complete ontology import closure through one deterministic API."""
    root_path = Path(ontology_path).resolve()
    if catalog_path is None:
        catalog_path = next(
            (
                parent / "catalog-v001.xml"
                for parent in (root_path.parent, *root_path.parents)
                if (parent / "catalog-v001.xml").is_file()
            ),
            None,
        )
    selected_profile = SemanticProfile(profile)
    optional = frozenset(str(uri) for uri in optional_imports)
    stable_root = (
        Path(identity_root).resolve()
        if identity_root is not None
        else Path(catalog_path).resolve().parent
        if catalog_path is not None
        else root_path.parent
    )

    resolver = CatalogResolver.with_reference_models(Path(catalog_path)) if catalog_path is not None else None
    # The closure graph is only ever filled by copying triples in (``graph += source_graph``)
    # and then queried, so it does not need rdflib's default context-aware ``Memory`` store,
    # whose per-triple context and event bookkeeping was most of the copy cost. On a
    # 17-domain hub the closures copy 1.13M triples per ``compile --all``; ``SimpleMemory``
    # took ``_ontology_symbols`` from 19.9 s to 15.2 s with byte-identical output (#1221).
    # The per-file parse graphs below stay on the default store: rdflib's JSON-LD parser
    # requires a context-aware one. Sharing the copied core across domains is #1224.
    graph = Graph(store=CLOSURE_GRAPH_STORE)
    manifest: list[ImportManifestEntry] = []
    diagnostics: list[OntologyDiagnostic] = []
    sources: list[LoadedOntologySource] = []
    complete = True
    visited_paths: set[Path] = set()
    visited_imports: set[str] = set()
    queue = deque(
        [
            _PendingSource(
                path=root_path,
                import_uri=None,
                parent_import=None,
                depth=0,
                requirement=ImportRequirement.REQUIRED,
                ancestors=(),
            )
        ]
    )

    if resolver is not None:
        diagnostics.extend(
            OntologyDiagnostic(
                level=item["level"],
                code=item.get("code", "catalog_diagnostic"),
                message=item["message"],
            )
            for item in resolver.diagnostics
        )

    while queue:
        pending = queue.popleft()
        path = pending.path.resolve()
        if path in visited_paths:
            continue
        visited_paths.add(path)

        rdf_format = _get_rdf_format(path)
        digest = _source_hash(path)
        memo_key = (digest, rdf_format)
        source_graph = _SOURCE_GRAPH_CACHE.get(memo_key) if CACHE_ENABLED else None
        from_memory = source_graph is not None
        if source_graph is None:
            source_graph = _load_cached_source_graph(stable_root, digest, rdf_format)
        parsed_fresh = source_graph is None
        if source_graph is None:
            source_graph = Graph()
            try:
                source_graph.parse(path, format=rdf_format)
            except Exception as exc:
                complete = False
                code = "root_parse_error" if pending.depth == 0 else "import_parse_error"
                diagnostics.append(
                    OntologyDiagnostic(
                        level="error",
                        code=code,
                        message=f"Error loading {path}: {exc}",
                        import_uri=pending.import_uri,
                        source_path=str(path),
                    )
                )
                if pending.depth == 0 or (
                    pending.requirement is ImportRequirement.REQUIRED and not degraded
                ):
                    result = _empty_result(
                        graph=graph,
                        manifest=manifest,
                        diagnostics=diagnostics,
                        complete=False,
                        profile=selected_profile,
                        sources=sources,
                    )
                    raise OntologyLoadError(diagnostics[-1].message, result) from exc
                continue

        graph += source_graph
        ontology_iri, ontology_version = _ontology_metadata(source_graph)
        identity = (
            ontology_iri or pending.import_uri or f"root:{_relative_identity(path, stable_root)}"
        )
        manifest_entry = ImportManifestEntry(
            ontology_iri=ontology_iri,
            source_path=str(path),
            source_identity=identity,
            parent_import=pending.parent_import,
            import_uri=pending.import_uri,
            import_depth=pending.depth,
            ontology_version=ontology_version,
            source_sha256=digest,
            rdf_format=rdf_format,
            requirement=pending.requirement,
        )
        manifest.append(manifest_entry)
        sources.append(
            LoadedOntologySource(
                manifest=manifest_entry,
                graph=source_graph,
            )
        )
        if parsed_fresh:
            _store_cached_source_graph(stable_root, digest, rdf_format, source_graph)
        elif (
            from_memory
            and CACHE_WRITE_ENABLED
            and not _parse_cache_path(stable_root, digest, rdf_format).is_file()
        ):
            # Parsed earlier in this process for another closure or another hub; Tier B is
            # per hub, so this hub's cache still needs the entry to be warm next time.
            _store_cached_source_graph(stable_root, digest, rdf_format, source_graph)
        if CACHE_ENABLED and not from_memory:
            _SOURCE_GRAPH_CACHE[memo_key] = source_graph

        imports = sorted({str(value) for value in source_graph.objects(predicate=OWL.imports)})
        for import_uri in imports:
            requirement = (
                ImportRequirement.OPTIONAL if import_uri in optional else ImportRequirement.REQUIRED
            )
            if import_uri.startswith("file://"):
                if requirement is ImportRequirement.REQUIRED:
                    complete = False
                diagnostics.append(
                    OntologyDiagnostic(
                        level="warning"
                        if degraded or requirement is ImportRequirement.OPTIONAL
                        else "error",
                        code="unsupported_file_import",
                        message=f"Unsupported file import: {import_uri}",
                        import_uri=import_uri,
                        source_path=str(path),
                    )
                )
                continue

            resolution = resolver.resolve_detailed(import_uri) if resolver else None
            resolved_path = resolution.path.resolve() if resolution and resolution.path else None
            if resolved_path is None or not resolved_path.is_file():
                if requirement is ImportRequirement.REQUIRED:
                    complete = False
                diagnostics.append(
                    OntologyDiagnostic(
                        level="warning"
                        if degraded or requirement is ImportRequirement.OPTIONAL
                        else "error",
                        code="missing_import",
                        message=f"No catalog mapping for required import: {import_uri}",
                        import_uri=import_uri,
                        source_path=str(path),
                    )
                )
                continue

            if resolution and resolution.ambiguous:
                complete = False
                diagnostics.append(
                    OntologyDiagnostic(
                        level="warning" if degraded else "error",
                        code="ambiguous_import",
                        message=(
                            f"Ambiguous catalog resolution for {import_uri}: "
                            + ", ".join(str(item) for item in resolution.candidates)
                        ),
                        import_uri=import_uri,
                        source_path=str(path),
                    )
                )
                if not degraded and requirement is ImportRequirement.REQUIRED:
                    continue

            if resolution and resolution.method == "hash_fallback":
                diagnostics.append(
                    OntologyDiagnostic(
                        level="warning",
                        code="hash_fallback",
                        message=(
                            f"Hash mismatch: owl:imports <{import_uri}> resolved via '#' fallback."
                        ),
                        import_uri=import_uri,
                        source_path=str(resolved_path),
                    )
                )
            if resolution and resolution.method == "rewrite_extension":
                diagnostics.append(
                    OntologyDiagnostic(
                        level="info",
                        code="rewrite_extension",
                        message=(
                            f"Resolved via rewriteURI extension fallback: "
                            f"<{import_uri}> -> {resolved_path}"
                        ),
                        import_uri=import_uri,
                        source_path=str(resolved_path),
                    )
                )

            if resolved_path in pending.ancestors or resolved_path == path:
                diagnostics.append(
                    OntologyDiagnostic(
                        level="warning",
                        code="import_cycle",
                        message=f"Import cycle detected at: {import_uri}",
                        import_uri=import_uri,
                        source_path=str(resolved_path),
                    )
                )
                continue
            if import_uri in visited_imports or resolved_path in visited_paths:
                diagnostics.append(
                    OntologyDiagnostic(
                        level="info",
                        code="duplicate_import",
                        message=f"Import already loaded: {import_uri}",
                        import_uri=import_uri,
                        source_path=str(resolved_path),
                    )
                )
                continue

            visited_imports.add(import_uri)
            queue.append(
                _PendingSource(
                    path=resolved_path,
                    import_uri=import_uri,
                    parent_import=pending.import_uri or ontology_iri,
                    depth=pending.depth + 1,
                    requirement=requirement,
                    ancestors=pending.ancestors + (path,),
                )
            )

    result = _empty_result(
        graph=graph,
        manifest=manifest,
        diagnostics=diagnostics,
        complete=complete,
        profile=selected_profile,
        sources=sources,
    )
    if not complete and not degraded:
        raise OntologyLoadError(
            "Ontology closure is incomplete; rerun with degraded=True only when partial "
            "semantics are explicitly acceptable.",
            result,
        )
    from .semantic_index import build_semantic_index

    return OntologyLoadResult(
        graph=result.graph,
        manifest=result.manifest,
        diagnostics=result.diagnostics,
        complete=result.complete,
        closure_hash=result.closure_hash,
        profile=result.profile,
        semantic_index=build_semantic_index(result, selected_profile),
        sources=result.sources,
    )
