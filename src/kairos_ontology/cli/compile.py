# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Click surface for the stateless Kairos v5 compiler."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from time import perf_counter
from typing import Any

import click

from ..core import ontology_loader
from ..core.compiler import CompileMode, compile_domain
from ..core.compiler.result import CompileDiagnostic
from ..core.conformance_artifact import check_discovery_gate
from ..core.observability import events, spans
from ..core.determinism import write_text_lf
from ..core.hub_utils import contract_diagrams_dir, find_hub_root, publish_root
from ..core.observability import current_operation_id
from ..core.projections.dbt.gold_shared import is_shared_gold_artifact

#: dbt project sub-path under the publish root (``<publish_root>/medallion/dbt``).
_DBT_EMIT_SUBPATH = Path("medallion") / "dbt"
_SHARED_MANIFEST_NAME = ".kairos-compile-manifest.shared.json"
_DEPENDENCY_MANIFEST_NAME = ".kairos-compile-manifest.dependencies.json"
_DEPENDENCY_STATE_SCHEMA = "kairos.eu/compiler-dbt-dependencies/v1"
_DEPENDENCY_STATE_PREFIX = ".kairos-compile-dependencies."
_PACKAGE_ARTIFACTS = frozenset({"README.md", "dbt_project.yml", "packages.yml"})
_SOURCE_RECORD_SCHEMA = "kairos.eu/compiler-source-catalogs/v1"
_SOURCE_RECORD_PREFIX = ".kairos-compile-sources."


@dataclass(frozen=True, slots=True)
class _DependencyKind:
    """What one ``PlannedDbtDependency.kind`` is allowed to look like on disk."""

    #: File suffixes (lowercased, with the dot) this kind may use.
    suffixes: frozenset[str]
    #: True when the entry must name a dbt resource whose name equals the path stem.
    requires_model_name: bool
    #: Emitted-project directory prefix this kind must live under.
    prefix: str


#: The single registry of dependency kinds `_load_dependency_states` validates against
#: (#586 stage b). This replaced a hand-expanded boolean ladder plus a separate
#: ``"seeds/" if kind == "seed" else "models/"`` prefix ternary whose else-branch silently
#: claimed every *future* kind lived under ``models/``. A kind absent from this table now
#: fails closed for free, so adding one is a deliberate, reviewable edit here rather than an
#: accident. ``properties`` and ``seed_properties`` carry no ``model_name`` because a
#: properties document is not a dbt resource -- the SQL/CSV beside it owns the name.
_DEPENDENCY_KINDS: dict[str, _DependencyKind] = {
    "sql": _DependencyKind(frozenset({".sql"}), True, "models/"),
    "properties": _DependencyKind(frozenset({".yml", ".yaml"}), False, "models/"),
    "seed": _DependencyKind(frozenset({".csv"}), True, "seeds/"),
    "seed_properties": _DependencyKind(frozenset({".yml", ".yaml"}), False, "seeds/"),
    # #1152: an authored singular test or generic test definition. A test is not in dbt's
    # ref() namespace, so it carries no model_name either.
    "test": _DependencyKind(frozenset({".sql"}), False, "tests/"),
}


def _dependency_entry_is_valid(kind: str, path: str, model_name: str) -> bool:
    """Return True when *path*/*model_name* match the registered rules for *kind*."""
    rules = _DEPENDENCY_KINDS.get(kind)
    if rules is None:
        return False
    if not path.startswith(rules.prefix) or Path(path).suffix.lower() not in rules.suffixes:
        return False
    if rules.requires_model_name:
        return bool(model_name) and Path(path).stem == model_name
    return not model_name


def _domain_integrity_failures(hub: Path, domain: str) -> list:
    """Return this domain's non-degradable integrity errors, or ``[]``.

    Best-effort by design: a hub with no resolvable accelerator, or an ontology
    directory that cannot be read, yields no findings rather than blocking a compile on
    an infrastructure problem. The blueprint-boundary check needs the accelerator and is
    degradable anyway, so it is deliberately not consulted here — only the two
    correctness codes, which need nothing but the hub's own files.
    """
    try:
        from ..core.ontology_integrity import NON_DEGRADABLE_CODES, audit_ontology_integrity

        report = audit_ontology_integrity(
            ontologies_dir=hub / "model" / "ontologies",
            data_domains={},
            domains=[domain],
        )
    except Exception:  # noqa: BLE001 - never fail a compile on the guard itself
        return []
    return [item for item in report.errors if item.code in NON_DEGRADABLE_CODES]


def _deferred_bridges(result) -> list[dict[str, str]]:
    """Bridge endpoints this single-domain compile could not resolve (#763).

    The check is deferred on the single-domain path because a bridge legitimately spans
    two domains, so one endpoint is out of scope by construction. Deferred is not the
    same as silent: `emit-gold` on the product fails closed on the same endpoint, and an
    author who only ever ran `compile --check` had no warning that it would.
    """
    shaped = result.plan.shaped_project if result.plan is not None else None
    product = getattr(shaped, "gold_product", None)
    unresolved = getattr(product, "unresolved_bridges", ()) or ()
    return [{"bridge": bridge, "endpoint": endpoint} for bridge, endpoint in unresolved]


def _deferred_references(result) -> list[dict[str, str]]:
    """Gold references to another domain's table, left to the product check (#1003, #1012).

    The same contract as `_deferred_bridges`: a calendar role, primary relationship,
    cross-filter or exception naming a table this domain does not shape is not an error
    here, but `emit-gold` checks it fail-closed, so the author is told now.
    """
    shaped = result.plan.shaped_project if result.plan is not None else None
    product = getattr(shaped, "gold_product", None)
    deferred = getattr(product, "deferred_references", ()) or ()
    return [{"term": term, "value": value} for term, value in deferred]


def _note(code: str, severity: str, message: str, *, rule_id: str = "", location: str = ""):
    """A diagnostic-shaped record for a finding the console prints as a plain line."""
    from types import SimpleNamespace

    return SimpleNamespace(
        code=code, severity=severity, message=message, rule_id=rule_id, location=location
    )


def _log_deferred(domain: str, result) -> None:
    """Log the deferred-bridge and deferred-reference notes a check prints (#1011)."""
    for item in _deferred_bridges(result):
        events.log_diagnostic(
            _note(
                "compile.deferred-bridge",
                "warning",
                f"bridge {item['bridge']} endpoint {item['endpoint']} is outside this "
                "domain's scope; emit-gold needs the owning domain in the same product",
                rule_id="#763",
            ),
            command="compile",
            domain=domain,
            gate="compile",
        )
    for item in _deferred_references(result):
        events.log_diagnostic(
            _note(
                "compile.deferred-reference",
                "info",
                f"Gold reference {item['term']} {item['value']} names another domain's "
                "table; it is checked when the product is shaped",
                rule_id="#1012",
            ),
            command="compile",
            domain=domain,
            gate="compile",
        )


def _report_deferred_bridges(domain: str, result) -> None:
    deferred = _deferred_bridges(result)
    if deferred:
        click.echo(
            f"  ⚠ {domain}: {len(deferred)} bridge endpoint(s) are outside this domain's "
            "scope; the bridge compiles here but emit-gold needs the owning domain in the "
            "same product:"
        )
        for item in deferred:
            click.echo(f"      {item['bridge']} -> {item['endpoint']}")
    references = _deferred_references(result)
    if references:
        click.echo(
            f"  ℹ {domain}: {len(references)} Gold reference(s) name another domain's table; "
            "they are checked when the product is shaped (compile --all --check, emit-gold):"
        )
        for item in references:
            click.echo(f"      {item['term']} {item['value']}")


