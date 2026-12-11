# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Profile-driven Gold data-product projection (DD-112/DD-113)."""

from __future__ import annotations

from ..adapters import FABRIC_WAREHOUSE

from dataclasses import replace
from pathlib import Path
from collections.abc import Sequence
from typing import TYPE_CHECKING, Mapping

from rdflib import Graph

from .dbt import (
    DbtInputs,
    bind_sources,
    collect_materialization,
    normalize_contract,
    plan_materialization,
    render_project,
    shape_project,
)
from .dbt.gold_security.security_declared import check_security_declared
from .dbt.gold_connection import (
    GoldProductConfig,
    load_gold_databricks_connection,
    load_gold_direct_lake_connection,
)
from .dbt.gold_render import render_powerbi_artifacts
from .dbt.gold_materialize import materialize_gold_product
from .dbt.gold_shape import (
    GoldDomainInput,
    shape_gold_product,
    shape_gold_products,
    with_security,
)
from .dbt.gold_specs import DimensionalGoldSpec, GoldContractError
from .dbt.capabilities import negotiate_capabilities
from .dbt.policy_bind import bind_product_model, load_product_security
from .dbt.policy_common import PolicyNormalizationError
from .dbt.policy_normalize import normalize_product_model
from .dbt.policy_specs import (
    AdapterCapability,
    CapabilityRequirementSpec,
    CapabilityResultSpec,
    MedallionPolicySpec,
    ProductModelSpec,
    SecurityPolicySpec,
)
from .dbt.specs import ForeignKeyPolicy, SilverRegistry
from ..determinism import resolve_generated_at
from .shared import mermaid_frontmatter, mermaid_provenance_comment, strip_mermaid_header
from .dbt.gold_specs import GoldProductLogicalSpec, GoldProductPhysicalSpec

if TYPE_CHECKING:
    from ..compiler.plan import CompilePlan


def _domain_input(compile_plan: "CompilePlan", *, shared: bool = False) -> GoldDomainInput:
    """Validate one compile plan and reduce it to the inputs Gold shaping needs."""
    if compile_plan.blocked:
        raise GoldContractError(
            "gold.compile-plan-blocked",
            "Gold cannot consume a blocked compiler plan",
            rule_id="DD-133-downstream",
        )
    shaped = compile_plan.shaped_project
    contract = compile_plan.normalized_contract
    registry = compile_plan.silver_registry
    if (
        shaped is None
        or contract is None
        or compile_plan.materialization_plan is None
        or registry is None
    ):
        raise GoldContractError(
            "gold.compile-plan-incomplete",
            "Gold requires a shaped compiler plan with a Silver registry",
            rule_id="DD-133-downstream",
        )
    return GoldDomainInput(
        policy=contract.policy,
        registry=registry,
        silver_models=shaped.silver_models,
        foreign_keys=contract.fk_classification,
        ontology_name=compile_plan.resolution.ontology_name,
        ontology_version=compile_plan.resolution.ontology_version,
        shared=shared,
    )


def product_model_path(hub_root: str | Path, product_name: str) -> Path:
    """``model/products/<product>.ttl``: one product's semantic-model assets (DD-266)."""
    return Path(hub_root) / "model" / "products" / f"{product_name}.ttl"


def load_product_model(hub_root: str | Path | None, product_name: str) -> ProductModelSpec | None:
    """The product's normalized semantic-model file, or None when it has none.

    A product without a file has no measures, date roles or other model assets: that is a
    valid product (DD-266), not an error.
    """
    if hub_root is None:
        return None
    path = product_model_path(hub_root, product_name)
    if not path.is_file():
        return None
    try:
        return normalize_product_model(bind_product_model(path, product_name))
    except PolicyNormalizationError as error:
        raise GoldContractError(
            error.code,
            f"{error} ({path.as_posix()})",
            rule_id=error.rule_id,
            resource_uri=error.resource_uri,
        ) from error
    except SyntaxError as error:  # rdflib reports Turtle errors as BadSyntax
        raise GoldContractError(
            "gold.product-file-unparseable",
            f"{path.as_posix()} is not valid Turtle: {error}",
            rule_id="DD-266-product-model",
        ) from error


