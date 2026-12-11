# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Per-environment Databricks connection configuration for Gold semantic models.

Both semantic modes need connection details, for different reasons. A
``directQuery`` model over Databricks SQL must name a concrete server hostname and
HTTP path, and an unresolved placeholder there produces a semantic model that cannot
connect to anything (issue #283). A Direct Lake model binds through a named
expression whose OneLake URL embeds a specific workspace and lakehouse, so it needs
``gold.direct_lake_connection`` and fails closed without it -- this module said
"it needs none" until #623, which was wrong in both directions: the projector had
already required it since #619, and the emitted model could not be promoted to
another workspace because nothing rewrote those GUIDs at deploy time.

The values are authored per environment in ``kairos.yaml`` because one released
semantic model is promoted across environments:

.. code-block:: yaml

    gold:
      databricks_connection:
        default_environment: dev
        environments:
          dev:
            server_hostname: adb-1111111111111111.11.azuredatabricks.net
            http_path: /sql/1.0/warehouses/dev0000000000000
          prod:
            server_hostname: adb-2222222222222222.22.azuredatabricks.net
            http_path: /sql/1.0/warehouses/prod000000000000

The projector emits the default environment's values into the TMDL partition and a
fabric-cicd ``parameter.yml`` that rewrites them for the target environment at
deploy time (see ``gold_render._parameter_yaml``). Authoring is fail-closed: an
absent block blocks Databricks Gold projection outright, and a malformed block is
never partially applied.
"""

from __future__ import annotations

import re
import warnings
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Mapping

import yaml

from .gold_specs import GoldContractError

#: Governance rule for the Databricks semantic-model connection (DD-113).
GOLD_CONNECTION_RULE_ID = "DD-113-connection"

#: ``kairos.yaml`` keys owning the Gold semantic-model connection.
_GOLD_KEY = "gold"
_CONNECTION_KEY = "databricks_connection"
_ENVIRONMENTS_KEY = "environments"
_DEFAULT_ENVIRONMENT_KEY = "default_environment"
_ENVIRONMENT_FIELDS = ("server_hostname", "http_path")

#: Characters that would either break the TMDL string literal the value is
#: embedded in or re-introduce an unsubstituted templating placeholder.
_REJECTED_CHARACTERS = ('"', "\\", "{", "}", "\r", "\n", "\t")

_CONFIG_PATH = f"{_GOLD_KEY}.{_CONNECTION_KEY}"


def normalize_environment_key(name: str) -> str:
    """Return the one spelling of an environment key every Kairos surface uses (#1114).

    The same environment is named by a dbt target, a GitHub Environment, a fabric-cicd
    ``environment`` and a ``parameter.yml`` ``replace_value`` key. fabric-cicd matches the
    last case-sensitively and silently skips a miss, while the scaffolds wrote ``dev``,
    ``DEV`` and ``PROD`` in different files, so a hub that followed its own template could
    not deploy with the workflow's default. dbt targets are conventionally lowercase and
    GitHub matches Environment names case-insensitively, so lowercase is the spelling.
    """
    return name.strip().lower()


def _unique_environments(names: list[str], invalid) -> None:
    """Reject two keys that differ only in case: after normalisation they are one."""
    seen: dict[str, str] = {}
    for name in names:
        key = normalize_environment_key(name)
        if key in seen:
            raise invalid(
                f"environment keys {seen[key]!r} and {name!r} are the same environment "
                f"({key!r}); environment keys are case-insensitive, keep one"
            )
        seen[key] = name


@dataclass(frozen=True, slots=True)
class GoldConnectionEnvironmentSpec:
    """One environment's Databricks SQL warehouse coordinates."""

    name: str
    server_hostname: str
    http_path: str


@dataclass(frozen=True, slots=True)
class GoldDatabricksConnectionSpec:
    """Every environment a released Gold semantic model may be promoted into."""

    default_environment: str
    environments: tuple[GoldConnectionEnvironmentSpec, ...]

    @property
    def default(self) -> GoldConnectionEnvironmentSpec:
        """Return the environment whose values are emitted into the artifact."""
        return next(item for item in self.environments if item.name == self.default_environment)


def _invalid(detail: str) -> GoldContractError:
    return GoldContractError(
        "gold.databricks-connection-invalid",
        f"kairos.yaml {_CONFIG_PATH} is malformed: {detail}",
        rule_id=GOLD_CONNECTION_RULE_ID,
    )


def _value(environment: str, field: str, raw: object) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise _invalid(f"environment {environment!r} needs a non-empty string {field!r}")
    value = raw.strip()
    rejected = sorted({item for item in _REJECTED_CHARACTERS if item in value})
    if rejected:
        raise _invalid(
            f"environment {environment!r} {field!r} contains unusable character(s) "
            f"{rejected}; author the resolved value, not a template placeholder"
        )
    return value


def _environment(name: object, raw: object) -> GoldConnectionEnvironmentSpec:
    if not isinstance(name, str) or not name.strip():
        raise _invalid(f"environment key {name!r} is not a non-empty string")
    environment = normalize_environment_key(name)
    if not isinstance(raw, dict):
        raise _invalid(f"environment {environment!r} must be a mapping")
    unknown = sorted(set(map(str, raw)) - set(_ENVIRONMENT_FIELDS))
    if unknown:
        raise _invalid(f"environment {environment!r} has unknown key(s) {unknown}")
    return GoldConnectionEnvironmentSpec(
        name=environment,
        server_hostname=_value(environment, "server_hostname", raw.get("server_hostname")),
        http_path=_value(environment, "http_path", raw.get("http_path")),
    )


def _default_environment(
    raw: object,
    environments: tuple[GoldConnectionEnvironmentSpec, ...],
) -> str:
    names = [item.name for item in environments]
    if raw is None:
        if len(environments) > 1:
            raise _invalid(
                f"{_DEFAULT_ENVIRONMENT_KEY!r} is required when more than one environment "
                f"is declared (declared: {names})"
            )
        return names[0]
    if not isinstance(raw, str) or normalize_environment_key(raw) not in names:
        raise _invalid(
            f"{_DEFAULT_ENVIRONMENT_KEY!r} {raw!r} is not one of the declared environments {names}"
        )
    return normalize_environment_key(raw)


def parse_gold_databricks_connection(config: object) -> GoldDatabricksConnectionSpec | None:
    """Read the connection block out of already-loaded ``kairos.yaml`` content."""
    if not isinstance(config, dict):
        return None
    gold = config.get(_GOLD_KEY)
    if gold is None:
        return None
    if not isinstance(gold, dict):
        raise _invalid(f"{_GOLD_KEY!r} must be a mapping")
    block = gold.get(_CONNECTION_KEY)
    if block is None:
        return None
    if not isinstance(block, dict):
        raise _invalid("the connection block must be a mapping")
    unknown = sorted(set(map(str, block)) - {_ENVIRONMENTS_KEY, _DEFAULT_ENVIRONMENT_KEY})
    if unknown:
        raise _invalid(f"unknown key(s) {unknown}")
    declared = block.get(_ENVIRONMENTS_KEY)
    if not isinstance(declared, dict) or not declared:
        raise _invalid(f"{_ENVIRONMENTS_KEY!r} must be a non-empty mapping of environment keys")
    _unique_environments([str(name) for name in declared], _invalid)
    environments = tuple(
        sorted(
            (_environment(name, raw) for name, raw in declared.items()),
            key=lambda item: item.name,
        )
    )
    return GoldDatabricksConnectionSpec(
        default_environment=_default_environment(
            block.get(_DEFAULT_ENVIRONMENT_KEY),
            environments,
        ),
        environments=environments,
    )


def load_gold_databricks_connection(
    hub_root: Path | None,
) -> GoldDatabricksConnectionSpec | None:
    """Load the hub's Gold Databricks connection block, or ``None`` when unauthored."""
    if hub_root is None:
        return None
    config_path = Path(hub_root) / "kairos.yaml"
    if not config_path.is_file():
        return None
    try:
        config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise _invalid(f"{config_path} could not be read ({exc})") from exc
    return parse_gold_databricks_connection(config)


#: Governance rule for the Direct Lake OneLake connection (#619 Bugs 4/6).
GOLD_DIRECT_LAKE_RULE_ID = "DD-113-direct-lake-connection"

_DIRECT_LAKE_KEY = "direct_lake_connection"
_DIRECT_LAKE_ENVIRONMENT_FIELDS = ("workspace_id", "item_id")
#: The pre-DD-239 name for ``item_id``, still accepted. dbt's Direct Lake adapter
#: (`fabric-warehouse`) writes Gold into a Fabric *Warehouse*, so "lakehouse" sent authors
#: looking for an item that does not hold the tables.
_DIRECT_LAKE_ITEM_ALIAS = "lakehouse_id"
_DIRECT_LAKE_CONFIG_PATH = f"{_GOLD_KEY}.{_DIRECT_LAKE_KEY}"
#: A Fabric workspace/lakehouse ID is a GUID; anything else is an unresolved
#: placeholder (the exact failure mode #619 Bugs 4/6 report).
_GUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
#: The value the scaffolded ``kairos.yaml`` ships as an example. It is GUID-shaped, so
#: format validation alone cannot tell it from a real ID (issue #662).
_PLACEHOLDER_GUID = "00000000-0000-0000-0000-000000000000"


@dataclass(frozen=True, slots=True)
class GoldDirectLakeEnvironmentSpec:
    """One environment's OneLake coordinates: a workspace and the Fabric item in it.

    ``item_id`` is the item Gold lives in (DD-239). For the `fabric-warehouse` adapter --
    the only one that emits Direct Lake -- that is the Warehouse dbt writes the `gold_*`
    schemas into, whose Delta tables OneLake serves at `<item>/Tables/<schema>/<table>`.
    """

    name: str
    workspace_id: str
    item_id: str

    @property
    def lakehouse_id(self) -> str:
        """Deprecated name for ``item_id``."""
        return self.item_id


@dataclass(frozen=True, slots=True)
class GoldDirectLakeConnectionSpec:
    """Every environment a released Direct Lake semantic model may be promoted into."""

    default_environment: str
    environments: tuple[GoldDirectLakeEnvironmentSpec, ...]

    @property
    def default(self) -> GoldDirectLakeEnvironmentSpec:
        """Return the environment whose values are emitted into the artifact."""
        return next(item for item in self.environments if item.name == self.default_environment)


#: Shown with every malformed-block diagnostic. The scaffolded ``kairos.yaml`` shipped a
#: list-of-dicts example (``- name: dev``) that this parser rejects, and the symptom-only
#: message ("must be a non-empty mapping") left no way to self-correct without reading
#: this module's source (issue #663).
_DIRECT_LAKE_SHAPE_EXAMPLE = """

expected shape:

gold:
  direct_lake_connection:
    default_environment: dev
    environments:
      dev:
        workspace_id: <workspace GUID>
        item_id: <GUID of the Warehouse dbt writes Gold into>
      prod:
        workspace_id: <workspace GUID>
        item_id: <GUID of the Warehouse dbt writes Gold into>

'environments' is a mapping keyed by environment name, not a list of '- name:' entries."""


def _direct_lake_invalid(detail: str) -> GoldContractError:
    return GoldContractError(
        "gold.direct-lake-connection-invalid",
        f"kairos.yaml {_DIRECT_LAKE_CONFIG_PATH} is malformed: {detail}"
        f"{_DIRECT_LAKE_SHAPE_EXAMPLE}",
        rule_id=GOLD_DIRECT_LAKE_RULE_ID,
    )


def _direct_lake_guid(environment: str, field: str, raw: object) -> str:
    if not isinstance(raw, str) or not _GUID.match(raw.strip()):
        raise _direct_lake_invalid(
            f"environment {environment!r} needs a GUID {field!r} "
            "(author the resolved workspace/item ID, not a template placeholder)"
        )
    value = raw.strip()
    if value.lower() == _PLACEHOLDER_GUID:
        raise _direct_lake_invalid(
            f"environment {environment!r} {field!r} is the all-zero placeholder GUID. "
            "It matches the GUID format, so nothing downstream would reject it, and the "
            "emitted TMDL would carry a OneLake path that resolves to nothing -- a "
            "well-formed model that silently cannot deploy. Author the real ID, or, if "
            "this environment's infrastructure is owned downstream, declare it in the "
            "dataplatform's .github/fabric/gold-connections.yml and let the deploy "
            "workflow supply the value (see CICD.md, 'Fabric and Power BI')."
        )
    return value


def _direct_lake_environment(name: object, raw: object) -> GoldDirectLakeEnvironmentSpec:
    if not isinstance(name, str) or not name.strip():
        raise _direct_lake_invalid(f"environment key {name!r} is not a non-empty string")
    environment = normalize_environment_key(name)
    if not isinstance(raw, dict):
        raise _direct_lake_invalid(f"environment {environment!r} must be a mapping")
    accepted = {*_DIRECT_LAKE_ENVIRONMENT_FIELDS, _DIRECT_LAKE_ITEM_ALIAS}
    unknown = sorted(set(map(str, raw)) - accepted)
    if unknown:
        raise _direct_lake_invalid(f"environment {environment!r} has unknown key(s) {unknown}")
    if "item_id" in raw and _DIRECT_LAKE_ITEM_ALIAS in raw:
        raise _direct_lake_invalid(
            f"environment {environment!r} sets both 'item_id' and its deprecated alias "
            f"{_DIRECT_LAKE_ITEM_ALIAS!r}; keep 'item_id'"
        )
    field = "item_id"
    if _DIRECT_LAKE_ITEM_ALIAS in raw:
        field = _DIRECT_LAKE_ITEM_ALIAS
        warnings.warn(
            f"{_DIRECT_LAKE_ITEM_ALIAS!r} is deprecated; rename it to 'item_id' -- the Fabric "
            "item Gold lives in, which for fabric-warehouse is the Warehouse (DD-239)",
            FutureWarning,
            stacklevel=2,
        )
    return GoldDirectLakeEnvironmentSpec(
        name=environment,
        workspace_id=_direct_lake_guid(environment, "workspace_id", raw.get("workspace_id")),
        item_id=_direct_lake_guid(environment, field, raw.get(field)),
    )


def _direct_lake_default_environment(
    raw: object,
    environments: tuple[GoldDirectLakeEnvironmentSpec, ...],
) -> str:
    names = [item.name for item in environments]
    if raw is None:
        if len(environments) > 1:
            raise _direct_lake_invalid(
                f"{_DEFAULT_ENVIRONMENT_KEY!r} is required when more than one environment "
                f"is declared (declared: {names})"
            )
        return names[0]
    if not isinstance(raw, str) or normalize_environment_key(raw) not in names:
        raise _direct_lake_invalid(
            f"{_DEFAULT_ENVIRONMENT_KEY!r} {raw!r} is not one of the declared environments {names}"
        )
    return normalize_environment_key(raw)


def parse_gold_direct_lake_connection(config: object) -> GoldDirectLakeConnectionSpec | None:
    """Read the Direct Lake OneLake connection block out of already-loaded ``kairos.yaml``."""
    if not isinstance(config, dict):
        return None
    gold = config.get(_GOLD_KEY)
    if gold is None:
        return None
    if not isinstance(gold, dict):
        raise _direct_lake_invalid(f"{_GOLD_KEY!r} must be a mapping")
    block = gold.get(_DIRECT_LAKE_KEY)
    if block is None:
        return None
    if not isinstance(block, dict):
        raise _direct_lake_invalid("the direct_lake_connection block must be a mapping")
    unknown = sorted(set(map(str, block)) - {_ENVIRONMENTS_KEY, _DEFAULT_ENVIRONMENT_KEY})
    if unknown:
        raise _direct_lake_invalid(f"unknown key(s) {unknown}")
    declared = block.get(_ENVIRONMENTS_KEY)
    if not isinstance(declared, dict) or not declared:
        raise _direct_lake_invalid(
            f"{_ENVIRONMENTS_KEY!r} must be a non-empty mapping of environment keys"
        )
    _unique_environments([str(name) for name in declared], _direct_lake_invalid)
    environments = tuple(
        sorted(
            (_direct_lake_environment(name, raw) for name, raw in declared.items()),
            key=lambda item: item.name,
        )
    )
    return GoldDirectLakeConnectionSpec(
        default_environment=_direct_lake_default_environment(
            block.get(_DEFAULT_ENVIRONMENT_KEY),
            environments,
        ),
        environments=environments,
    )


def load_gold_direct_lake_connection(
    hub_root: Path | None,
) -> GoldDirectLakeConnectionSpec | None:
    """Load the hub's Gold Direct Lake connection block, or ``None`` when unauthored."""
    if hub_root is None:
        return None
    config_path = Path(hub_root) / "kairos.yaml"
    if not config_path.is_file():
        return None
    try:
        config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise _direct_lake_invalid(f"{config_path} could not be read ({exc})") from exc
    return parse_gold_direct_lake_connection(config)


# --------------------------------------------------------------------------------------
# Data product scope (issue #744)
# --------------------------------------------------------------------------------------

#: Governance rule for product scope.
GOLD_PRODUCT_RULE_ID = "DD-222-gold-product-scope"

_PRODUCTS_KEY = "products"
_SHARED_DOMAINS_KEY = "shared_domains"
_PRODUCTS_CONFIG_PATH = f"{_GOLD_KEY}.{_PRODUCTS_KEY}"
_SHARED_DOMAINS_CONFIG_PATH = f"{_GOLD_KEY}.{_SHARED_DOMAINS_KEY}"
#: Used verbatim in artifact paths and as the stem of the manifest filename, so the same
#: character class the emitter already sanitises domains to.
_PRODUCT_NAME = re.compile(r"^[a-z0-9][a-z0-9-]*$")


@dataclass(frozen=True, slots=True)
class GoldProductConfig:
    """One analytical product and the ontology domains it is built from.

    A data product follows a business process, not a modelling boundary: facts from one
    domain joined to conformed dimensions from several others. Domains stay the unit of
    ontology design and of Silver compilation; the product is the unit of *delivery*.
    """

    name: str
    domains: tuple[str, ...]
    display_name: str = ""
    #: False for a product the hub never declared -- one Gold-configured domain standing
    #: alone under its own name, which is what every hub emitted before #744.
    declared: bool = True
    #: Which of *this product's* `domains` the hub declared shared (#829). A conformed
    #: dimension is materialized once by the domain that binds it and read by every
    #: product that needs it, so these contribute tables the product does not own.
    shared_domains: tuple[str, ...] = ()
    #: DD-263: this product must declare a security policy or a reasoned waiver. True
    #: when the hub enabled the security module, or the product sets ``required: true``.
    security_required: bool = False
    #: The ``security: {required: false, reason: ...}`` reason from ``kairos.yaml``.
    security_waiver: str = ""
    #: The hub the product belongs to: its policy is read from ``model/security/`` there
    #: (DD-263). None for a product built outside a hub, which then has no policy.
    hub_root: Path | None = field(default=None, compare=False)

    def owns(self, domain: str) -> bool:
        """Whether this product's emit is where *domain*'s tables are actually built."""
        return domain not in self.shared_domains

    @property
    def model_name(self) -> str:
        """The path-safe stem for this product's emitted item folders.

        Always derived from `name`, never from `display_name`: a display name is free text
        for the Fabric workspace and may contain spaces or characters that are illegal in a
        path, a zip entry or a fabric-cicd `repository_directory`. The display name reaches
        Fabric through `.platform`, which is what names the item there.
        """
        return "".join(part.capitalize() for part in re.split(r"[-_]", self.name) if part)


def _product_invalid(detail: str) -> GoldContractError:
    return GoldContractError(
        "gold.products-invalid",
        f"{_PRODUCTS_CONFIG_PATH} is malformed: {detail}",
        rule_id=GOLD_PRODUCT_RULE_ID,
    )


def parse_gold_products(config: object) -> tuple[GoldProductConfig, ...]:
    """Parse the ``gold.products`` block, or return ``()`` when unauthored."""
    if not isinstance(config, dict):
        return ()
    gold = config.get(_GOLD_KEY)
    if not isinstance(gold, dict):
        return ()
    raw = gold.get(_PRODUCTS_KEY)
    if raw is None:
        return ()
    if not isinstance(raw, list) or not raw:
        raise _product_invalid("expected a non-empty list of products")

    shared_domains = _parse_shared_domains(gold)
    hub_security = parse_gold_security_mode(config)
    products: list[GoldProductConfig] = []
    seen_names: set[str] = set()
    domain_owner: dict[str, str] = {}
    for entry in raw:
        if not isinstance(entry, dict):
            raise _product_invalid("each product must be a mapping with 'name' and 'domains'")
        unknown = sorted(set(entry) - {"name", "domains", "display_name", "security"})
        if unknown:
            raise _product_invalid(f"unknown key(s) {unknown} on a product")
        name = entry.get("name")
        if not isinstance(name, str) or not _PRODUCT_NAME.fullmatch(name):
            raise _product_invalid(
                f"product name {name!r} must be lower-case letters, digits and hyphens "
                "(it is used verbatim in emitted artifact paths)"
            )
        if name in seen_names:
            raise _product_invalid(f"duplicate product name {name!r}")
        seen_names.add(name)
        domains = entry.get("domains")
        if (
            not isinstance(domains, list)
            or not domains
            or not all(isinstance(item, str) and item for item in domains)
        ):
            raise _product_invalid(f"product {name!r} must declare a non-empty 'domains' list")
        if len(set(domains)) != len(domains):
            raise _product_invalid(f"product {name!r} repeats a domain")
        for domain in domains:
            if domain in shared_domains:
                # A conformed dimension is materialized once by the domain that binds it
                # and read by every product that needs it, so the rule below does not
                # apply -- see `_parse_shared_domains` for why this must be declared.
                continue
            owner = domain_owner.get(domain)
            if owner is not None:
                # One Gold table belongs to one semantic model. Two products over the same
                # domain would emit its tables twice under different names, and a report
                # author would have no way to tell which copy is authoritative.
                raise _product_invalid(
                    f"domain {domain!r} is claimed by both {owner!r} and {name!r}; "
                    "a domain belongs to exactly one data product "
                    f"(declare it under {_SHARED_DOMAINS_CONFIG_PATH} if it is a "
                    "conformed dimension both products read)"
                )
            domain_owner[domain] = name
        display_name = entry.get("display_name", "")
        if not isinstance(display_name, str):
            raise _product_invalid(f"product {name!r} has a non-string 'display_name'")
        required, waiver = _parse_product_security(name, entry.get("security"))
        products.append(
            GoldProductConfig(
                name=name,
                domains=tuple(domains),
                display_name=display_name.strip(),
                shared_domains=tuple(item for item in domains if item in shared_domains),
                security_required=required if required is not None else hub_security,
                security_waiver=waiver,
            )
        )
    conflicting = sorted(shared_domains & seen_names)
    if conflicting:
        raise _shared_domains_invalid(
            f"{conflicting} name(s) a declared product; a shared domain contributes "
            "tables to products and is not one itself"
        )
    return tuple(products)


def parse_gold_security_mode(config: object) -> bool:
    """``gold.security``: ``required`` enables the security module (DD-263)."""
    gold = config.get(_GOLD_KEY) if isinstance(config, dict) else None
    if not isinstance(gold, dict) or gold.get("security") is None:
        return False
    value = gold.get("security")
    if value not in ("required", "optional"):
        raise _product_invalid(
            f"gold.security must be 'required' or 'optional', not {value!r}"
        )
    return value == "required"


def _parse_product_security(name: str, raw: object) -> tuple[bool | None, str]:
    """A product's ``security: {required: bool, reason: str}``; ``(None, "")`` if absent."""
    if raw is None:
        return None, ""
    if not isinstance(raw, dict) or set(raw) - {"required", "reason"}:
        raise _product_invalid(
            f"product {name!r}: 'security' takes only 'required' and 'reason'"
        )
    required = raw.get("required")
    if not isinstance(required, bool):
        raise _product_invalid(f"product {name!r}: security.required must be true or false")
    reason = raw.get("reason", "")
    if not isinstance(reason, str):
        raise _product_invalid(f"product {name!r}: security.reason must be text")
    if not required and not reason.strip():
        raise _product_invalid(
            f"product {name!r}: security.required false needs a 'reason' -- who decided "
            "this product's rows may be seen by every user, and why"
        )
    # Either way the product is judged: by its policy, or by the recorded waiver.
    return True, "" if required else reason.strip()


def security_module_enabled(hub_root: Path | None) -> bool:
    """The hub has a ``model/security/*.ttl`` policy or sets ``gold.security: required``."""
    if hub_root is None:
        return False
    root = Path(hub_root)
    if any((root / "model" / "security").glob("*.ttl")):
        return True
    config_path = root / "kairos.yaml"
    if not config_path.is_file():
        return False
    try:
        config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return False
    return parse_gold_security_mode(config)


def implicit_gold_product(hub_root: Path | None, domain: str) -> GoldProductConfig:
    """The product a domain no declared product claims forms on its own."""
    return GoldProductConfig(
        name=domain,
        domains=(domain,),
        declared=False,
        security_required=security_module_enabled(hub_root),
        hub_root=Path(hub_root) if hub_root is not None else None,
    )


def _parse_shared_domains(gold: dict) -> frozenset[str]:
    """Parse ``gold.shared_domains`` -- the domains several products may claim (#829).

    Declared, never inferred. Sharing could be guessed from a domain authoring only
    dimensions, but then adding the first fact to it would silently re-materialize every
    one of its tables in every consuming product -- a change in physical layout with no
    edit to say so. An explicit list makes that a decision somebody wrote down.

    A domain nothing references yet is accepted: declaring the conformed dimension before
    adding the second product is the natural authoring order, and this function raises
    rather than warns, so there is nowhere for a softer signal to go.
    """
    raw = gold.get(_SHARED_DOMAINS_KEY)
    if raw is None:
        return frozenset()
    if not isinstance(raw, list) or not all(isinstance(item, str) and item for item in raw):
        raise _shared_domains_invalid("expected a list of domain names")
    if len(set(raw)) != len(raw):
        raise _shared_domains_invalid("a domain is listed twice")
    return frozenset(raw)


def _shared_domains_invalid(detail: str) -> GoldContractError:
    return GoldContractError(
        "gold.shared-domains-invalid",
        f"{_SHARED_DOMAINS_CONFIG_PATH} is malformed: {detail}",
        rule_id=GOLD_PRODUCT_RULE_ID,
    )


def load_gold_products(hub_root: Path | None) -> tuple[GoldProductConfig, ...]:
    """Load the hub's declared data products, or ``()`` when none are declared."""
    if hub_root is None:
        return ()
    config_path = Path(hub_root) / "kairos.yaml"
    if not config_path.is_file():
        return ()
    try:
        config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise _product_invalid(f"{config_path} could not be read ({exc})") from exc
    products = tuple(replace(item, hub_root=Path(hub_root)) for item in parse_gold_products(config))
    if products and security_module_enabled(hub_root):
        products = tuple(replace(item, security_required=True) for item in products)
    return products


def all_gold_products(
    hub_root: Path | None, gold_domains: tuple[str, ...]
) -> tuple[GoldProductConfig, ...]:
    """Every data product of the hub: the declared ones, then each Gold domain no declared
    product claims, standing alone under its own name."""
    declared = load_gold_products(hub_root)
    claimed = {domain for product in declared for domain in product.domains}
    return declared + tuple(
        implicit_gold_product(hub_root, domain)
        for domain in gold_domains
        if domain not in claimed
    )


def resolve_gold_product(
    hub_root: Path | None,
    requested: str,
    *,
    hub_domains: tuple[str, ...],
) -> GoldProductConfig:
    """Resolve *requested* -- a product name or a domain name -- to one product.

    A domain that no declared product claims stays its own implicit product under its own
    name, so a hub that declares nothing keeps emitting exactly what it emitted before
    #744. Whether that domain actually authors a Gold profile is deliberately *not*
    checked here: the caller checks it per participating domain and can say so precisely,
    which is a better error than "unknown product" for a real domain that simply has no
    Gold extension yet.
    """
    products = load_gold_products(hub_root)
    for product in products:
        if product.name in hub_domains and product.name not in product.domains:
            # Product names are matched before domain names and share the output
            # directory and manifest, so a product named after an unrelated domain would
            # silently make that domain's own Gold unemittable and delete its tree on the
            # next emit. Cheap to reject, invisible to debug.
            raise GoldContractError(
                "gold.product-shadows-domain",
                (
                    f"Data product {product.name!r} is named after the hub domain "
                    f"{product.name!r}, which it does not include. Rename the product: "
                    "a product name it shares with an unrelated domain would hide that "
                    "domain's own Gold output and overwrite its emitted tree"
                ),
                rule_id=GOLD_PRODUCT_RULE_ID,
            )
        if product.name == requested:
            return product
    claiming = [product for product in products if requested in product.domains]
    if len(claiming) > 1:
        # A shared domain has no product of its own to stand in for it, and picking one of
        # several would emit a model whose name says nothing about which it is.
        raise GoldContractError(
            "gold.domain-shared-across-products",
            (
                f"domain {requested!r} is a conformed dimension shared by "
                f"{', '.join(repr(product.name) for product in claiming)}; it is "
                "materialized by `compile` and read by each of them. Emit the product "
                "that needs it: "
                + " or ".join(f"`emit-gold {product.name}`" for product in claiming)
            ),
            rule_id=GOLD_PRODUCT_RULE_ID,
        )
    if claiming:
        owner = claiming[0]
        raise GoldContractError(
            "gold.domain-belongs-to-product",
            (
                f"domain {requested!r} is part of the data product {owner.name!r}; "
                f"emit the product instead: `emit-gold {owner.name}` "
                f"(domains: {', '.join(owner.domains)})"
            ),
            rule_id=GOLD_PRODUCT_RULE_ID,
        )
    if requested in hub_domains:
        return implicit_gold_product(hub_root, requested)
    known = sorted({*(product.name for product in products), *hub_domains})
    raise GoldContractError(
        "gold.unknown-product",
        (
            f"{requested!r} is neither a declared data product nor a domain in this hub. "
            f"Known: {', '.join(known) if known else '(none)'}"
        ),
        rule_id=GOLD_PRODUCT_RULE_ID,
    )


# --------------------------------------------------------------------------------------
# Deploy-time Direct Lake overrides (issue #662)
# --------------------------------------------------------------------------------------

#: Repo-relative default location of the dataplatform's override file.
GOLD_CONNECTION_OVERRIDE_PATH = ".github/fabric/gold-connections.yml"


class GoldConnectionOverrideError(Exception):
    """The dataplatform's deploy-time override file is unusable."""


def _resolve_env_refs(value: str, environ: Mapping[str, str]) -> str:
    """Expand a whole-value ``${VAR}`` reference against *environ*.

    Only a complete ``${VAR}`` is expanded, never a substring: these values are GUIDs
    that get concatenated into a URL, and a partially-substituted GUID would produce a
    well-formed URL pointing somewhere nobody intended.
    """
    match = re.fullmatch(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", value.strip())
    if match is None:
        return value.strip()
    name = match.group(1)
    resolved = environ.get(name)
    if not resolved:
        raise GoldConnectionOverrideError(
            f"{GOLD_CONNECTION_OVERRIDE_PATH} references ${{{name}}}, which is unset or "
            "empty in the deploy environment"
        )
    return resolved.strip()


#: The OneLake URL prefix every Direct Lake ``find_value`` carries (``gold_render._onelake_url``).
_ONELAKE_URL_PREFIX = "https://onelake.dfs.fabric.microsoft.com/"

#: What the TMDL carries when the hub declares no connection (DD-255): the dataplatform
#: supplies every environment from its dbt target. Each is deliberately unresolvable --
#: a model deployed without the rewrite cannot frame, and the DD-239 refresh gate fails
#: the deploy -- and recognisable, so `apply-gold-connection` can say what is missing.
UNRESOLVED_WORKSPACE_ID = "kairos-unresolved-workspace"
UNRESOLVED_ITEM_ID = "kairos-unresolved-item"
UNRESOLVED_ONELAKE_URL = f"{_ONELAKE_URL_PREFIX}{UNRESOLVED_WORKSPACE_ID}/{UNRESOLVED_ITEM_ID}"
UNRESOLVED_DATABRICKS_HOSTNAME = "kairos-unresolved.invalid"
UNRESOLVED_DATABRICKS_HTTP_PATH = "/sql/1.0/warehouses/kairos-unresolved"
_UNRESOLVED_VALUES = frozenset(
    {UNRESOLVED_ONELAKE_URL, UNRESOLVED_DATABRICKS_HOSTNAME, UNRESOLVED_DATABRICKS_HTTP_PATH}
)


def hub_declares_no_environments(parameter_yaml: str) -> bool:
    """True when *parameter_yaml* finds only the unresolved placeholders (DD-255)."""
    document = yaml.safe_load(parameter_yaml)
    entries = document.get("find_replace") if isinstance(document, dict) else None
    if not isinstance(entries, list) or not entries:
        return False
    return all(
        isinstance(entry, dict) and entry.get("find_value") in _UNRESOLVED_VALUES
        for entry in entries
    )

#: One environment of ``gold-connections.yml``: Direct Lake coordinates, or (#1114) the
#: Databricks SQL warehouse endpoint a directQuery model connects to.
GoldConnectionOverride = GoldDirectLakeEnvironmentSpec | GoldConnectionEnvironmentSpec


def _override_environment(name: str, expanded: dict[str, str]) -> GoldConnectionOverride:
    direct_lake = {*_DIRECT_LAKE_ENVIRONMENT_FIELDS, _DIRECT_LAKE_ITEM_ALIAS} & set(expanded)
    databricks = set(_ENVIRONMENT_FIELDS) & set(expanded)
    if direct_lake and databricks:
        raise GoldConnectionOverrideError(
            f"{GOLD_CONNECTION_OVERRIDE_PATH}: environment {name!r} mixes Direct Lake keys "
            f"{sorted(direct_lake)} with Databricks keys {sorted(databricks)}; a semantic "
            "model connects one way, so declare one set"
        )
    try:
        if databricks:
            return _environment(name, expanded)
        return _direct_lake_environment(name, expanded)
    except GoldContractError as exc:
        raise GoldConnectionOverrideError(f"{GOLD_CONNECTION_OVERRIDE_PATH}: {exc}") from exc


def parse_gold_connection_overrides(
    document: object,
    environ: Mapping[str, str],
    *,
    only: str | None = None,
) -> dict[str, GoldConnectionOverride]:
    """Read the dataplatform-owned ``gold-connections.yml`` into typed environments.

    *only* resolves and validates just that environment (#993). A deploy runs against one
    target and is given only that target's variables, so resolving every environment made
    a DEV deploy fail on PROD's unset ``${VAR}``. The others are still shape-checked.

    Keys are normalised with :func:`normalize_environment_key` (#1114), and so is *only*.

    An environment carries either Direct Lake ``workspace_id``/``item_id`` or (#1114) the
    Databricks ``server_hostname``/``http_path``. Both are validated with the same rules
    the hub applies to its own ``kairos.yaml``, including the all-zero placeholder
    rejection: an override that ships a placeholder would repoint a deployment at a
    OneLake path resolving to nothing, which is the exact failure the hub-side check
    exists to prevent.
    """
    if document is None:
        return {}
    if not isinstance(document, dict):
        raise GoldConnectionOverrideError(
            f"{GOLD_CONNECTION_OVERRIDE_PATH} must be a mapping with an 'environments' key"
        )
    declared = document.get(_ENVIRONMENTS_KEY)
    if declared is None:
        return {}
    if not isinstance(declared, dict):
        raise GoldConnectionOverrideError(
            f"{GOLD_CONNECTION_OVERRIDE_PATH}: {_ENVIRONMENTS_KEY!r} must be a mapping "
            "keyed by environment name, not a list"
        )

    def _invalid_override(detail: str) -> GoldConnectionOverrideError:
        return GoldConnectionOverrideError(f"{GOLD_CONNECTION_OVERRIDE_PATH}: {detail}")

    _unique_environments([str(name) for name in declared], _invalid_override)
    target = normalize_environment_key(only) if only is not None else None
    fields = (*_DIRECT_LAKE_ENVIRONMENT_FIELDS, _DIRECT_LAKE_ITEM_ALIAS, *_ENVIRONMENT_FIELDS)
    resolved: dict[str, GoldConnectionOverride] = {}
    for name, raw in declared.items():
        if not isinstance(raw, dict):
            raise GoldConnectionOverrideError(
                f"{GOLD_CONNECTION_OVERRIDE_PATH}: environment {name!r} must be a mapping"
            )
        key = normalize_environment_key(str(name))
        if target is not None and key != target:
            continue
        unknown = sorted(set(map(str, raw)) - set(fields))
        if unknown:
            raise GoldConnectionOverrideError(
                f"{GOLD_CONNECTION_OVERRIDE_PATH}: environment {name!r} has unknown key(s) "
                f"{unknown}"
            )
        expanded = {
            field: _resolve_env_refs(str(raw[field]), environ) for field in fields if field in raw
        }
        resolved[key] = _override_environment(key, expanded)
    return resolved


def _parameter_entries(document: object) -> list:
    entries = document.get("find_replace") if isinstance(document, dict) else None
    if not isinstance(entries, list) or not entries:
        raise GoldConnectionOverrideError("parameter.yml has no 'find_replace' entries")
    return entries


def declared_parameter_environments(parameter_yaml: str) -> frozenset[str]:
    """Return the environments every ``find_replace`` entry of *parameter_yaml* declares.

    fabric-cicd applies one ``replace_value[environment]`` per entry and silently skips an
    entry that does not declare the environment, so an environment is only fully
    parameterised when *every* entry names it -- hence the intersection (#993).
    """
    declared: frozenset[str] | None = None
    for entry in _parameter_entries(yaml.safe_load(parameter_yaml)):
        replace_value = entry.get("replace_value") if isinstance(entry, dict) else None
        keys = frozenset(str(key) for key in replace_value) if isinstance(
            replace_value, dict
        ) else frozenset()
        declared = keys if declared is None else declared & keys
    return declared or frozenset()


def normalize_parameter_environments(parameter_yaml: str) -> tuple[str, tuple[str, ...]]:
    """Lowercase every ``replace_value`` key of a shipped ``parameter.yml`` (#1114).

    A hub released before keys were normalised may ship ``DEV``/``PROD``; the deploy now
    passes the normalised key to fabric-cicd, which matches case-sensitively. Returns the
    rewritten YAML (the input unchanged when nothing needed renaming) and the original
    spellings that were renamed, so the caller can log them. Two keys that differ only in
    case are ambiguous and fail closed.

    Every fabric-cicd section is covered (``find_replace``, ``key_value_replace``, ...),
    because a dataplatform's hand-authored reports ``parameter.yml`` may use any of them.
    """
    document = yaml.safe_load(parameter_yaml)
    sections = document.values() if isinstance(document, dict) else ()
    entries = [
        entry for section in sections if isinstance(section, list) for entry in section
    ]
    renamed: set[str] = set()
    for entry in entries:
        replace_value = entry.get("replace_value") if isinstance(entry, dict) else None
        if not isinstance(replace_value, dict):
            continue
        normalised: dict[str, object] = {}
        for key, value in replace_value.items():
            target = normalize_environment_key(str(key))
            if target in normalised:
                raise GoldConnectionOverrideError(
                    f"parameter.yml declares {target!r} twice under different casing; "
                    "re-release the hub with one spelling"
                )
            if target != key:
                renamed.add(str(key))
            normalised[target] = value
        entry["replace_value"] = normalised
    if not renamed:
        return parameter_yaml, ()
    return (
        yaml.safe_dump(document, sort_keys=False, default_flow_style=False, allow_unicode=True),
        tuple(sorted(renamed)),
    )


def _parameter_field(find_value: object) -> str:
    """Name what a ``find_replace`` entry parameterises, from the value it finds.

    The hub emits one entry per connection field (``gold_render._direct_lake_parameter_yaml``
    and ``_parameter_yaml``) and fabric-cicd allows no extra keys to label them, so the
    value tells: a OneLake URL, a Databricks HTTP path (always a path), or a hostname
    (which never contains ``/``).
    """
    value = str(find_value or "")
    if value.startswith(_ONELAKE_URL_PREFIX):
        return "onelake_url"
    if "/" in value:
        return "http_path"
    return "server_hostname"


def apply_gold_connection_override(
    parameter_yaml: str,
    environment: str,
    override: GoldConnectionOverride,
) -> tuple[str, str, str]:
    """Repoint one environment of a shipped ``parameter.yml`` at *override*.

    Returns ``(rewritten_yaml, previous, new)``: the previous and new values for the
    log, one per rewritten entry, joined with ``, ``.

    Only the entries of *override*'s kind are rewritten (#1114). A Direct Lake override
    rewrites the OneLake URL entry; a Databricks override rewrites ``server_hostname`` and
    ``http_path`` each with its own value. The previous implementation wrote a OneLake
    URL into every entry, so a Databricks model got a URL as its hostname and HTTP path.

    ``find_value`` is never touched. It is the value the hub baked verbatim into the
    TMDL, and fabric-cicd matches it by literal substring -- only the hub knows it byte
    for byte, so letting the dataplatform supply it would make the rewrite silently miss
    and leave the model pointed at the hub's default workspace.
    """
    environment = normalize_environment_key(environment)
    document = yaml.safe_load(parameter_yaml)
    if not isinstance(document, dict):
        raise GoldConnectionOverrideError("parameter.yml is not a mapping")
    entries = _parameter_entries(document)

    if isinstance(override, GoldDirectLakeEnvironmentSpec):
        values = {
            "onelake_url": (
                f"{_ONELAKE_URL_PREFIX}{override.workspace_id}/{override.item_id}"
            )
        }
        kind = "a Direct Lake (workspace_id/item_id)"
    else:
        values = {
            "server_hostname": override.server_hostname,
            "http_path": override.http_path,
        }
        kind = "a Databricks (server_hostname/http_path)"

    previous: list[str] = []
    new: list[str] = []
    rewritten: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        replace_value = entry.get("replace_value")
        if not isinstance(replace_value, dict):
            continue
        field = _parameter_field(entry.get("find_value"))
        if field not in values:
            continue
        previous.append(str(replace_value.get(environment, "")))
        replace_value[environment] = values[field]
        new.append(values[field])
        rewritten.add(field)
    missing = sorted(set(values) - rewritten)
    if missing:
        raise GoldConnectionOverrideError(
            f"{GOLD_CONNECTION_OVERRIDE_PATH} gives {environment!r} {kind} connection, but "
            f"parameter.yml has no entry for {missing}: the hub emitted the other kind of "
            "semantic model. Declare the keys that match the hub's Gold adapter."
        )
    return (
        yaml.safe_dump(document, sort_keys=False, default_flow_style=False, allow_unicode=True),
        ", ".join(item for item in previous if item),
        ", ".join(new),
    )