def _gold_product_checks(
    hub: Path, plans: dict[str, Any], shaped_out: dict[str, Any] | None = None
) -> list[tuple[str, list, str]]:
    """Shape every Gold product whose domains all compiled here; return its findings.

    DD-240. Per-domain shaping sees one domain of a product, so a route between two
    domains' tables is invisible to it; the model-shape practices therefore run on the
    whole product (``gold_shape_checks``), which until now only ``emit-gold`` shaped. The
    compile plans are the ones this invocation just built -- nothing is recompiled.

    Returns ``(product, diagnostics, note)``: the shape findings, or a note explaining why
    the product was not checked. Never raises. A shape finding never fails the compile: a
    product that cannot be shaped here fails ``emit-gold`` with the same error, which the
    note names. The exception is security (DD-263): a ``security.*`` failure on a whole
    product becomes an error diagnostic, and so fails the run, because an uncovered table
    is visible to every user of the role. For the same reason a product that requires
    security and does not shape, or whose shape pass raises, fails the run with
    ``security.coverage-unchecked`` instead of a note (#1188).

    *shaped_out*, when given, receives every product that shaped, by name: the emit
    product step renders their grant table sources from it.
    """
    from ..core.compiler.result import (
        CompileDiagnostic,
        DiagnosticSeverity,
        SourceLocation,
    )
    from ..core.projections.dbt.gold_connection import implicit_gold_product, load_gold_products
    from ..core.projections.dbt.gold_shape_checks import CODES
    from ..core.projections.dbt.gold_specs import GoldContractError
    from ..core.projections.medallion_gold_projector import (
        plan_gold_from_compile_plans,
        product_model_path,
    )
    from ..practices import practice_for_check

    def has_gold(plan) -> bool:
        contract = getattr(plan, "normalized_contract", None)
        return contract is not None and contract.policy.gold.profile is not None

    gold_plans = {domain: plan for domain, plan in plans.items() if has_gold(plan)}
    if not gold_plans:
        return []
    try:
        declared = load_gold_products(hub)
    except (GoldContractError, OSError, ValueError) as exc:
        entry = ("gold.products", [], f"kairos.yaml gold.products is unusable: {exc}")
        _log_gold_product_check(entry)
        return [entry]
    claimed = {domain for product in declared for domain in product.domains}
    products = [product for product in declared if set(product.domains) & set(gold_plans)] + [
        implicit_gold_product(hub, domain)
        for domain in sorted(gold_plans)
        if domain not in claimed
    ]
    shape_codes = set(CODES.values())
    shaped: dict[str, Any] = {}

    def unproven(product, reason: str) -> tuple[str, list, str]:
        # #1188: a product that must be secured and whose shape pass did not finish has no
        # coverage proof. A skipped proof is not a pass, so it fails the run.
        return (
            product.name,
            [
                CompileDiagnostic(
                    code="security.coverage-unchecked",
                    message=(
                        f"{reason}. Security is required for this product, and its "
                        "grant table coverage could not be proven; emit-gold fails the "
                        "same way"
                    ),
                    severity=DiagnosticSeverity.ERROR,
                    location=SourceLocation(path=f"gold product {product.name}"),
                    rule_id="DD-263-security",
                )
            ],
            "",
        )

    def check(product) -> tuple[str, list, str]:
        missing = [domain for domain in product.domains if domain not in gold_plans]
        if missing:
            return (
                product.name,
                [],
                f"not shape-checked: {', '.join(missing)} did not compile in this run "
                "(name every member domain, or use --all)",
            )
        try:
            logical, _ = plan_gold_from_compile_plans(
                [gold_plans[domain] for domain in product.domains], product
            )
        except GoldContractError as exc:
            if str(getattr(exc, "code", "")).startswith("security."):
                # Every finding of the product, each its own diagnostic (#1178 review 4).
                return (
                    product.name,
                    [
                        CompileDiagnostic(
                            code=item.code,
                            message=str(item).removeprefix(f"{item.code}: "),
                            severity=DiagnosticSeverity.ERROR,
                            location=SourceLocation(path=f"gold product {product.name}"),
                            rule_id=item.rule_id or "DD-263-security",
                        )
                        for item in exc.findings
                    ],
                    "",
                )
            if product.security_required:
                return unproven(product, f"the product does not shape ({exc})")
            if product_model_path(hub, product.name).is_file():
                # DD-266: the product's semantic model is authored in its own file and
                # checked here, not by a domain compile; a failure is an error, as it was
                # when the domain extension carried the model.
                return (
                    product.name,
                    [
                        CompileDiagnostic(
                            code=item.code,
                            message=str(item).removeprefix(f"{item.code}: "),
                            severity=DiagnosticSeverity.ERROR,
                            location=SourceLocation(
                                path=product_model_path(hub, product.name).as_posix()
                            ),
                            rule_id=item.rule_id or "DD-266-product-model",
                        )
                        for item in exc.findings
                    ],
                    "",
                )
            return (
                product.name,
                [],
                f"not shape-checked: the product does not shape ({exc}); "
                "emit-gold fails the same way",
            )
        except Exception as exc:  # noqa: BLE001 - an advisory pass must not crash a check
            if product.security_required:
                return unproven(product, f"the shape pass failed: {type(exc).__name__}: {exc}")
            return (product.name, [], f"not shape-checked: {type(exc).__name__}: {exc}")
        shaped[product.name] = logical
        location = SourceLocation(path=f"gold product {product.name}")
        diagnostics = []
        for code, message, _resource in getattr(logical, "advisories", ()) or ():
            if code.startswith("security."):
                diagnostics.append(
                    CompileDiagnostic(
                        code=code,
                        message=message,
                        severity=DiagnosticSeverity.WARNING,
                        location=location,
                        rule_id="DD-263-security",
                    )
                )
                continue
            if code not in shape_codes:
                continue  # the BPA findings were already reported per domain
            practice = practice_for_check(code)
            severity = (
                DiagnosticSeverity.INFO
                if practice is not None and practice.enforcement == "advisory"
                else DiagnosticSeverity.WARNING
            )
            diagnostics.append(
                CompileDiagnostic(
                    code=code,
                    message=message,
                    severity=severity,
                    location=location,
                    rule_id="DD-240-practices",
                )
            )
        return (product.name, diagnostics, "")

    checked: list[tuple[str, list, str]] = []
    for product in products:
        with (
            spans.task_span("product", f"gold:{product.name}", **{"kairos.product": product.name}),
            spans.task_span("gate", "gold-shape"),
        ):
            entry = check(product)
            _log_gold_product_check(entry)
        checked.append(entry)
    stale = _exclusions_applied_nowhere(gold_plans, products, shaped)
    stale += _references_applied_nowhere(gold_plans, products, shaped)
    stale += _policies_for_unknown_products(hub, declared)
    stale += _product_files_for_unknown_products(hub, declared)
    if stale:
        entry = ("hub", stale, "")
        _log_gold_product_check(entry)
        checked.append(entry)
    if shaped_out is not None:
        shaped_out.update(shaped)
    return checked


def _policies_for_unknown_products(hub: Path, declared) -> list:
    """Fail a ``model/security/`` policy whose product the hub does not have (DD-263).

    A typo in ``securesProduct`` would otherwise secure nothing, and the product it meant
    would ship unfiltered, or fail as undeclared with no hint at the misspelled policy.
    A product is a declared one, or a domain of the hub standing alone.
    """
    from ..core.compiler.result import CompileDiagnostic, DiagnosticSeverity, SourceLocation
    from ..core.projections.dbt.policy_bind import load_product_security

    try:
        loaded = load_product_security(hub / "model" / "security")
    except Exception:  # noqa: BLE001 - a parse error is reported by the product itself
        return []
    known = {product.name for product in declared} | set(_hub_domains(hub))
    return [
        CompileDiagnostic(
            code="security.unknown-product",
            message=(
                f"security policy {policy.resource_uri} secures Gold product "
                f"{name!r}, which this hub does not have; name a declared product or a "
                f"domain ({', '.join(sorted(known))})"
            ),
            severity=DiagnosticSeverity.ERROR,
            location=SourceLocation(path=policy.source_path or "model/security"),
            rule_id="DD-263-security",
        )
        for name, policy in sorted(loaded.policies.items())
        if name not in known
    ]


def _product_files_for_unknown_products(hub: Path, declared) -> list:
    """Fail a ``model/products/<name>.ttl`` that names no product of the hub (DD-266).

    The file is found by its name, so a misspelled one is read by nothing: the product it
    meant would ship without its measures and nobody would hear about it. A product is a
    declared one, or a domain of the hub standing alone.
    """
    from ..core.compiler.result import CompileDiagnostic, DiagnosticSeverity, SourceLocation

    folder = hub / "model" / "products"
    if not folder.is_dir():
        return []
    known = {product.name for product in declared} | set(_hub_domains(hub))
    return [
        CompileDiagnostic(
            code="gold.unknown-product-file",
            message=(
                f"{path.relative_to(hub).as_posix()} names Gold product {path.stem!r}, which "
                f"this hub does not have; name it after a declared product or a domain "
                f"({', '.join(sorted(known))})"
            ),
            severity=DiagnosticSeverity.ERROR,
            location=SourceLocation(path=path.relative_to(hub).as_posix()),
            rule_id="DD-266-product-model",
        )
        for path in sorted(folder.glob("*.ttl"))
        if path.stem not in known
    ]


#: The manifest of the product step on ``compile --emit``: every product's grant table
#: source catalog (DD-263, DD-265), in one folder no domain emit touches.
_SECURITY_MANIFEST_NAME = ".kairos-compile-manifest.gold-security.json"


def _emit_product_security(hub: Path, shaped: dict[str, Any]) -> None:
    """Write ``models/gold/security/_<product>_grants__sources.yml`` per product.

    The policy belongs to the product, so its dbt source is named and written per product,
    never by a domain. Products shaped in this run are rendered afresh; a product this run
    did not shape (a partial run, or a product that failed) keeps its previous file, and a
    product that shaped without a policy loses it. A file of another name in the folder
    (the ``_<product>_entitlements__sources.yml`` of 5.36) is not kept, so it goes.
    """
    from ..core.compiler.emit import EmitPart, emit_artifact_batch
    from ..core.projections.dbt.gold_security.security_sources import (
        GRANT_SOURCES_DIR,
        grant_sources_path,
        grant_sources_yaml,
        product_of,
    )

    target = (publish_root(hub) / _DBT_EMIT_SUBPATH).resolve(strict=False)
    rendered: dict[str, str] = {}
    folder = target / GRANT_SOURCES_DIR
    if folder.is_dir():
        for path in sorted(folder.iterdir()):
            product = product_of(path.name)
            if product is not None and product not in shaped:
                rendered[f"{GRANT_SOURCES_DIR}/{path.name}"] = path.read_text(encoding="utf-8")
    for name, logical in sorted(shaped.items()):
        text = grant_sources_yaml(
            name, getattr(logical, "security", None), getattr(logical, "tables", ())
        )
        if text is not None:
            rendered[grant_sources_path(name)] = text
    if not rendered and not (target / _SECURITY_MANIFEST_NAME).is_file():
        return  # a hub without security gets no manifest for it
    emit_artifact_batch([EmitPart(rendered, _SECURITY_MANIFEST_NAME)], target)


def _exclusions_applied_nowhere(
    gold_plans: dict[str, Any], products: list, shaped: dict[str, Any]
) -> list:
    """Fail a ``goldExcludeRelationship`` that no product reading it applies (#1168).

    A product skips an exclusion with a table outside it, so a domain read by several
    products can exclude an edge only one of them holds. The price is that no single
    product can tell a misspelled table from another product's table; across the whole
    hub it can: a value that every product including its domain skipped names nothing.
    Judged only when every such product shaped in this run, so a product that failed
    for another reason never turns into a second, misleading error.
    """
    from ..core.compiler.result import (
        CompileDiagnostic,
        DiagnosticSeverity,
        SourceLocation,
    )

    diagnostics = []
    for domain, plan in sorted(gold_plans.items()):
        authored = tuple(
            getattr(plan.normalized_contract.policy.gold, "excluded_relationships", ()) or ()
        )
        if not authored:
            continue
        readers = [product.name for product in products if domain in product.domains]
        if not readers or any(name not in shaped for name in readers):
            continue
        applied = {
            value
            for name in readers
            for value in getattr(shaped[name], "excluded_relationships", ()) or ()
        }
        for value in authored:
            if value.strip() in applied:
                continue
            diagnostics.append(
                CompileDiagnostic(
                    code="gold.unknown-excluded-relationship",
                    message=(
                        f"goldExcludeRelationship {value.strip()!r} of domain {domain!r} "
                        "names no Silver relationship of any Gold product that includes "
                        f"the domain ({', '.join(sorted(readers))})"
                    ),
                    severity=DiagnosticSeverity.ERROR,
                    location=SourceLocation(path=f"gold domain {domain}"),
                    rule_id="DD-112-relationship-activation",
                )
            )
    return diagnostics