def with_product_model(
    members: tuple[GoldDomainInput, ...], model: ProductModelSpec | None, product_name: str
) -> tuple[GoldDomainInput, ...]:
    """Add the product's semantic-model assets to its domains (DD-266).

    The assets become one more member, which holds no tables and is not a domain. Two
    things are table-level and go to the domain that owns them: each ``goldHideColumn``
    value, to the domain authoring its table, and each date role, to the domain declaring
    its calendar profile. A value naming no table stays on the product member, where
    shaping fails it as unknown. A date role on a calendar no domain of the product
    declares fails here.
    """
    gold = model.gold if model is not None else None
    roles = dict(model.calendar_roles) if model is not None else {}
    calendars = {
        member.policy.gold.calendar.resource_uri
        for member in members
        if member.policy.gold.calendar is not None
    }
    unknown = sorted(set(roles) - calendars)
    if unknown:
        raise GoldContractError(
            "gold.product-calendar-unknown",
            (
                f"Gold product {product_name!r} authors rolePlayingDate on {', '.join(unknown)}, "
                "which no domain of the product declares as its calendarProfile"
            ),
            rule_id="DD-266-product-model",
            resource_uri=unknown[0],
        )
    hidden = tuple(gold.hidden_columns) if gold is not None else ()
    owners: dict[str, int] = {}
    for index, member in enumerate(members):
        for table in member.policy.gold.tables:
            owners.setdefault(table.table_name.value.casefold(), index)
    routed: dict[int, list[str]] = {}
    unresolved: list[str] = []
    for value in hidden:
        index = owners.get(value.split(".", 1)[0].casefold()) if "." in value else None
        if index is None:
            unresolved.append(value)
        else:
            routed.setdefault(index, []).append(value)

    def domain(index: int, member: GoldDomainInput) -> GoldDomainInput:
        policy_gold = member.policy.gold
        calendar = policy_gold.calendar
        if calendar is not None:
            calendar = replace(
                calendar,
                role_playing_dates=replace(
                    calendar.role_playing_dates, value=roles.get(calendar.resource_uri, ())
                ),
            )
        policy_gold = replace(
            policy_gold,
            calendar=calendar,
            hidden_columns=tuple(policy_gold.hidden_columns) + tuple(routed.get(index, ())),
        )
        return replace(member, policy=replace(member.policy, gold=policy_gold))

    updated = tuple(domain(index, member) for index, member in enumerate(members))
    if gold is None:
        return updated
    primary = members[0]
    product_gold = replace(
        gold,
        profile=primary.policy.gold.profile,
        schema=primary.policy.gold.schema,
        hidden_columns=tuple(unresolved),
    )
    return updated + (
        GoldDomainInput(
            policy=replace(primary.policy, gold=product_gold),
            registry=SilverRegistry(names=(), columns=()),
            silver_models=(),
            foreign_keys=ForeignKeyPolicy((), (), ()),
            ontology_name=product_name,
            ontology_version=primary.ontology_version,
            product_model=True,
        ),
    )


def security_folder(hub_root: str | Path) -> Path:
    """``model/security/``: every Gold product's security policy (DD-263)."""
    return Path(hub_root) / "model" / "security"


def product_security_policy(
    hub_root: str | Path | None, product_name: str
) -> SecurityPolicySpec | None:
    """The product's policy from ``model/security/``, or None when it has none.

    Raises on an authoring error of this product's policy, or of a policy that names no
    product (which could have been meant for this one).
    """
    if hub_root is None:
        return None
    loaded = load_product_security(security_folder(hub_root))
    findings = loaded.findings_for(product_name)
    if findings:
        raise GoldContractError.collected(
            [
                GoldContractError(
                    item.code,
                    item.message + (f" ({item.source_path})" if item.source_path else ""),
                    rule_id="DD-263-security",
                    resource_uri=item.resource_uri,
                )
                for item in findings
            ]
        )
    return loaded.policies.get(product_name)


