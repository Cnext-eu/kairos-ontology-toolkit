# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""``migrate-product-files``: move semantic-model terms into product files (DD-266)."""

from __future__ import annotations

from pathlib import Path

import click

from ..core.hub_utils import find_hub_root
from ..core.projections.dbt.product_migration import (
    ProductMigrationError,
    plan_product_migration,
    write_product_migration,
)


def _relative(path: Path, hub: Path) -> str:
    try:
        return path.relative_to(hub).as_posix()
    except ValueError:
        return path.as_posix()


@click.command(name="migrate-product-files")
@click.option(
    "--write",
    "write",
    is_flag=True,
    default=False,
    help="Write the product files and rewrite the domain extensions. Without it, only "
    "report what would move.",
)
def migrate_product_files_cmd(write: bool) -> None:
    """Move semantic-model terms from domain Gold extensions into product files (DD-266).

    Run it once, with the toolkit you upgrade to, on a hub whose domain extensions still
    author measures, date roles, perspectives, relationship terms or other model terms
    (the compiler refuses them with ``gold.model-asset-in-domain-extension``).

    Each domain's terms are copied into ``model/products/<product>.ttl`` of every product
    that reads it. A value a product never applied is left out of that product's file. That
    list comes from the product report the previous toolkit emitted
    (``<product>-gold-product.json`` in the publish root), so run it before you emit with
    the new toolkit. A product without that report gets every value, and is named in the
    output: run ``compile --all --check`` and remove what it reports.

    Comments move with what they are written above: a value leaves its domain extension
    with its comments and lands with them in every product file that gets it, and the rest
    of the extension keeps its text. A file that cannot be written that way (a blank-node
    subject, ``@base``) is written by rdflib, without comments, and named in the output, as
    is every comment no written file keeps. Review ``git diff`` before you commit. An
    existing product file is never overwritten.
    """
    hub = find_hub_root(require_model=True)
    if hub is None:
        raise click.ClickException("no ontology hub found (run it inside a hub)")
    try:
        plan = plan_product_migration(hub)
    except ProductMigrationError as exc:
        raise click.ClickException(str(exc)) from exc
    if not plan.domains:
        click.echo("Nothing to migrate: no domain Gold extension authors semantic-model terms.")
        return

    click.echo("Domain extensions:")
    for move in plan.domains.values():
        click.echo(
            f"  {_relative(move.path, hub)}: {len(move.moved)} triples leave "
            f"({len(move.resources)} in model resources, {len(move.product_level)} "
            f"product-level, {len(move.keep_subject)} on classes and calendars)"
        )
    click.echo("Product files:")
    for product in plan.products:
        state = " (EXISTS, not overwritten)" if product.exists else ""
        click.echo(
            f"  {_relative(product.path, hub)}{state}: {len(product.graph)} triples "
            f"from {', '.join(product.domains)}"
        )
        if not product.report_found:
            click.echo(
                f"    no product report at {_relative(product.report, hub)}: every value is "
                "copied; compile --all --check names any that do not apply"
            )
        for skipped in product.skipped:
            click.echo(f"    left out {skipped.term} {skipped.value!r}: {skipped.reason}")

    if plan.layout_lost:
        click.echo("Written by rdflib, without comments:")
        for path, reason in plan.layout_lost:
            click.echo(f"  {_relative(path, hub)}: {reason}")
    else:
        click.echo("Comments: kept; every file is written from its authored text.")
    if plan.dropped_comments:
        click.echo(f"Comments no written file keeps ({len(plan.dropped_comments)}):")
        for path, line in plan.dropped_comments[:20]:
            click.echo(f"  {_relative(path, hub)}: {line[:100]}")
        if len(plan.dropped_comments) > 20:
            click.echo(f"  ... and {len(plan.dropped_comments) - 20} more")

    if plan.conflicts:
        raise click.ClickException(
            "product files already exist: "
            + ", ".join(_relative(path, hub) for path in plan.conflicts)
            + ". Move their terms by hand, or remove the files and run again."
        )
    if not write:
        click.echo("Dry run: nothing written. Run again with --write.")
        return
    try:
        written = write_product_migration(plan)
    except ProductMigrationError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Wrote {len(written)} files. Next:")
    click.echo("  kairos-ontology compile --all --check")
    click.echo("  git diff")