#: The refusal each term already has when it names nothing (#1193).
_REFERENCE_CODES = {
    "rolePlayingDate": ("calendar.missing-role-column", "DD-113-calendar"),
    "goldPrimaryRelationship": (
        "gold.unknown-primary-relationship",
        "DD-112-relationship-activation",
    ),
    "goldRelationshipCrossFilter": (
        "gold.unknown-relationship-cross-filter",
        "DD-238-relationship-direction",
    ),
    "bpaIgnoreRule": ("gold.bpa-ignore-unknown-target", "DD-238-bpa-profile"),
    "parameterItem": ("gold.parameter-item-unresolved", "DD-262-parameter"),
}


def _authored_references(plan) -> set[tuple[str, str]]:
    """``(term, value)`` for every reference a domain authors that a product may skip."""
    gold = plan.normalized_contract.policy.gold
    found: set[tuple[str, str]] = set()
    calendar = getattr(gold, "calendar", None)
    roles = getattr(getattr(calendar, "role_playing_dates", None), "value", ()) or ()
    found.update(("rolePlayingDate", value) for value in roles)
    for term, attribute in (
        ("goldPrimaryRelationship", "primary_relationships"),
        ("goldRelationshipCrossFilter", "relationship_cross_filters"),
        ("bpaIgnoreRule", "bpa_ignore_rules"),
    ):
        found.update((term, value) for value in getattr(gold, attribute, ()) or ())
    for parameter in getattr(gold, "parameters", ()) or ():
        found.update(
            ("parameterItem", f"{label}={kind}:{target}")
            for label, kind, target in getattr(parameter, "items", ()) or ()
        )
    return found


def _references_applied_nowhere(
    gold_plans: dict[str, Any], products: list, shaped: dict[str, Any]
) -> list:
    """Fail a shared domain's reference that no product reading the domain applies (#1193).

    The #1168 contract for the other authored references: a product records, and does not
    refuse, a calendar role, primary relationship, cross-filter, practice exception or
    parameter item of a shared domain that names a table it does not hold. No single
    product can tell another product's table from a misspelled one; across the hub it
    can: a value every reader left out names nothing. Judged only when every product
    reading the domain shaped in this run.
    """
    from ..core.compiler.result import (
        CompileDiagnostic,
        DiagnosticSeverity,
        SourceLocation,
    )

    diagnostics = []
    for domain, plan in sorted(gold_plans.items()):
        readers = [product.name for product in products if domain in product.domains]
        if not readers or any(name not in shaped for name in readers):
            continue
        skipped = [
            set(getattr(shaped[name], "outside_references", ()) or ()) for name in readers
        ]
        nowhere = set.intersection(*skipped) & _authored_references(plan)
        for term, value in sorted(nowhere):
            code, rule_id = _REFERENCE_CODES[term]
            diagnostics.append(
                CompileDiagnostic(
                    code=code,
                    message=(
                        f"{term} {value!r} of shared domain {domain!r} names a table or "
                        "measure that no Gold product including the domain holds "
                        f"({', '.join(sorted(readers))}); a reference to a table outside "
                        "a product is skipped there, so one that applies nowhere is a "
                        "misspelling or a leftover"
                    ),
                    severity=DiagnosticSeverity.ERROR,
                    location=SourceLocation(path=f"gold domain {domain}"),
                    rule_id=rule_id,
                )
            )
    return diagnostics


def _log_gold_product_check(entry: tuple[str, list, str]) -> None:
    """Log one product's shape findings, or the note saying why it was not checked."""
    name, diagnostics, note = entry
    if note:
        diagnostics = [_note("compile.gold-note", "warning", note, rule_id="DD-240")]
    for diagnostic in diagnostics:
        events.log_diagnostic(diagnostic, command="compile", product=name, gate="gold-shape")


def _report_gold_product_checks(
    checked: list[tuple[str, list, str]], payloads: list[dict[str, Any]], output_format: str
) -> None:
    if output_format == "json":
        # Additive: each product's findings ride on the payload of its first compiled
        # domain, so neither the single-domain object nor the --all array changes shape.
        if not payloads:
            return
        payloads[0].setdefault("gold_products", []).extend(
            {
                "product": name,
                "diagnostics": [asdict(item) for item in diagnostics],
                **({"note": note} if note else {}),
            }
            for name, diagnostics, note in checked
        )
        return
    for name, diagnostics, note in checked:
        if note:
            click.echo(f"  ⚠ Gold product {name}: {note}")
            continue
        for diagnostic in diagnostics:
            click.echo(diagnostic.render())
        errors = sum(
            getattr(item.severity, "value", item.severity) == "error" for item in diagnostics
        )
        click.echo(
            f"✗ Gold product {name}: {errors} blocking finding(s) of {len(diagnostics)}"
            if errors
            else f"✓ Gold product {name}: shape check found {len(diagnostics)} finding(s)"
            if diagnostics
            else f"✓ Gold product {name}: shape check clean"
        )


def _payload(result) -> dict:
    return {
        "domain": result.domain,
        "mode": result.mode,
        "succeeded": result.succeeded,
        "provenance_hash": result.provenance_hash,
        "operation_id": current_operation_id(),
        "diagnostics": [asdict(item) for item in result.diagnostics.ordered],
        "explain": asdict(result.explain) if result.explain is not None else None,
        "artifacts": [path for path, _ in result.artifacts],
        "unresolved_bridges": _deferred_bridges(result),
        "deferred_references": _deferred_references(result),
    }


def _announce_domain_start(domain: str, index: int, total: int, *, quiet: bool) -> None:
    """Say which domain is starting, before the work rather than after it.

    Two mechanisms, deliberately. The structured event is for log consumers and carries
    the index/total; it is INFO, so at the default WARNING level it is invisible unless
    the caller asked for it (``-v``, or ``KAIROS_LOG_LEVEL``). The human line is printed
    unconditionally, because the problem it solves is not verbosity -- a multi-domain
    compile reported each domain only once it had finished, so a large hub looked hung
    for minutes at a time with no indication of which domain was in flight.

    Only for a genuinely multi-domain run: with one domain the existing per-domain result
    line already lands immediately, and a "[1/1]" prefix would be noise.

    On **stderr**, so ``--format json`` keeps stdout a single parseable document -- the
    same split the multi-domain summary already uses. Suppressed under
    ``--log-format json``, where a plain-text line would break a consumer parsing stderr
    as JSONL.
    """
    events.emit(
        events.COMPILE_DOMAIN_STARTED,
        logging.INFO,
        f"compile {domain} started",
        domain=domain,
        index=index,
        total=total,
    )
    if quiet or total < 2 or _log_format_is_json():
        return
    click.echo(f"  [{index}/{total}] {domain}…", err=True)


def _log_format_is_json() -> bool:
    """True when the root group was given ``--log-format json``.

    Read off the live Click context rather than threaded through every signature: the
    option belongs to the root group, and only this one presentation decision needs it.
    """
    context = click.get_current_context(silent=True)
    while context is not None:
        params = getattr(context, "params", None) or {}
        if params.get("log_format") is not None:
            return str(params["log_format"]).lower() == "json"
        context = context.parent
    return False


def _domain_manifest_name(domain: str) -> str:
    safe_domain = re.sub(r"[^A-Za-z0-9_.-]", "_", domain)
    if not safe_domain:
        safe_domain = "domain"
    return f".kairos-compile-manifest.{safe_domain}.json"


def _diagrams_manifest_name(domain: str) -> str:
    """Manifest name owning one domain's diagrams in ``model/contracts/diagrams``.

    Distinct from :func:`_domain_manifest_name` because the two live in different
    target directories and own different files; sharing a name would make each emit
    look like it had lost the other's artifacts.
    """
    safe_domain = re.sub(r"[^A-Za-z0-9_.-]", "_", domain) or "domain"
    return f".kairos-compile-manifest.diagrams-{safe_domain}.json"


def _dependency_state_name(domain: str) -> str:
    safe_domain = re.sub(r"[^A-Za-z0-9_.-]", "_", domain) or "domain"
    return f"{_DEPENDENCY_STATE_PREFIX}{safe_domain}.json"