def secure_product(
    logical: GoldProductLogicalSpec,
    policy: SecurityPolicySpec | None,
    contract_policy: MedallionPolicySpec,
    capability_results: tuple[CapabilityResultSpec, ...],
) -> tuple[GoldProductLogicalSpec, tuple[CapabilityResultSpec, ...]]:
    """Apply *policy* to the shaped product and negotiate the adapter's RLS capability.

    The capability is required per product, where the policy is applied, so an adapter
    without row-level security blocks the product that needs it, and only that one.
    """
    if policy is None:
        return logical, capability_results
    if not isinstance(logical, DimensionalGoldSpec):
        raise GoldContractError(
            "security.unsupported-profile",
            "row-level security is generated for dimensional Gold products only",
            rule_id="DD-263-security",
            resource_uri=policy.resource_uri,
        )
    secured = with_security(logical, policy)
    negotiated = negotiate_capabilities(
        contract_policy.target_adapter.value,
        (CapabilityRequirementSpec(AdapterCapability.SECURITY_RLS_OLS, "gold", "DD-113-security"),),
        contract_policy.deviations,
        current_date=resolve_generated_at().date(),
    )
    return secured, capability_results + negotiated


def plan_gold_from_compile_plan(
    compile_plan: "CompilePlan",
) -> tuple[GoldProductLogicalSpec, GoldProductPhysicalSpec]:
    """Build optional Gold logical/physical plans from canonical Stage 3 Silver."""
    member = _domain_input(compile_plan)
    materialized = compile_plan.materialization_plan
    # DD-266: the domain standing alone is a product of its own name, whose semantic model
    # is ``model/products/<domain>.ttl``.
    model = load_product_model(compile_plan.scope.hub_root, member.ontology_name)
    if model is not None:
        logical = shape_gold_products(
            with_product_model((member,), model, member.ontology_name),
            product_name=member.ontology_name,
            required=True,
        )
    else:
        logical = shape_gold_product(
            member.policy,
            member.registry,
            member.silver_models,
            member.foreign_keys,
            ontology_name=member.ontology_name,
            ontology_version=member.ontology_version,
            required=True,
        )
    assert logical is not None
    physical = materialize_gold_product(
        logical,
        adapter_version=materialized.adapter.version,
        capability_results=materialized.adapter.capability_results,
    )
    return logical, physical


def plan_gold_from_compile_plans(
    compile_plans: "Sequence[CompilePlan]",
    product: GoldProductConfig,
) -> tuple[GoldProductLogicalSpec, GoldProductPhysicalSpec]:
    """Build one Gold product from every participating domain's compile plan (#744).

    Silver compilation stays per domain -- each plan is built exactly as before -- and only
    Gold shaping spans them, which is what lets a fact in one domain join a conformed
    dimension in another. The plans arrive in the product's declared domain order; the
    first is the primary, and supplies the adapter and schema defaults.
    """
    if not compile_plans:
        raise GoldContractError(
            "gold.product-without-domains",
            f"Gold product {product.name!r} has no participating domain",
            rule_id="DD-222-gold-product-scope",
        )
    members = tuple(
        _domain_input(
            plan, shared=plan.resolution.ontology_name in set(product.shared_domains)
        )
        for plan in compile_plans
    )
    # The product's domains are compiled from one hub, which holds its product file.
    hub_root = product.hub_root or compile_plans[0].scope.hub_root
    members = with_product_model(members, load_product_model(hub_root, product.name), product.name)
    logical = shape_gold_products(members, product_name=product.name, required=True)
    assert logical is not None
    policy = product_security_policy(product.hub_root, product.name)
    check_security_declared(
        product.name,
        policy,
        required=product.security_required,
        config_waiver=product.security_waiver,
    )
    materialized = compile_plans[0].materialization_plan
    logical, capability_results = secure_product(
        logical, policy, members[0].policy, materialized.adapter.capability_results
    )
    physical = materialize_gold_product(
        logical,
        adapter_version=materialized.adapter.version,
        capability_results=capability_results,
    )
    return logical, physical


def generate_gold_from_compile_plan(
    compile_plan: "CompilePlan",
) -> dict[str, str]:
    """Render deterministic optional Gold artifacts without rebuilding Silver."""
    logical, physical = plan_gold_from_compile_plan(compile_plan)
    return _render(logical, physical, (compile_plan,))


