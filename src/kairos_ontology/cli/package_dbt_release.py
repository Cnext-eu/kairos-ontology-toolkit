# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Click surface for ``kairos-ontology package-dbt-release`` (DD-270).

The hub release workflow ships ``dbt-artifacts.zip``: the tracked dbt package exactly as it
was reviewed and merged, plus one generated member per emitted domain, the provenance
sidecar ``metadata/<domain>.provenance.json`` (DD-218).

The sidecar is written here and not by ``compile --emit`` because it records the digest of
every authored input in the domain's import closure. In the tracked tree that made two
pull requests conflict on its roll-up hash whenever their inputs shared a closure, even
when the generated models did not overlap. In the release archive it has no concurrent
writers, and that is where a consumer asks which inputs produced a package.
"""

from __future__ import annotations

from pathlib import Path

import click

from ..core.compiler import build_compile_plan
from ..core.hub_utils import find_hub_root, publish_root


@click.command(name="package-dbt-release")
@click.option(
    "--output",
    "output",
    type=click.Path(path_type=Path),
    default=Path("dbt-artifacts.zip"),
    show_default=True,
    help="Where to write the archive. A '<output>.sha256' sidecar is written beside it.",
)
@click.option(
    "--confirm-emit",
    "confirm_emit",
    is_flag=True,
    default=False,
    help="Required to actually write the archive. Without it, this compiles and "
    "reports what would be packaged without touching disk.",
)
def package_dbt_release_cmd(output: Path, confirm_emit: bool) -> None:
    """Package the emitted dbt project and its provenance into one release archive.

    Zips ontology-hub-publish/medallion/dbt as it is on disk and adds
    metadata/<domain>.provenance.json for every domain with emitted output: toolkit
    version, adapter, the compile provenance hash and a sha256 for every authored input.
    The emitted files are never regenerated here; run `compile --all --emit` for that.

    The archive is deterministic: the same hub commit and toolkit version always give
    the same bytes.

    A hub with no emitted dbt project produces no archive: this command reports that and
    exits successfully.

    \b
    Examples:
      kairos-ontology package-dbt-release
      kairos-ontology package-dbt-release --confirm-emit
      kairos-ontology package-dbt-release --confirm-emit --output dist/dbt-artifacts.zip
    """
    from ..core.compiler.provenance import provenance_artifact
    from ..core.release_archive import deterministic_zip, tree_members, write_members_archive
    from .compile import _DBT_EMIT_SUBPATH, _domain_manifest_name, _hub_domains

    hub_root = find_hub_root(Path.cwd(), require_model=True)
    if hub_root is None:
        raise click.ClickException(
            "Cannot locate a hub (model/ + integration/) from the current directory."
        )
    tree = publish_root(hub_root) / _DBT_EMIT_SUBPATH
    members: dict[str, str | bytes] = {}
    if tree.is_dir():
        try:
            members.update(tree_members(tree))
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc
    if not members:
        click.echo(f"No emitted dbt project at {tree}; nothing to package.")
        return

    # A sidecar an older emit left in the tree describes the inputs of that emit, not of
    # this commit, so none is packaged as found: each is generated below or dropped.
    for path in [item for item in members if _is_silver_sidecar(item)]:
        del members[path]

    # A sidecar describes emitted output, so only a domain whose manifest is in the tree
    # gets one. A domain that is bound but was never emitted has nothing to describe.
    domains = [
        domain for domain in _hub_domains(hub_root) if _domain_manifest_name(domain) in members
    ]
    for domain in domains:
        plan = build_compile_plan(hub_root, domain)
        if plan.blocked:
            for diagnostic in plan.diagnostics.ordered:
                click.echo(diagnostic.render(), err=True)
            raise click.ClickException(
                f"{domain}: compile plan is blocked, so the emitted output cannot be tied "
                "to the authored inputs; see diagnostics above"
            )
        path, content = provenance_artifact(plan.scope)
        members[path] = content

    verb = "Packaged" if confirm_emit else "Would package"
    click.echo(
        f"✅ {verb} {len(members)} file(s), with provenance for {len(domains)} domain(s), "
        f"into {output}"
    )
    if not confirm_emit:
        import hashlib

        click.echo(f"   sha256: {hashlib.sha256(deterministic_zip(members)).hexdigest()}")
        click.echo("   (dry run -- pass --confirm-emit to write the archive)")
        return
    digest = write_members_archive(members, output)
    click.echo(f"   sha256: {digest}")
    click.echo(f"   → {output}")
    click.echo(f"   → {output.with_name(f'{output.name}.sha256')}")


def _is_silver_sidecar(path: str) -> bool:
    """Whether *path* is where an emit before DD-270 wrote a domain's Silver sidecar."""
    parent, _, name = path.rpartition("/")
    return parent == "metadata" and name.endswith(".provenance.json")