def _content_sha256(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _dependency_state_text(domain: str, files: list[dict[str, str]]) -> str:
    document = {
        "domain": domain,
        "files": sorted(files, key=lambda item: item["path"]),
        "schema": _DEPENDENCY_STATE_SCHEMA,
    }
    return json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _is_source_catalog_artifact(path: str) -> bool:
    return path.startswith("models/silver/") and path.endswith("__sources.yml")


def _source_record_name(domain: str) -> str:
    safe_domain = re.sub(r"[^A-Za-z0-9_.-]", "_", domain) or "domain"
    return f"{_SOURCE_RECORD_PREFIX}{safe_domain}.json"


def _is_source_record(path: str) -> bool:
    return "/" not in path and path.startswith(_SOURCE_RECORD_PREFIX) and path.endswith(".json")


def _source_record_text(domain: str, catalogs: dict[str, str]) -> str:
    document = {
        "catalogs": dict(sorted(catalogs.items())),
        "domain": domain,
        "schema": _SOURCE_RECORD_SCHEMA,
    }
    return json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _load_source_records(target: Path) -> dict[str, dict[str, str]]:
    """Each domain's last-emitted source catalogs, read from its record (#1147).

    A record is shared-manifest-owned, so it was written by this compiler; one that does
    not parse means the target was edited by hand, and guessing a domain's contribution
    from it could drop a table a model still reads. Fail closed instead.
    """
    from ..core.compiler.emit import ManifestError

    records: dict[str, dict[str, str]] = {}
    if not target.is_dir():
        return records
    for path in sorted(target.glob(f"{_SOURCE_RECORD_PREFIX}*.json")):
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ManifestError(f"malformed source catalog record {path.name!r}") from exc
        catalogs = document.get("catalogs") if isinstance(document, dict) else None
        domain = document.get("domain") if isinstance(document, dict) else None
        if (
            not isinstance(domain, str)
            or document.get("schema") != _SOURCE_RECORD_SCHEMA
            or _source_record_name(domain) != path.name
            or not isinstance(catalogs, dict)
            or not all(
                isinstance(key, str) and _is_source_catalog_artifact(key) and isinstance(v, str)
                for key, v in catalogs.items()
            )
        ):
            raise ManifestError(f"malformed source catalog record {path.name!r}")
        records[domain] = dict(catalogs)
    return records


def _is_shared_artifact(path: str) -> bool:
    return (
        path in _PACKAGE_ARTIFACTS
        or path.startswith("macros/")
        or _is_source_catalog_artifact(path)
        or _is_source_record(path)
        # The governed calendar is materialized once for the hub, so it belongs to the
        # shared manifest. Claiming it for the declaring domain made the second
        # calendar-bearing domain uncompilable against the same target (issue #849).
        or is_shared_gold_artifact(path)
    )


def _existing_domains(target: Path, current_domain: str) -> tuple[str, ...]:
    domains = {current_domain}
    silver = target / "models" / "silver"
    if silver.is_dir():
        domains.update(path.name for path in silver.iterdir() if path.is_dir())
    return tuple(sorted(domains))


def _existing_gold_domains(
    target: Path,
    current_domains: tuple[str, ...],
    planned: tuple[str, ...] = (),
) -> tuple[str, ...]:
    """Gold domains to configure in ``dbt_project.yml``: already on disk, plus this run's.

    The disk scan alone accumulates across separate per-domain emits, but it runs
    *before* this run writes its own ``models/gold/**`` -- so a Gold-bearing domain's
    first ``compile --emit`` produced the models and a ``dbt_project.yml`` with no
    ``gold:`` block, and only converged on a second run. *planned* carries the domains
    this run is about to write (issue #665).
    """
    gold = target / "models" / "gold"
    domains = set(planned)
    if gold.is_dir():
        domains.update(
            path.name
            for path in gold.iterdir()
            # `security` holds the product step's grant table sources (DD-263).
            if path.is_dir() and path.name not in ("shared", "security")
        )
    domains.intersection_update(current_domains)
    return tuple(sorted(domains))


def _reconciled_shared_artifacts(result, target: Path) -> dict[str, str]:
    shared = {
        path: content
        for path, content in result.artifact_dict().items()
        if _is_shared_artifact(path)
    }
    # What *this* run rendered, before the on-disk re-read below folds in every other
    # domain's shared files: the Gold reconciliation needs to tell the two apart.
    rendered_paths = frozenset(shared)
    current_source_paths = {path for path in shared if _is_source_catalog_artifact(path)}
    plan = result.plan.materialization_plan if result.plan is not None else None
    if plan is not None and plan.project.emit:
        from ..core.projections.dbt.render import render_project_config
        from ..core.projections.dbt.specs import HUB_DBT_PACKAGE_NAME

        domains = _existing_domains(target, result.domain)
        project = replace(
            plan.project,
            project_name=HUB_DBT_PACKAGE_NAME,
            domains=domains,
            gold_domains=_existing_gold_domains(target, domains, plan.project.gold_domains),
        )
        shared.update(render_project_config(replace(plan, project=project)))

    # #1147: what each domain contributed to the shared source catalogs, so a table no
    # domain reads any more leaves them. This run's rendering replaces its own record.
    records = _load_source_records(target)
    records[result.domain] = {path: shared[path] for path in current_source_paths}
    shared[_source_record_name(result.domain)] = _source_record_text(
        result.domain, records[result.domain]
    )

    if target.is_dir():
        for existing in target.rglob("*"):
            if not existing.is_file():
                continue
            relative = existing.relative_to(target).as_posix()
            if _is_shared_artifact(relative) and relative not in shared:
                shared[relative] = existing.read_text(encoding="utf-8")

    from ..core.compiler.emit import ArtifactCollisionError
    from ..core.projector import SourcesUnionError, _union_sources_yaml

    # Rebuild from the records once every domain on disk has one. Until then -- the first
    # emits after an upgrade -- a domain's tables are known only from the catalog file
    # itself, so the file is unioned as before and nothing is dropped.
    if set(_existing_domains(target, result.domain)) <= set(records):
        rebuilt: dict[str, str] = {}
        for domain in sorted(records):
            for path, content in sorted(records[domain].items()):
                try:
                    rebuilt[path] = (
                        _union_sources_yaml(rebuilt[path], content)
                        if path in rebuilt
                        else _union_sources_yaml("", content)
                    )
                except SourcesUnionError as exc:
                    raise ArtifactCollisionError(
                        f"conflicting source metadata across domains in {path!r}: {exc}"
                    ) from exc
        for path in [path for path in shared if _is_source_catalog_artifact(path)]:
            del shared[path]
        shared.update(rebuilt)
    else:
        for path, content in tuple(shared.items()):
            if path not in current_source_paths:
                continue
            existing = target.joinpath(*path.split("/"))
            if existing.is_file():
                try:
                    shared[path] = _union_sources_yaml(
                        existing.read_text(encoding="utf-8"), content
                    )
                except SourcesUnionError as exc:
                    # Preflight ordering guarantees the target tree is untouched on failure.
                    raise ArtifactCollisionError(
                        f"conflicting source metadata across domains in {path!r}: {exc}"
                    ) from exc

    from ..core.projections.dbt.gold_shared import (
        SHARED_GOLD_MODELS_PATH,
        SharedGoldUnionError,
        sole_contributor_may_replace,
        union_shared_gold_artifact,
    )

    # Schema yml first, deliberately: calendar bounds appear in both it and the model SQL,
    # and only the yml union can say *which* field the two domains disagree on. Leaving
    # the order to `artifact_dict()` would make the quality of the error message
    # incidental.
    gold_shared_paths = sorted(
        (path for path in shared if is_shared_gold_artifact(path)),
        key=lambda path: (path != SHARED_GOLD_MODELS_PATH, path),
    )
    # The union reconciles *two* domains. When the schema yml on disk credits no calendar
    # profile beyond the ones this run renders, the previous bytes are this same domain's
    # last emit, and it may change its own calendar without being told two domains
    # disagree. Decided once from the yml, because `dim_date.sql` carries no provenance.
    models_yml_on_disk = target.joinpath(*SHARED_GOLD_MODELS_PATH.split("/"))
    replaces_own_output = (
        SHARED_GOLD_MODELS_PATH in rendered_paths
        and models_yml_on_disk.is_file()
        and sole_contributor_may_replace(
            models_yml_on_disk.read_text(encoding="utf-8"), shared[SHARED_GOLD_MODELS_PATH]
        )
    )
    for path in gold_shared_paths:
        existing = target.joinpath(*path.split("/"))
        if not existing.is_file():
            continue
        if replaces_own_output and path in rendered_paths:
            continue
        from ..core.compiler.emit import ArtifactCollisionError

        try:
            shared[path] = union_shared_gold_artifact(
                path, existing.read_text(encoding="utf-8"), shared[path]
            )
        except SharedGoldUnionError as exc:
            raise ArtifactCollisionError(f"conflicting shared Gold artifact {path!r}: {exc}") from exc
    return shared


def _load_dependency_states(
    target: Path, pending_domains: frozenset[str] = frozenset()
) -> tuple[dict[str, list[dict[str, str]]], dict[str, str]]:
    """Load compiler-owned dependency selections and verify their emitted bytes.

    A domain in *pending_domains* has still to emit in this whole-hub run (#1083): an
    earlier domain of the run may already have rewritten a file it shares, so its
    recorded digest is allowed to trail the manifest. Every other check still applies.
    """
    manifest_path = target / _DEPENDENCY_MANIFEST_NAME
    if not manifest_path.exists() and not manifest_path.is_symlink():
        return {}, {}

    from ..core.compiler.emit import ManifestError, _parse_manifest

    owned = _parse_manifest(target, _DEPENDENCY_MANIFEST_NAME)
    content_by_path: dict[str, str] = {}
    for path, expected_sha in owned.items():
        emitted = target.joinpath(*path.split("/"))
        try:
            content = emitted.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise ManifestError(
                f"cannot read manifest-owned dbt dependency artifact {emitted}: {exc}"
            ) from exc
        if _content_sha256(content) != expected_sha:
            raise ManifestError(
                f"manifest-owned dbt dependency artifact has changed bytes: {path!r}"
            )
        content_by_path[path] = content

    state_paths = {
        path
        for path in owned
        if path.startswith(_DEPENDENCY_STATE_PREFIX) and path.endswith(".json")
    }
    states: dict[str, list[dict[str, str]]] = {}
    referenced_paths: set[str] = set()
    for state_path in sorted(state_paths):
        try:
            document = json.loads(content_by_path[state_path])
        except json.JSONDecodeError as exc:
            raise ManifestError(f"malformed dbt dependency state {state_path!r}") from exc
        if (
            not isinstance(document, dict)
            or set(document) != {"domain", "files", "schema"}
            or document.get("schema") != _DEPENDENCY_STATE_SCHEMA
            or not isinstance(document.get("domain"), str)
            or not isinstance(document.get("files"), list)
        ):
            raise ManifestError(f"malformed dbt dependency state {state_path!r}")
        domain = document["domain"]
        if _dependency_state_name(domain) != state_path or domain in states:
            raise ManifestError(f"inconsistent dbt dependency state owner in {state_path!r}")

        entries: list[dict[str, str]] = []
        for item in document["files"]:
            if not isinstance(item, dict) or set(item) != {
                "kind",
                "model_name",
                "path",
                "sha256",
            }:
                raise ManifestError(f"malformed file entry in dbt dependency state {state_path!r}")
            entry = {key: str(value) for key, value in item.items()}
            path = entry["path"]
            digest = entry["sha256"]
            if (
                not _dependency_entry_is_valid(entry["kind"], path, entry["model_name"])
                or len(digest) != 64
                or any(character not in "0123456789abcdef" for character in digest)
                or path not in owned
                or (owned[path] != digest and domain not in pending_domains)
            ):
                raise ManifestError(
                    f"unsafe or inconsistent file entry in dbt dependency state {state_path!r}"
                )
            entries.append(entry)
            referenced_paths.add(path)
        states[domain] = entries

    dependency_paths = set(owned) - state_paths
    if referenced_paths != dependency_paths:
        raise ManifestError(
            "dbt dependency manifest and per-domain ownership states do not describe the same files"
        )
    return states, content_by_path


def _existing_generated_model_paths(result, target: Path) -> dict[str, str]:
    """Return manifest-authorized generated model names for collision checks."""
    from ..core.compiler.emit import _parse_manifest

    model_paths = {
        Path(path).stem.casefold(): path
        for path in result.artifact_dict()
        if path.startswith("models/") and path.endswith(".sql")
    }
    if not target.is_dir():
        return model_paths
    excluded = {
        _DEPENDENCY_MANIFEST_NAME,
        _SHARED_MANIFEST_NAME,
        _domain_manifest_name(result.domain),
    }
    for manifest in sorted(target.glob(".kairos-compile-manifest.*.json")):
        if manifest.name in excluded:
            continue
        for path in _parse_manifest(target, manifest.name):
            if not path.startswith("models/") or not path.endswith(".sql"):
                continue
            model_paths.setdefault(Path(path).stem.casefold(), path)
    return model_paths


def _check_cross_domain_model_collisions(result, target: Path) -> None:
    """Reject a generated model name another domain's emit already claims (issue #685).

    Within one domain, ``render._check_duplicate_model_names`` catches this from the rendered
    artifact paths. Across domains it cannot: gold shaping and rendering are per-domain, yet
    every domain emits into the *same* medallion dbt project, and one Gold extension per owning
    domain is the recommended pattern. So a ``party`` Gold table named ``client`` collides with
    the ``client`` domain's Silver model, project-wide and fatally, with each domain's own
    compile looking clean.

    Deliberately not reusing ``_existing_generated_model_paths``: it seeds the mapping with
    *this* run's paths and merges foreign manifests with ``setdefault``, so a cross-domain
    duplicate resolves to the local path and disappears. That precedence is right for its own
    caller, which only asks whether a *contracted* model shadows a generated one.
    """
    from ..core.compiler.emit import ArtifactCollisionError, _parse_manifest

    own_by_stem = {
        Path(path).stem.casefold(): path
        for path in result.artifact_dict()
        if path.startswith("models/") and path.endswith(".sql")
    }
    if not own_by_stem or not target.is_dir():
        return

    # Every manifest except this domain's own and the two non-domain ones: re-emitting a
    # domain must stay idempotent, and shared/dependency artifacts are not domain-owned.
    excluded = {
        _DEPENDENCY_MANIFEST_NAME,
        _SHARED_MANIFEST_NAME,
        _domain_manifest_name(result.domain),
    }
    foreign: dict[str, str] = {}
    for manifest in sorted(target.glob(".kairos-compile-manifest.*.json")):
        if manifest.name in excluded:
            continue
        for path in _parse_manifest(target, manifest.name):
            if path.startswith("models/") and path.endswith(".sql"):
                foreign.setdefault(Path(path).stem.casefold(), path)

    for stem, own_path in sorted(own_by_stem.items()):
        foreign_path = foreign.get(stem)
        if foreign_path is not None and foreign_path != own_path:
            raise ArtifactCollisionError(
                f"generated dbt model name {Path(own_path).stem!r} is emitted at "
                f"{own_path!r} by domain {result.domain!r} and at {foreign_path!r} by another "
                "domain already in this project. dbt resolves ref() in one namespace per "
                "project, so the assembled project cannot be parsed. Rename the Gold table "
                "(goldTableName) -- the scaffold convention is a dim_/fact_/bridge_ prefix."
            )


def _reconciled_dbt_dependencies(
    result, target: Path, pending_domains: frozenset[str] = frozenset()
) -> dict[str, str] | None:
    """Reconcile plan-selected contracted dbt files across sequential domain emits.

    *pending_domains* are the domains a whole-hub run (``compile --all --emit``) has
    still to emit, this one included (#1083). Their recorded dependency state predates
    this run, so a shared model the run has changed no longer matches it: checking it
    would fail the first domain to emit the change. For another pending domain the sha
    check is skipped, and a path this domain also provides takes this domain's current
    bytes; each pending domain rewrites its own state when it emits. A partial emit
    passes nothing, so a genuinely stale sibling still fails loudly.
    """
    from ..core.compiler.emit import ArtifactCollisionError

    plan_dependencies = result.plan.dbt_dependencies if result.plan is not None else ()
    manifest_path = target / _DEPENDENCY_MANIFEST_NAME
    manifest_exists = manifest_path.exists() or manifest_path.is_symlink()
    if not plan_dependencies and not manifest_exists:
        return None

    states, prior_content = _load_dependency_states(target, pending_domains)
    states.pop(result.domain, None)
    current_content: dict[str, str] = {}
    if plan_dependencies:
        current_entries: list[dict[str, str]] = []
        for dependency in plan_dependencies:
            current_entries.append(
                {
                    "kind": dependency.kind,
                    "model_name": dependency.model_name,
                    "path": dependency.path,
                    "sha256": _content_sha256(dependency.content),
                }
            )
            current_content[dependency.path] = dependency.content
        states[result.domain] = current_entries

    # #1153: a file moved to another folder (the DD-260 seed layout) keeps its model name
    # and changes its path. A pending domain's state still records the old path; in a
    # whole-hub run that domain re-emits too, so its entry for the moved name is retired
    # here rather than claiming the name a second time. The old path then leaves the
    # artifacts and is removed as an owned file.
    current_paths_by_model = {
        entry["model_name"].casefold(): entry["path"]
        for entry in states.get(result.domain, ())
        if entry["model_name"]
    }

    def _moved_by_this_run(entry: dict[str, str]) -> bool:
        model_name = entry["model_name"]
        if not model_name or entry["path"] in current_content:
            return False
        current_path = current_paths_by_model.get(model_name.casefold())
        return current_path is not None and current_path != entry["path"]

    artifacts: dict[str, str] = {}
    selected_paths: dict[str, tuple[str, str]] = {}
    selected_models: dict[str, str] = {}
    generated_models = _existing_generated_model_paths(result, target)
    for domain in sorted(states):
        entries = states[domain]
        if domain != result.domain and domain in pending_domains:
            entries = [entry for entry in entries if not _moved_by_this_run(entry)]
        artifacts[_dependency_state_name(domain)] = _dependency_state_text(domain, entries)
        for entry in sorted(entries, key=lambda item: item["path"]):
            path = entry["path"]
            pending = domain != result.domain and domain in pending_domains
            if domain == result.domain or (pending and path in current_content):
                content = current_content[path]
            else:
                content = prior_content[path]
            if not pending and _content_sha256(content) != entry["sha256"]:
                raise ArtifactCollisionError(
                    f"contracted dbt dependency {path!r} no longer matches domain {domain!r}"
                )
            path_key = path.casefold()
            previous = selected_paths.get(path_key)
            if previous is not None and (previous[0] != path or previous[1] != content):
                raise ArtifactCollisionError(
                    f"contracted dbt dependency path {path!r} has conflicting bytes or casing"
                )
            selected_paths[path_key] = (path, content)

            model_name = entry["model_name"]
            if model_name:
                model_key = model_name.casefold()
                previous_model = selected_models.get(model_key)
                generated_model = generated_models.get(model_key)
                if previous_model is not None and previous_model != path:
                    raise ArtifactCollisionError(
                        f"contracted dbt model name {model_name!r} resolves to both "
                        f"{previous_model!r} and {path!r}. If the file moved to another "
                        "folder, run `kairos-ontology compile --all --emit --confirm-emit`: "
                        "a whole-hub emit retires the old path for every domain at once"
                    )
                if generated_model is not None:
                    raise ArtifactCollisionError(
                        f"contracted dbt model name {model_name!r} collides with generated "
                        f"model {generated_model!r}"
                    )
                selected_models[model_key] = path
            artifacts[path] = content
    return artifacts


def _diagram_artifacts(result, hub: Path) -> dict[str, str]:
    """Return the ERD artifacts this domain contributes to the hub diagrams directory.

    Two sources, both keyed by bare file name because the destination is flat:

    * the Silver ERD the compile plan already rendered, lifted out of the dbt artifact
      set by :func:`_split_diagram_artifacts`; and
    * the declared-contract ERD (DD-216), rendered here from
      ``model/contracts/<domain>.contract.yaml``.

    The contract ERD used to be reachable only through ``project --target contract-erd``,
    a separate command over a separate (pre-CompilePlan) pipeline, so a hub that only
    ever ran ``compile --emit`` never got one. It is a pure function of an authored
    contract file -- no graph, no plan -- so producing it here costs nothing and means
    one command draws every diagram. ``project --target contract-erd`` still works and
    now writes to this same directory. An ungoverned domain has no contract and
    contributes nothing, which keeps contract adoption opt-in (DD-213 §6).

    Its relationship ends are read from the domain ontology (DD-241). The load uses the
    kernel's own arguments, so it is an in-process cache hit, not a second parse.
    """
    from ..core.ontology_loader import SemanticProfile, load_ontology
    from ..core.projections.contract_erd_projector import (
        ContractOntology,
        generate_contract_erd_artifacts,
    )

    contracts_dir = hub / "model" / "contracts"
    if not (contracts_dir / f"{result.domain}.contract.yaml").is_file():
        return {}
    ontology = None
    ontology_path = hub / "model" / "ontologies" / f"{result.domain}.ttl"
    if ontology_path.is_file():
        try:
            loaded = load_ontology(ontology_path, identity_root=hub, profile=SemanticProfile.RDFS)
            ontology = ContractOntology(loaded, ontology_path)
        except Exception:  # noqa: BLE001 - a diagram never fails an emit; edges go optional
            ontology = None
    return generate_contract_erd_artifacts(contracts_dir, result.domain, ontology)


def _split_diagram_artifacts(domain_artifacts: dict[str, str]) -> dict[str, str]:
    """Lift this domain's Silver ERD out of the dbt emit plan. See
    :func:`~kairos_ontology.core.projections.shared.split_erd_artifacts`."""
    from ..core.projections.shared import split_erd_artifacts

    return split_erd_artifacts(domain_artifacts, "-erd.mmd")


def _emit_diagram_artifacts(result, hub: Path, diagrams: dict[str, str]) -> Path | None:
    """Write one domain's ERDs into ``model/contracts/diagrams``, transactionally.

    Uses the same manifest-owned emit as the dbt project rather than a plain write, so
    a renamed or retired entity's diagram is deleted instead of lingering as a stale
    picture of a model that no longer exists -- and so files this manifest does not own
    (the other domains' diagrams, the merged masters, the contract ERDs written by
    ``project``) are preserved untouched.
    """
    from ..core.compiler.emit import emit_artifacts

    if not diagrams:
        return None
    target = contract_diagrams_dir(hub).resolve(strict=False)
    emit_artifacts(diagrams, target, manifest_name=_diagrams_manifest_name(result.domain))
    return target


def _emit_compile_artifacts(
    result, emit_dir: Path, hub: Path, pending_domains: frozenset[str] = frozenset()
) -> Path:
    from ..core.compiler.emit import EmitPart, emit_artifact_batch
    from ..core.compiler.provenance import provenance_artifact

    target = emit_dir.resolve(strict=False)
    _check_cross_domain_model_collisions(result, target)
    artifacts = result.artifact_dict()
    domain_artifacts = {
        path: content for path, content in artifacts.items() if not _is_shared_artifact(path)
    }
    diagrams = _split_diagram_artifacts(domain_artifacts)
    diagrams.update(_diagram_artifacts(result, hub))
    # DD-218. Domain-owned, not shared: the shared manifest is rewritten by whichever
    # domain emits last, so provenance placed there would describe an arbitrary one.
    scope = getattr(result.plan, "scope", None) if result.plan is not None else None
    if scope is not None:
        provenance_path, provenance_content = provenance_artifact(scope)
        domain_artifacts[provenance_path] = provenance_content
    shared_artifacts = _reconciled_shared_artifacts(result, target)
    dependency_artifacts = _reconciled_dbt_dependencies(result, target, pending_domains)
    # One transaction for the domain's own, shared and dependency manifests (#598). They
    # used to be three emits, each staging and swapping the whole dbt project, behind a
    # preflight that validated all three first so a failing later one could not leave an
    # earlier one committed. The batch validates each part against the state the earlier
    # parts leave and commits all or nothing, which is that guarantee without the copies.
    parts = [
        EmitPart(domain_artifacts, _domain_manifest_name(result.domain)),
        EmitPart(shared_artifacts, _SHARED_MANIFEST_NAME, tuple(shared_artifacts)),
    ]
    if dependency_artifacts is not None:
        parts.append(EmitPart(dependency_artifacts, _DEPENDENCY_MANIFEST_NAME))
    emit_artifact_batch(parts, target)
    _emit_diagram_artifacts(result, hub, diagrams)
    return target


@click.command(name="compile")
@click.argument("domains", nargs=-1)
@click.option(
    "--all",
    "all_domains",
    is_flag=True,
    help="Compile every domain declared by a binding in this hub. Each domain is still "
    "compiled independently and emitted atomically; they only share this process's "
    "read-only parse caches.",
)
@click.option("--check", "check_mode", is_flag=True, help="Validate without writing files.")
@click.option("--explain", "explain_mode", is_flag=True, help="Explain the normalized plan.")
@click.option(
    "--emit",
    "emit_mode",
    is_flag=True,
    help="Atomically emit generated dbt artifacts to the fixed canonical location "
    "<repo>/ontology-hub-publish/medallion/dbt (sibling of the hub). The target is "
    "not configurable. Requires --confirm-emit.",
)
@click.option(
    "--confirm-emit",
    "confirm_emit",
    is_flag=True,
    help="Required alongside --emit. Confirms this is an explicit, execution-phase "
    "invocation (owned by kairos-execute-project) — prevents design-time skills "
    "from accidentally emitting compiled artifacts.",
)
@click.option(
    "--format",
    "output_format",
    type=click.Choice(("text", "json")),
    default="text",
    show_default=True,
)
@click.option(
    "--quiet",
    "-q",
    "quiet",
    is_flag=True,
    default=False,
    help="Suppress per-domain progress lines (they go to stderr, so --format json is "
    "unaffected either way).",
)
@click.option(
    "--no-cache",
    "no_cache",
    is_flag=True,
    help="Bypass the ontology-closure parse cache and force a clean reparse. Use after "
    "manually editing a hub's .cache/ontology-parse/ directory, or when debugging a "
    "suspected stale-cache result.",
)
def compile_cmd(
    domains: tuple[str, ...],
    all_domains: bool,
    check_mode: bool,
    explain_mode: bool,
    emit_mode: bool,
    confirm_emit: bool,
    output_format: str,
    quiet: bool,
    no_cache: bool,
) -> None:
    """Check, explain, or emit one or more v5 DOMAINS from the current hub.

    ``--check`` and ``--explain`` may be combined in a single invocation to get both
    the diagnostic stream and the structured explain report together. ``--emit`` is
    the only side-effecting mode and remains mutually exclusive with the other two.

    Accepting several domains at once (#598) is a wall-clock fix, not a semantic one.
    The alignment gates resolve the entire reference-model vocabulary — work that is
    identical for every domain — so a release loop of N separate invocations paid that
    cost N times. One invocation pays it once and still compiles each domain
    independently, emitting each domain's artifacts atomically on its own.

    For a domain with a Gold profile, ``--check`` also judges the product against the
    Kairos Best Practice Analyzer profile (DD-238, ``docs/guide/BPA_PROFILE.md``).
    Blocking: ``gold.dax-column-unqualified``, ``gold.dax-measure-qualified``,
    ``gold.dax-measure-reference-by-id``, ``gold.measure-display-name-invalid``,
    ``gold.measure-display-name-collision``, ``gold.unknown-relationship-cross-filter``
    and the ``kairos-ext:bpaIgnoreRule`` checks (``gold.bpa-ignore-malformed``,
    ``gold.bpa-unknown-rule``, ``gold.bpa-ignore-wrong-scope``,
    ``gold.bpa-ignore-unused``). Warnings, which never block:
    ``gold.description-missing``, ``gold.float-column``, ``gold.dax-division-operator``.

    After the domains compile, ``--check`` also shapes every Gold product whose member
    domains all compiled in the same run, and reports the model-shape practices it breaks
    (DD-240, ``docs/guide/practices/semantic-model.md``). Warnings:
    ``gold.ambiguous-path``, ``gold.fact-to-fact``, ``gold.snowflake-chain``,
    ``gold.fact-without-date``, ``gold.snapshot-shape``, ``gold.bridge-weight-unused``,
    ``gold.duplicate-dimension``, ``gold.unconnected-table``. Info (Kimball advice):
    ``gold.role-playing-dimension``, ``gold.star-schema``, ``gold.semi-additive-sum``,
    ``gold.measure-on-dimension``, ``gold.bridge-unweighted``,
    ``gold.product-spans-processes``, ``gold.table-name-role``. They never block. A product
    with a member domain missing from the run is named and skipped; use ``--all`` to check
    every product.
    """
    if emit_mode and (check_mode or explain_mode):
        raise click.UsageError("--emit cannot be combined with --check or --explain")
    if not emit_mode and not check_mode and not explain_mode:
        raise click.UsageError(
            "exactly one of --emit, or at least one of --check/--explain, is required"
        )
    if emit_mode and not confirm_emit:
        raise click.UsageError(
            "--emit requires --confirm-emit. Emitting is an execution-phase action "
            "owned by kairos-execute-project — design skills (kairos-design-mapping, "
            "kairos-design-domain) must never pass --emit. If you are "
            "kairos-execute-project running after a successful check and explicit "
            "output-path confirmation, pass --confirm-emit."
        )
    if all_domains and domains:
        raise click.UsageError(
            "--all already compiles every domain in the hub; do not also name DOMAINS."
        )
    mode = (
        CompileMode.EMIT if emit_mode else CompileMode.CHECK if check_mode else CompileMode.EXPLAIN
    )
    # Reading an already-warm ontology-parse cache is never a write, so it is safe to
    # leave enabled process-wide for every mode; only --no-cache turns it off.
    ontology_loader.CACHE_ENABLED = not no_cache
    found_hub = find_hub_root(Path.cwd(), require_model=True)
    hub = found_hub or Path.cwd()
    # The Silver ERDs rendered by --emit take their layout from kairos.yaml (#855).
    from ..core.projections.shared import configure_mermaid_layout

    configure_mermaid_layout(hub)

    if all_domains:
        selected = _hub_domains(hub)
        if not selected:
            raise click.ClickException(
                "--all found no domains: no integration/bindings/*.binding.yaml in this "
                "hub declares a metadata.domain."
            )
    else:
        # dict.fromkeys, not set: a caller who names the same domain twice gets it
        # compiled once, in the order they asked for.
        selected = list(dict.fromkeys(domains))
        if not selected:
            raise click.UsageError(
                "provide at least one DOMAIN, or --all to compile every domain in the hub."
            )

    payloads: list[dict[str, Any]] = []
    failed: list[str] = []
    #: The compile plans of the domains that succeeded, for the Gold product pass.
    plans: dict[str, Any] = {}
    # DD-133/140: --emit is the one mode allowed to write into the hub, so it is the
    # one mode that may populate the on-disk caches. The scope has to cover the gates,
    # not just compile_domain: the DD-180/DD-169 gates are what resolve the reference
    # corpus, so the reference-index cache is computed there and would never be
    # persisted if writes only opened later. --check/--explain get scope(False) and
    # remain write-free. Scoped, not assigned, so the flag cannot leak into unrelated
    # later calls sharing this process.
    total = len(selected)
    if mode is CompileMode.EMIT:
        # The one compile mode that writes, so the one that keeps a default run log.
        from .run_log import start_run_log

        # Outside a hub no run log is kept, as for emit-gold: the cwd fallback above is
        # for the compile itself, not a reason to write .kairos/ somewhere arbitrary.
        start_run_log(found_hub, "compile")
    with ontology_loader.cache_write_scope(not no_cache and mode is CompileMode.EMIT):
        for index, one in enumerate(selected, start=1):
            with spans.task_span("domain", one, **{"kairos.domain": one}) as span:
                _announce_domain_start(one, index, total, quiet=quiet)
                succeeded, payload = _compile_one_domain(
                    hub,
                    one,
                    mode,
                    check_mode=check_mode,
                    explain_mode=explain_mode,
                    emit_mode=emit_mode,
                    no_cache=no_cache,
                    output_format=output_format,
                    whole_hub=all_domains,
                    quiet=quiet,
                    # Emit keeps them too: the product step checks every product
                    # and writes its grant table source (DD-263).
                    plans=plans if check_mode or emit_mode else None,
                    # #1083: the domains this whole-hub run has still to emit, this one
                    # included (its own recorded state is replaced by this emit).
                    pending_domains=(
                        frozenset(selected[index - 1 :])
                        if all_domains and emit_mode
                        else frozenset()
                    ),
                )
                if not succeeded and span.status == "ok":
                    span.set_status("error")
                events.emit(
                    events.COMPILE_DOMAIN_COMPLETED,
                    logging.INFO,
                    f"compile {one} completed",
                    domain=one,
                    index=index,
                    total=total,
                    duration_ms=int((perf_counter() - span.started) * 1000),
                    succeeded=succeeded,
                )
            if payload is not None:
                payloads.append(payload)
            if not succeeded:
                failed.append(one)

    if mode is CompileMode.EMIT:
        with spans.task_span("stage", "erd"):
            _regenerate_master_silver_erd(hub)
    product_errors = False
    if check_mode or emit_mode:
        shaped_products: dict[str, Any] = {}
        checked_products = _gold_product_checks(hub, plans, shaped_products)
        _report_gold_product_checks(checked_products, payloads, output_format)
        if emit_mode:
            with spans.task_span("stage", "gold-security"):
                _emit_product_security(hub, shaped_products)
        # #1168: the one product-level finding that fails the run -- an exclusion that
        # applies in no product is the fail-closed check no single product can make.
        product_errors = any(
            getattr(item.severity, "value", item.severity) == "error"
            for _name, diagnostics, _note in checked_products
            for item in diagnostics
        )

    if output_format == "json" and payloads:
        # An explicitly named single domain keeps the exact object shape every existing
        # consumer parses. --all always returns an array: its arity is decided by the
        # hub, not the caller, so a shape that flips between a one-domain and a
        # two-domain hub would break a script on hub shape alone.
        single = len(selected) == 1 and not all_domains
        document: Any = payloads[0] if single else payloads
        click.echo(json.dumps(document, indent=2, sort_keys=True))

    if len(selected) > 1:
        # A failure must not be readable as "the loop finished", and one domain's
        # failure must not silently skip the rest.
        #
        # Under --format json stdout carries the payload and nothing else, so this
        # progress line goes to stderr there: a consumer runs the output through a JSON
        # parser, and a trailing human summary makes the whole document unparseable.
        click.echo(
            f"{'✗' if failed else '✓'} {len(selected) - len(failed)}/{len(selected)} "
            "domain(s) compiled",
            err=bool(failed) or output_format == "json",
        )
        if failed:
            click.echo(f"  failed: {', '.join(failed)}", err=True)
        summary = events.render_run_summary()
        if summary and output_format != "json":
            # One grouped table after the interleaved per-domain lines, so a CI log
            # shows where the findings are without scrolling (#1011).
            click.echo("Diagnostics by task:")
            for line in summary:
                click.echo(line)
    if failed or product_errors:
        raise click.exceptions.Exit(1)


def _regenerate_master_silver_erd(hub: Path) -> None:
    """Recompute the hub-wide bound Silver ERD from whatever domains are on disk.

    ``generate_master_erd`` is a pure disk-scan-and-merge over every
    ``docs/diagrams/**/*-erd.mmd`` already emitted under the dbt publish root, so this is
    safe to call after any single-domain ``--emit`` in a multi-domain hub: it reflects
    every domain emitted so far, not just the one(s) this invocation compiled. Ported
    from the legacy ``run_projections`` orchestrator (DD-011), whose dbt/silver targets
    are retired and unreachable; that call site is now commented out.
    """
    from ..core.projections.medallion_silver_projector import (
        MASTER_ERD_NAME,
        generate_master_erd,
    )

    from ..core.hub_config import hub_display_name

    diagrams_dir = contract_diagrams_dir(hub)
    master_mmd = generate_master_erd(
        diagrams_dir,
        hub_name=hub_display_name(hub),
        # Cross-domain foreign keys come from the per-domain constraint documents,
        # which are dbt's own inputs and stay in the publish root.
        metadata_path=publish_root(hub) / _DBT_EMIT_SUBPATH / "metadata",
    )
    if master_mmd is None:
        return
    diagrams_dir.mkdir(parents=True, exist_ok=True)
    write_text_lf(diagrams_dir / MASTER_ERD_NAME, master_mmd)


def _hub_domains(hub: Path) -> list[str]:
    """Every domain declared by a binding in this hub, sorted.

    The same discovery the scaffolded release workflow used to inline as a shell
    one-liner over ``metadata.domain``; reuses ``hub_inspection``'s reader rather than
    adding another glob of the bindings directory.
    """
    from ..core.hub_inspection import _binding_domains

    counts, _ = _binding_domains(hub / "integration" / "bindings")
    return sorted(name for name in counts if name)


def _gate_payload(
    domain: str, mode: CompileMode, diagnostics: list, *, gate: str | None = None
) -> dict[str, Any]:
    """Shape a gate refusal like any other compile result (#598 follow-up).

    A gate returns before there is a ``CompileResult``, so a refused domain used to
    contribute no JSON at all -- under ``--all`` it simply vanished from the array and
    a consumer saw 13 of 14 entries with no machine-readable reason. Same keys as
    :func:`_payload`, so one parser handles both.

    Also the one place a refusal reaches the run log (#1011): each diagnostic is logged
    under *gate*, which defaults to the gate span it is refused in, and that span and its
    domain are marked refused.
    """
    if gate is None:
        span = spans.current_span()
        gate = span.name if span is not None and span.kind == "gate" else "gate"
    for diagnostic in diagnostics:
        events.log_diagnostic(diagnostic, command="compile", domain=domain, gate=gate)
    spans.mark_refused()
    return {
        "domain": domain,
        "mode": mode.value if hasattr(mode, "value") else str(mode),
        "succeeded": False,
        "provenance_hash": "",
        "operation_id": current_operation_id(),
        "diagnostics": [asdict(item) for item in diagnostics],
        "explain": None,
        "artifacts": [],
    }


def _gate_failure(
    domain: str, mode: CompileMode, gate_id: str, exc: BaseException
) -> dict[str, Any]:
    """Report a gate that could not be evaluated as a failure (DD-234 §1b).

    These guards were wrapped in ``except Exception: pass`` so a broken one could not
    break an unrelated compile. The intent was sound and the effect was that "the guard
    crashed" and "the guard passed" produced identical output -- a gate whose failure
    mode is *pass* is an advisory with a strict-sounding name.

    A gate that cannot run has not been satisfied. It says so, names itself, and carries
    the exception so the operator can tell a toolkit bug from a malformed hub file.
    """
    from ..core.gates import gate_by_id

    gate = gate_by_id(gate_id)
    click.echo(f"✗ the {gate_id} gate could not be evaluated: {exc}", err=True)
    if gate is not None:
        click.echo(f"    {gate.summary}", err=True)
    click.echo(
        "    A gate that cannot run has not passed. Fix the input it reads, or report "
        "this as a toolkit defect.",
        err=True,
    )
    return _gate_payload(
        domain,
        mode,
        [
            CompileDiagnostic(
                code="gate.evaluation-failed",
                message=f"{gate_id} could not be evaluated: {type(exc).__name__}: {exc}",
                rule_id=gate.rule_id if gate is not None else "DD-234",
            )
        ],
        gate=gate_id,
    )


def _stale_dependent_domains(hub: Path, emit_target: Path, emitted: str) -> tuple[str, ...]:
    """Return the other domains whose committed output no longer matches the hub (#796).

    A domain's provenance sidecar records the sha256 of every authored file in its
    transitive import closure, so editing one domain's `.ttl` or contract invalidates the
    recorded provenance of every domain that imports it, directly or transitively. A
    per-domain emit refreshes only the domain it was given, reports success, and leaves
    the rest of the committed tree stale -- which nothing notices until CI's drift gate
    re-emits everything and produces a large hash-only diff.

    The toolkit already holds what it needs to say so: each sidecar enumerates its inputs
    with their digests, so the answer is a lookup against the working tree, not an
    inference. Reported, never fatal -- the output that was written is correct, just
    incomplete.
    """
    metadata = emit_target / "metadata"
    if not metadata.is_dir():
        return ()
    digests: dict[str, str | None] = {}

    def digest(name: str) -> str | None:
        if name not in digests:
            # The sidecar is toolkit-generated, but it is still a file on disk this
            # reads paths out of, so keep the lookup inside the hub.
            candidate = Path(name)
            if candidate.is_absolute() or ".." in candidate.parts:
                digests[name] = None
                return digests[name]
            path = hub / candidate
            try:
                content = path.read_text(encoding="utf-8")
            except OSError:
                # An input that cannot be read now cannot be compared. Staying quiet is
                # right: the drift gate is the backstop, and a false alarm here would
                # train people to ignore this warning.
                digests[name] = None
            else:
                digests[name] = hashlib.sha256(content.encode("utf-8")).hexdigest()
        return digests[name]

    stale: set[str] = set()
    for sidecar in sorted(metadata.glob("*.provenance.json")):
        try:
            document = json.loads(sidecar.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        domain = document.get("domain")
        if not isinstance(domain, str) or domain == emitted:
            continue
        for item in document.get("inputs", ()):
            if not isinstance(item, dict):
                continue
            name, recorded = item.get("name"), item.get("sha256")
            if not isinstance(name, str) or not isinstance(recorded, str):
                continue
            current = digest(name)
            if current is not None and current != recorded:
                stale.add(domain)
                break
    return tuple(sorted(stale))


def _log_stale_dependents(domain: str, stale: tuple[str, ...]) -> None:
    """Put the stale-dependents warning in the run log, whatever the console shows."""
    for other in stale:
        events.log_diagnostic(
            _note(
                "compile.stale-dependent",
                "warning",
                f"{other}: committed output records authored inputs that changed since it "
                "was emitted; run: kairos-ontology compile --all --emit --confirm-emit",
                rule_id="#796",
            ),
            command="compile",
            domain=domain,
            gate="emit",
        )


def _report_stale_dependents(domains: tuple[str, ...], *, quiet: bool) -> None:
    if not domains or quiet:
        return
    click.echo(
        f"! {len(domains)} other domain(s) record authored inputs that have changed "
        "since they were emitted;"
    )
    click.echo(f"  their committed output is now stale: {', '.join(domains)}")
    click.echo("  run: kairos-ontology compile --all --emit --confirm-emit")


def _compile_one_domain(
    hub: Path,
    domain: str,
    mode: CompileMode,
    *,
    check_mode: bool,
    explain_mode: bool,
    emit_mode: bool,
    no_cache: bool,
    output_format: str,
    whole_hub: bool = False,
    quiet: bool = False,
    plans: dict[str, Any] | None = None,
    pending_domains: frozenset[str] = frozenset(),
) -> tuple[bool, dict[str, Any] | None]:
    """Run every gate, then compile, for exactly one domain.

    Returns ``(succeeded, json payload or None)``. Gate failures report themselves and
    return ``False`` rather than exiting the process, so a multi-domain invocation
    reports every domain instead of stopping at the first one; the caller turns any
    failure into the non-zero exit.
    """
    # Domain-scoped (issue #389/#390): every gate here is scoped to this one domain, so
    # an unresolved DD-148 judgment tagged to a different domain no longer blocks this
    # domain's compile; cross-cutting or matching-domain judgments still do. That scoping
    # is also what makes a multi-domain invocation safe: one domain's gate failure is
    # reported against that domain and leaves the others' verdicts untouched.
    with spans.task_span("gate", "discovery.unresolved-judgment"):
        discovery_errors = check_discovery_gate(hub, domains=[domain])
        if discovery_errors:
            for error in discovery_errors:
                click.echo(f"✗ {error}", err=True)
            return False, _gate_payload(
                domain,
                mode,
                [
                    CompileDiagnostic(code="discovery.unresolved-judgment", message=str(error))
                    for error in discovery_errors
                ],
            )

    # Ontology integrity, at the stage the damage is done (DD-163). Binding authoring is
    # where an agent is under pressure to make `binding.unknown-property` go away, and
    # minting the missing term locally is the fastest way to do it. validate would catch
    # the result, but not until a later stage -- the previous run's cross-domain
    # duplicates reached a dbt build failure before anything objected.
    #
    # Scoped to this domain and to the non-degradable subset only: a compile must not be
    # blocked by another domain's boundary divergence, and these two codes are
    # correctness failures a hub can always fix itself.
    # DD-169: the last point before a binding makes an omission permanent. Compile is
    # what a binding author runs, so gating it here is what "close the gap before entity
    # binding" actually means in practice.
    # DD-180: check the anchor before the columns. An unanchored table is the larger
    # omission — none of its columns can map well, and reporting a hundred homeless
    # columns underneath it describes the symptom while hiding the cause.
    # DD-234: ask whether the evidence exists before asking what it says. Both gates
    # below are built on a report that degrades gracefully -- an unreadable file is
    # skipped, an absent directory yields nothing -- so "no findings" and "nothing was
    # read" arrived here indistinguishable. On one real hub, deleting _analysis/ took
    # the DD-169 gate from 661 findings to a clean pass.
    with spans.task_span("gate", "alignment.evidence-missing"):
        try:
            from ..core.alignment_report import alignment_evidence_gaps

            evidence_gaps = alignment_evidence_gaps(hub)
        except Exception as exc:  # noqa: BLE001 - reported as a gate failure, not swallowed
            return False, _gate_failure(domain, mode, "alignment.evidence-missing", exc)
        if evidence_gaps:
            click.echo(
                f"✗ the gap gates for '{domain}' cannot read the evidence they judge:",
                err=True,
            )
            for gap in evidence_gaps:
                click.echo(f"    {gap.detail}", err=True)
                click.echo(f"      ↪ {gap.remediation}", err=True)
            return False, _gate_payload(
                domain,
                mode,
                [
                    CompileDiagnostic(
                        code="alignment.evidence-missing",
                        message=gap.describe(),
                        rule_id="DD-234",
                    )
                    for gap in evidence_gaps
                ],
            )

    with spans.task_span("gate", "alignment.table-unanchored"):
        try:
            from ..core.alignment_report import (
                render_unanchored_guidance,
                undecided_unanchored_tables,
            )

            unanchored = undecided_unanchored_tables(hub, domains=[domain])
        except Exception as exc:  # noqa: BLE001 - reported as a gate failure, not swallowed
            return False, _gate_failure(domain, mode, "alignment.table-unanchored", exc)
        if unanchored:
            click.echo(
                f"✗ {len(unanchored)} table(s) in '{domain}' have no reference class and no "
                "recorded decision. Their columns cannot map well until this is resolved:",
                err=True,
            )
            for line in render_unanchored_guidance(unanchored).splitlines()[2:]:
                click.echo(line, err=True)
            click.echo(
                "  Or record a table-level disposition to accept the table as out of scope.",
                err=True,
            )
            return False, _gate_payload(
                domain,
                mode,
                [
                    CompileDiagnostic(
                        code="alignment.table-unanchored",
                        message=(
                            f"{table.system}.{table.table} has no reference class and no "
                            f"recorded decision (status: {table.status})"
                        ),
                        rule_id="DD-180",
                    )
                    for table in unanchored
                ],
            )

    with spans.task_span("gate", "alignment.gap-column-undecided"):
        try:
            from ..core.alignment_report import GAP_RESOLUTIONS, undecided_gap_columns

            undecided = undecided_gap_columns(hub, domains=[domain])
        except Exception as exc:  # noqa: BLE001 - reported as a gate failure, not swallowed
            return False, _gate_failure(domain, mode, "alignment.gap-column-undecided", exc)
        if undecided:
            click.echo(
                f"✗ {len(undecided)} source column(s) in '{domain}' carry real business data "
                "with no canonical home and no recorded decision:",
                err=True,
            )
            for column in undecided[:10]:
                note = column.read_by_note()
                click.echo(
                    f"    {column.system}.{column.table}.{column.column} "
                    f"({column.data_type}) [{column.reason}]" + (f" — {note}" if note else ""),
                    err=True,
                )
            if len(undecided) > 10:
                click.echo(f"    … and {len(undecided) - 10} more", err=True)
            click.echo("  Resolve each by one of:", err=True)
            for resolution in GAP_RESOLUTIONS:
                click.echo(f"    - {resolution}", err=True)
            return False, _gate_payload(
                domain,
                mode,
                [
                    CompileDiagnostic(
                        code="alignment.gap-column-undecided",
                        message=(
                            f"{column.system}.{column.table}.{column.column} "
                            f"({column.data_type}) carries business data with no canonical "
                            f"home and no recorded decision [{column.reason}]"
                        ),
                        rule_id="DD-169",
                    )
                    for column in undecided
                ],
            )

    with spans.task_span("gate", "ontology.integrity"):
        integrity_failures = _domain_integrity_failures(hub, domain)
        if integrity_failures:
            for finding in integrity_failures:
                click.echo(f"✗ {finding.message}", err=True)
                click.echo(f"  ↪ {finding.remediation}", err=True)
            click.echo(
                "✗ ontology integrity must pass before a binding compiles; "
                "run 'kairos-ontology validate --all' for the full picture",
                err=True,
            )
            return False, _gate_payload(
                domain,
                mode,
                [
                    CompileDiagnostic(
                        code="ontology.integrity",
                        message=f"{finding.message} -> {finding.remediation}",
                        rule_id="DD-163",
                    )
                    for finding in integrity_failures
                ],
            )

    # Cache-write permission is opened by the caller, around the whole domain loop, so
    # that it also covers the gates above (see compile_cmd).
    with spans.task_span("gate", "compile") as span:
        result = compile_domain(hub, domain, mode)
        for diagnostic in result.diagnostics.ordered:
            events.log_diagnostic(diagnostic, command="compile", domain=domain, gate="compile")
        if not result.succeeded:
            span.set_status("error")
        if check_mode and result.succeeded:
            _log_deferred(domain, result)
    if check_mode and explain_mode:
        # Both diagnostics and the explain report are already computed as part of the
        # same plan (CompileResult always carries both), so this is a free relabel —
        # not a second compile.
        result = replace(result, mode="check+explain")
    emit_target = None
    stale_dependents: tuple[str, ...] = ()
    if emit_mode and result.can_emit:
        # The emit location is fixed and not configurable: derived dbt artifacts
        # always land in the sibling publish root, never inside the hub.
        with spans.task_span("stage", "emit"):
            requested_target = publish_root(hub) / _DBT_EMIT_SUBPATH
            emit_target = _emit_compile_artifacts(
                result, requested_target, hub, pending_domains
            )
            # Only meaningful for a partial emit: `--all` has just refreshed everything,
            # so anything it would report is already fixed (#796).
            if not whole_hub:
                stale_dependents = _stale_dependent_domains(hub, emit_target, domain)
                _log_stale_dependents(domain, stale_dependents)
    if plans is not None and result.succeeded and result.plan is not None:
        plans[domain] = result.plan
    payload = _payload(result) if output_format == "json" else None
    if payload is not None and stale_dependents:
        payload["stale_dependent_domains"] = list(stale_dependents)
    if payload is None:
        for diagnostic in result.diagnostics.ordered:
            click.echo(diagnostic.render(), err=not result.succeeded)
        if result.succeeded:
            if check_mode:
                click.echo(f"✓ {domain}: compile check passed")
                _report_deferred_bridges(domain, result)
            if explain_mode:
                report = result.explain
                click.echo(f"✓ {domain}: {len(report.entities)} entity binding(s)")
                for entity in report.entities:
                    click.echo(
                        f"  {entity.name}: {entity.source} → {entity.target_class} "
                        f"[grain: {', '.join(entity.grain)}]"
                    )
                    for gm in entity.grain_mechanisms:
                        click.echo(
                            f"    grain: {gm.column} via {gm.mechanism}"
                            + (f" → {gm.output}" if gm.output else "")
                        )
                    for rel in entity.relationship_shapes:
                        joins = f" on ({', '.join(rel.join)})" if rel.join else ""
                        temporal = " temporal" if rel.temporal else ""
                        click.echo(
                            f"    rel: {rel.property} → {rel.target} "
                            f"[{rel.cardinality}, {rel.mode}{temporal}]{joins}"
                        )
                    for check in entity.quality:
                        emitted = f" → {check.emitted_test}" if check.emitted_test else ""
                        columns = f"({', '.join(check.columns)})" if check.columns else ""
                        click.echo(f"    dq: {check.kind}{columns}{emitted}")
                    for rule in entity.data_quality:
                        quarantine = f" quarantine={rule.quarantine}" if rule.quarantine else ""
                        click.echo(
                            f"    dq-rule: {rule.rule_id} [{rule.kind}] "
                            f"scope={rule.scope} action={rule.action} "
                            f"severity={rule.severity}{quarantine}"
                        )
                        click.echo(f"      → {rule.result_model}")
                        click.echo(f"      → {rule.result_test}")
                for path in report.artifact_paths:
                    click.echo(f"  {path}")
            if emit_mode:
                click.echo(
                    f"✓ {domain}: emitted {len(result.artifacts)} artifact(s) to {emit_target}"
                )
                _report_stale_dependents(stale_dependents, quiet=quiet)
    return result.succeeded, payload