def generate_gold_from_compile_plans(
    compile_plans: "Sequence[CompilePlan]",
    product: GoldProductConfig,
) -> dict[str, str]:
    """Render one Gold product's artifacts from every participating domain (#744)."""
    logical, physical = plan_gold_from_compile_plans(compile_plans, product)
    return render_gold_product(logical, compile_plans, product, physical=physical)


def render_gold_product(
    logical: GoldProductLogicalSpec,
    compile_plans: "Sequence[CompilePlan]",
    product: GoldProductConfig,
    *,
    physical: GoldProductPhysicalSpec | None = None,
) -> dict[str, str]:
    """Render artifacts from an already-shaped product.

    Separate from :func:`generate_gold_from_compile_plans` so a caller that needs the
    shaped spec as well -- `emit-gold`, which reports insight coverage against it -- does
    not shape the same product twice. Pass *physical* too when the caller already has it,
    so materialization is not repeated either.
    """
    if physical is None:
        materialized = compile_plans[0].materialization_plan
        physical = materialize_gold_product(
            logical,
            adapter_version=materialized.adapter.version,
            capability_results=materialized.adapter.capability_results,
        )
    artifacts = _render(logical, physical, compile_plans, display_name=product.display_name)
    artifacts.update(_insight_brief(logical, product, Path(compile_plans[0].scope.hub_root)))
    artifacts.update(_bus_matrix(logical, product))
    return artifacts


def _bus_matrix(logical: GoldProductLogicalSpec, product: GoldProductConfig) -> dict[str, str]:
    """Render the product's Kimball bus matrix (DD-240): which facts share which dimensions.

    The review artifact for the model-shape practices -- one glance shows a fact with no
    dimensions, a dimension shared by nothing, or a role-playing dimension with no active
    role. Absent for a product with no fact or no dimension.
    """
    from .dbt.gold_shape import CALENDAR_TABLE
    from .dbt.gold_shape_checks import bus_matrix

    calendar = getattr(logical, "calendar", None)
    matrix = bus_matrix(
        tuple(getattr(logical, "tables", ()) or ()),
        tuple(getattr(logical, "relationships", ()) or ()),
        calendar_table=CALENDAR_TABLE if calendar is not None and calendar.approved else "",
    )
    if not matrix:
        return {}
    text = "\n".join(
        [
            f"# {product.display_name or product.name} — bus matrix",
            "",
            "<!-- Generated by kairos-ontology emit-gold (DD-240). Do not edit by hand. -->",
            "",
            "One row per fact, one column per dimension. The model-shape practices it helps "
            "review are in `docs/toolkit/practices/semantic-model.md`.",
            "",
            matrix,
            "",
        ]
    )
    return {f"{product.name}/{product.name}-bus-matrix.md": text}


def _insight_brief(
    logical: GoldProductLogicalSpec,
    product: GoldProductConfig,
    hub_root: Path,
) -> dict[str, str]:
    """Render the persona/KPI brief for this product, when any insight is authored.

    Emitted only when the hub authors insights for this product: a file of headings with
    nothing under them is worse than no file, and every existing hub authors none.
    """
    from ..insights import check_coverage, load_insights, render_insight_brief

    insight_set = load_insights(hub_root)
    insights = insight_set.for_product(product.name)
    if not insights:
        return {}
    coverage = check_coverage(insights, logical)
    return {
        f"{product.name}/{product.name}-insight-brief.md": render_insight_brief(
            product.name, insight_set, coverage
        )
    }


def insight_coverage_for(
    logical: GoldProductLogicalSpec,
    product: GoldProductConfig,
    hub_root: Path,
):
    """Return coverage for this product's *confirmed* insights, for CLI reporting.

    Only confirmed ones: a `draft` insight is a proposal nobody has agreed to, usually
    written by an agent reading the legacy report usage, and warning about gaps in a guess
    would train an operator to ignore the warning.
    """
    from ..insights import check_coverage, load_insights

    insight_set = load_insights(hub_root)
    confirmed = tuple(item for item in insight_set.for_product(product.name) if item.confirmed)
    return check_coverage(confirmed, logical)


