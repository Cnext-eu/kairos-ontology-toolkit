# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""``migrate-product-files`` moves semantic-model terms into product files (DD-266, #1230).

The pre-migration fixture is ``tests/scenarios/semantic-model-hub`` as it was before DD-266,
with the product reports toolkit 5.37.1 emitted for it. Migrating it must give the product
files the hub was migrated to by hand, triple for triple.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner
from rdflib import Graph, URIRef
from rdflib.compare import isomorphic, to_isomorphic
from rdflib.namespace import OWL, RDF

from kairos_ontology.cli.main import cli
from kairos_ontology.core.hub_utils import publish_root
from kairos_ontology.core.projections.dbt.product_migration import (
    ProductMigrationError,
    plan_product_migration,
    write_product_migration,
)
from tests import semantic_baseline as baseline

FIXTURE = Path(__file__).parent / "fixtures" / "dd266_premigration"
PRODUCTS = ("invoicing", "customers")
SHIP_TO = "fact_invoice.ship_to_customer_sk -> dim_customer.customer_sk"
HEAD_OFFICE = "dim_customer.head_office_country_country_sk -> dim_country.country_sk"


@pytest.fixture
def hub(tmp_path: Path) -> Path:
    """The scenario hub before DD-266, with its 5.37.1 product reports in place."""
    copy = tmp_path / "hub"
    shutil.copytree(baseline.HUB, copy, ignore=shutil.ignore_patterns("expected", ".kairos"))
    shutil.rmtree(copy / "model" / "products")
    for name in ("billing", "party"):
        shutil.copyfile(
            FIXTURE / f"{name}-gold-ext.ttl", copy / "model" / "extensions" / f"{name}-gold-ext.ttl"
        )
    # The product the hub gained after its migration (a selection) did not exist before it.
    config = yaml.safe_load((copy / "kairos.yaml").read_text(encoding="utf-8"))
    config["gold"]["products"] = [
        product for product in config["gold"]["products"] if product["name"] in PRODUCTS
    ]
    (copy / "kairos.yaml").write_text(yaml.safe_dump(config), encoding="utf-8", newline="\n")
    for product in PRODUCTS:
        target = publish_root(copy) / "powerbi" / product / f"{product}-gold-product.json"
        target.parent.mkdir(parents=True)
        shutil.copyfile(FIXTURE / f"{product}-gold-product.json", target)
    return copy


def _run(hub: Path, *command: str):
    previous = Path.cwd()
    saved = os.environ.get("KAIROS_SKILL_CONTEXT")
    os.environ["KAIROS_SKILL_CONTEXT"] = "1"
    try:
        os.chdir(hub)
        return CliRunner().invoke(cli, list(command))
    finally:
        os.chdir(previous)
        if saved is None:
            os.environ.pop("KAIROS_SKILL_CONTEXT", None)
        else:
            os.environ["KAIROS_SKILL_CONTEXT"] = saved


def _graph(path: Path) -> Graph:
    """*path*'s triples, with a product file's own ontology IRI made neutral."""
    parsed = Graph().parse(path, format="turtle")
    ontologies = set(parsed.subjects(RDF.type, OWL.Ontology)) if "products" in path.parts else set()
    graph = Graph()
    for subject, predicate, value in parsed:
        graph.add((URIRef("urn:product") if subject in ontologies else subject, predicate, value))
    return graph


def _same(left: Path, right: Path) -> bool:
    return isomorphic(to_isomorphic(_graph(left)), to_isomorphic(_graph(right)))


def _values(path: Path, term: str) -> set[str]:
    graph = Graph().parse(path, format="turtle")
    predicate = URIRef(f"https://kairos.cnext.eu/ext#{term}")
    return {str(value) for value in graph.objects(None, predicate)}


def test_the_migration_gives_the_hand_migrated_files(hub: Path):
    result = _run(hub, "migrate-product-files", "--write")
    assert result.exit_code == 0, result.output
    for relative in (
        "model/products/invoicing.ttl",
        "model/products/customers.ttl",
        "model/extensions/billing-gold-ext.ttl",
        "model/extensions/party-gold-ext.ttl",
    ):
        assert _same(hub / relative, baseline.HUB / relative), relative


def test_the_migrated_hub_compiles(hub: Path):
    assert _run(hub, "migrate-product-files", "--write").exit_code == 0
    result = _run(hub, "compile", "--all", "--check")
    assert result.exit_code == 0, result.output
    assert "model-asset-in-domain-extension" not in result.output


def test_a_value_the_product_skipped_is_left_out_and_named(hub: Path):
    result = _run(hub, "migrate-product-files")
    assert result.exit_code == 0, result.output
    assert "left out kairos-ext:practiceException" in result.output
    assert "references_outside_product" in result.output
    assert "Dry run: nothing written" in result.output
    assert not (hub / "model" / "products").exists()


def test_an_exclusion_the_product_did_not_apply_is_left_out(hub: Path):
    """5.37.1 skipped such a value without listing it under references_outside_product."""
    report = publish_root(hub) / "powerbi" / "customers" / "customers-gold-product.json"
    content = json.loads(report.read_text(encoding="utf-8"))
    content["excluded_relationships"] = []
    report.write_text(json.dumps(content), encoding="utf-8")

    plan = plan_product_migration(hub)
    customers = next(product for product in plan.products if product.name == "customers")
    invoicing = next(product for product in plan.products if product.name == "invoicing")
    assert [item.value for item in customers.skipped if "Exclude" in item.term] == [HEAD_OFFICE]
    assert not [item for item in invoicing.skipped if "Exclude" in item.term]
    write_product_migration(plan)
    assert HEAD_OFFICE not in _values(
        hub / "model/products/customers.ttl", "goldExcludeRelationship"
    )
    assert HEAD_OFFICE in _values(hub / "model/products/invoicing.ttl", "goldExcludeRelationship")


def test_a_product_without_a_report_gets_every_value(hub: Path):
    shutil.rmtree(publish_root(hub) / "powerbi" / "customers")
    result = _run(hub, "migrate-product-files", "--write")
    assert result.exit_code == 0, result.output
    assert "no product report at" in result.output
    exceptions = _values(hub / "model/products/customers.ttl", "practiceException")
    assert any(SHIP_TO in value for value in exceptions)


def test_an_existing_product_file_is_never_overwritten(hub: Path):
    existing = hub / "model" / "products" / "customers.ttl"
    existing.parent.mkdir()
    existing.write_text("# authored\n", encoding="utf-8")
    before = (hub / "model/extensions/party-gold-ext.ttl").read_bytes()

    result = _run(hub, "migrate-product-files", "--write")
    assert result.exit_code != 0
    assert "already exist" in result.output
    assert existing.read_text(encoding="utf-8") == "# authored\n"
    assert not (hub / "model/products/invoicing.ttl").exists()
    assert (hub / "model/extensions/party-gold-ext.ttl").read_bytes() == before
    with pytest.raises(ProductMigrationError):
        write_product_migration(plan_product_migration(hub))


def test_a_migrated_hub_has_nothing_to_move(hub: Path):
    assert _run(hub, "migrate-product-files", "--write").exit_code == 0
    result = _run(hub, "migrate-product-files")
    assert result.exit_code == 0, result.output
    assert "Nothing to migrate" in result.output


def test_files_are_written_with_lf(hub: Path):
    assert _run(hub, "migrate-product-files", "--write").exit_code == 0
    for path in [*(hub / "model/products").glob("*.ttl"), *(hub / "model/extensions").glob("*")]:
        assert b"\r\n" not in path.read_bytes(), path.name