def _render(
    logical: GoldProductLogicalSpec,
    physical: GoldProductPhysicalSpec,
    compile_plans: "Sequence[CompilePlan]",
    *,
    display_name: str = "",
) -> dict[str, str]:
    parity = {
        "status": "pass",
        "authority": "compile-plan",
        # One hash per participating domain, in the product's declared order: the product
        # has no provenance of its own, and collapsing several into one would invent an
        # identity no compile ever produced.
        "provenance_hash": (
            compile_plans[0].provenance_hash
            if len(compile_plans) == 1
            else {plan.resolution.ontology_name: plan.provenance_hash for plan in compile_plans}
        ),
        "models": sorted(
            {name for plan in compile_plans for name, _ in plan.silver_registry.names}
        ),
    }
    hub_root = Path(compile_plans[0].scope.hub_root)
    return render_powerbi_artifacts(
        logical,
        physical,
        silver_parity=parity,
        # Only for a product that authored one; otherwise the renderer names the Fabric
        # item after the product exactly as it always has.
        **({"display_name": display_name} if display_name else {}),
        # The compiler already resolved and hashed this hub's kairos.yaml, which is
        # where the per-environment Databricks connection is authored (issue #283),
        # and where the per-environment Direct Lake workspace/lakehouse IDs are
        # authored the same way (#619 Bugs 4/6).
        connection=load_gold_databricks_connection(hub_root),
        direct_lake_connection=load_gold_direct_lake_connection(hub_root),
    )


def _require_silver_authority(bound, contract, shaped) -> None:
    missing: list[str] = []
    if not bound.has_sources:
        missing.append("imported source vocabulary")
    if not contract.mapping_contract.tables or not contract.mapping_contract.columns:
        missing.append("validated table/column mappings")
    final_models = tuple(
        model for model in shaped.silver_models if model.kind.value in {"entity", "union"}
    )
    if not final_models:
        missing.append("bound generated Silver models")
    if missing:
        raise GoldContractError(
            "gold.silver-authority-incomplete",
            (
                "Gold consumes the actual Silver registry and cannot infer an "
                "ontology-only product. Missing: " + "; ".join(missing)
            ),
            rule_id="DD-112-silver-binding",
        )


def generate_gold_artifacts(
    classes: list[dict],
    graph: Graph,
    template_dir: Path,
    namespace: str,
    *,
    shapes_dir: Path | None = None,
    ontology_name: str = "domain",
    ontology_metadata: dict | None = None,
    sources_dir: Path | None = None,
    mappings_dir: Path | None = None,
    gold_ext_path: Path | None = None,
    silver_ext_path: Path | None = None,
    ref_model_defaults: list | None = None,
    peer_ext_paths: list | None = None,
    peer_ontology_paths: list | None = None,
    target_platform: str = FABRIC_WAREHOUSE,
    contract_registry: Mapping[str, object] | None = None,
    hub_root: Path | None = None,
) -> dict[str, str]:
    """Generate one registered Gold product from typed Silver and Gold plans.

    ``hub_root`` locates the ``kairos.yaml`` that authors the per-environment
    Databricks connection required by a ``directQuery`` product (issue #283), and the
    per-environment Direct Lake workspace/lakehouse IDs required by a Direct Lake
    product (#619 Bugs 4/6).
    """
    shaped, plan = plan_gold_projection(
        classes=classes,
        graph=graph,
        template_dir=template_dir,
        namespace=namespace,
        shapes_dir=shapes_dir,
        ontology_name=ontology_name,
        ontology_metadata=ontology_metadata,
        sources_dir=sources_dir,
        mappings_dir=mappings_dir,
        gold_ext_path=gold_ext_path,
        silver_ext_path=silver_ext_path,
        ref_model_defaults=ref_model_defaults,
        peer_ext_paths=peer_ext_paths,
        peer_ontology_paths=peer_ontology_paths,
        target_platform=target_platform,
        contract_registry=contract_registry,
    )
    gold, physical = shaped.gold_product, plan.gold
    policy = product_security_policy(hub_root, ontology_name)
    if policy is not None and gold is not None and physical is not None:
        # The legacy single-domain path: the domain is its own product.
        gold, capability_results = secure_product(
            gold, policy, shaped.policy, plan.adapter.capability_results
        )
        physical = materialize_gold_product(
            gold,
            adapter_version=plan.adapter.version,
            capability_results=capability_results,
        )
    rendered = render_project(shaped, plan)
    release_data = rendered.pop("__release_data__")
    rendered.pop("__coverage_data__", None)
    parity = release_data.get("parity_status", {})
    if parity.get("status") != "pass":
        raise GoldContractError(
            "gold.silver-parity-blocking",
            "Gold projection requires passing Silver registry/artifact parity",
            rule_id="DD-110-parity",
        )
    if gold is None or physical is None:
        raise GoldContractError(
            "gold.plan-missing",
            "registered Gold profile did not produce a typed physical plan",
            rule_id="DD-112-profile",
        )
    artifacts = render_powerbi_artifacts(
        gold,
        physical,
        silver_parity=parity,
        connection=load_gold_databricks_connection(hub_root),
        direct_lake_connection=load_gold_direct_lake_connection(hub_root),
    )
    artifacts["__release_data__"] = release_data
    return artifacts


def plan_gold_projection(
    classes: list[dict],
    graph: Graph,
    template_dir: Path,
    namespace: str,
    **kwargs,
):
    """Run the exact Gold bind-to-materialization path without rendering."""

    from .dbt import ExecutionMode

    diagnostic_mode = kwargs.pop("diagnostic_mode", ExecutionMode.FAIL_FAST)
    inputs = DbtInputs.from_call(
        classes=classes,
        graph=graph,
        template_dir=template_dir,
        namespace=namespace,
        **kwargs,
    )
    bound = bind_sources(inputs)
    contract = normalize_contract(bound, mode=diagnostic_mode)
    if contract.policy.gold.profile is None:
        raise GoldContractError(
            "gold.profile-missing",
            "Gold projection requires goldProductProfile",
            rule_id="DD-112-profile",
        )
    shaped = shape_project(contract)
    _require_silver_authority(bound, contract, shaped)
    plan = (
        collect_materialization(contract, shaped)
        if diagnostic_mode is ExecutionMode.COLLECT
        else plan_materialization(contract, shaped)
    )
    return shaped, plan


#: Gold per-domain ERD suffix and the merged output's name. Unlike the Silver suffix
#: this one is unambiguous -- no other ERD family ends in ``-gold-erd.mmd`` -- so the
#: glob needs no exclusion list beyond the master itself.
_GOLD_ERD_SUFFIX = "-gold-erd.mmd"
MASTER_GOLD_ERD_NAME = "master-gold-erd.mmd"


def _gold_erd_domain_label(path: Path) -> str:
    """Return the domain a Gold ERD belongs to.

    Was ``path.parent.name``, valid only while each domain had its own
    ``<domain>/`` folder under the Power BI publish root. The files are flat in
    ``model/contracts/diagrams`` now, so the domain comes off the file name, with the
    old nesting as a fallback for output left by an earlier build.
    """
    return path.name.removesuffix(_GOLD_ERD_SUFFIX) or path.parent.name


def generate_master_gold_erd(
    gold_diagrams_path: Path,
    hub_name: str = "master",
) -> str | None:
    """Merge deterministic per-domain Gold ERDs after successful projection.

    *gold_diagrams_path* is the flat directory holding ``<domain>-gold-erd.mmd`` --
    the hub's ``model/contracts/diagrams``, shared with the Silver and declared-contract
    diagrams.
    """
    gold_output_path = gold_diagrams_path
    if not gold_output_path.exists():
        return None
    sections: list[tuple[str, list[str]]] = []
    for path in sorted(gold_output_path.rglob("*-gold-erd.mmd")):
        if path.name == MASTER_GOLD_ERD_NAME:
            continue
        lines = [
            line
            for line in strip_mermaid_header(path.read_text(encoding="utf-8").splitlines())
            if line.strip() != "erDiagram"
        ]
        sections.append((_gold_erd_domain_label(path), lines))
    if not sections:
        return None
    result = [
        *mermaid_frontmatter(),
        "erDiagram",
        mermaid_provenance_comment(),
        f"    %% Gold data products: {hub_name}",
    ]
    for domain, lines in sections:
        result.append(f"    %% Domain: {domain}")
        result.extend(lines)
    return "\n".join(result) + "\n"
