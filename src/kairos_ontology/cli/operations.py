# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Focused operations CLI commands."""

import os
import re
import sys
import json
import click

from .gates import escape_option
import hashlib
import shutil
import subprocess

import yaml
import importlib.metadata
from dataclasses import replace
from pathlib import Path


from .. import __version__ as _toolkit_version

# Importing the design-time MDM package registers the additive ``mdm-profile``
# projection target with the core projector (registry pattern, MDM-DD-002).
# The CLI is the layer that legitimately depends on both core and mdm.
from .. import mdm as _mdm  # noqa: F401  (import for side-effect: target registration)
from ..core.adapters import DBT_ADAPTER_PACKAGES

from .workflow_refresh import _PLACEHOLDER, _SHELL_ESCAPED
from .workflow_refresh import classify as classify_workflow
from .workflow_refresh import render as render_workflow
from .shared import (
    DECLARED_WORKFLOWS_KEY,
    _DependencyFilesSnapshot,
    _KNOWN_CLAUDE_SETTINGS_GENERATIONS,
    _superseded_workflow_templates,
    _workflow_sources,
    _MANAGED_MARKER_RE,
    _MANAGED_REGION_FILES,
    _MANAGED_SKILLS_TREE,
    _RETIRED_MANAGED_SCAFFOLD_FILES,
    _RETIRED_SCAFFOLD_DIRECTORIES,
    _SCAFFOLD_DIR,
    _ToolkitTestRefState,
    _add_toolkit_test_ref_state,
    _copy_managed,
    declared_customized_workflows,
    _dependency_files_transaction,
    _get_managed_version,
    _get_region_version,
    _has_kairos_channel,
    _lock_and_sync_dependency,
    _managed_dataplatform_map,
    _managed_region_update,
    _managed_files_transaction,
    _managed_scaffold_map,
    _managed_skill_assets,
    _parse_hub_package_pin,
    _read_hub_channel,
    _read_pinned_toolkit_version,
    _read_toolkit_test_ref_state,
    _refresh_with_installed_toolkit,
    _remove_toolkit_test_ref_state,
    _resolve_channel,
    _fetch_hub_release_archive_sha256,
    _resolve_hub_ref_sha,
    _resolve_refmodels_tag,
    _resolve_toolkit_ref_sha,
    _restore_dependency_files,
    _resync_restored_dependency,
    _rewrite_hub_package_pin,
    _rewrite_toolkit_dependency_source,
    _refmodels_whl_url,
    _report_claude_memory_without_agents_import,
    _single_toolkit_dependency_source,
    _snapshot_dependency_files,
    mcp_opted_in,
    registers_kairos_server,
    registration_is_untouched,
    refuse_when_venv_is_held,
    report_failed_deferred_install,
    _stamp_managed,
    _tag_to_version,
    _toolkit_git_sha_source,
    _whl_url,
)


def _lf_normalized_bytes(path: Path) -> bytes:
    """Return *path*'s bytes with CRLF/CR collapsed to LF.

    Managed-file identity is content, not line ending. Git for Windows checks out CRLF by
    default, so hashing raw bytes makes the same committed file hash differently per platform
    (issue #684). Mirrors the normalization the retired-managed-file loop already applies.
    """
    return path.read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def _deny_rule_diff(
    local_path: Path, shipped_path: Path
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return ``(removed, added)`` ``permissions.deny`` rules going local -> shipped.

    Reported so a settings.json replacement is never silent about which rules it changes
    (issue #684): a hub whose file matched a superseded generation saw only "semantic-access
    boundary broadened" while twelve ``Read`` denies were being removed. Returns empty tuples
    if either file is unreadable or not shaped as expected -- this is reporting, never a gate.
    """

    def _deny(path: Path) -> set[str]:
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return set()
        rules = (
            document.get("permissions", {}).get("deny", []) if isinstance(document, dict) else []
        )
        return {rule for rule in rules if isinstance(rule, str)}

    local, shipped = _deny(local_path), _deny(shipped_path)
    return tuple(sorted(local - shipped)), tuple(sorted(shipped - local))


def _print_deny_rule_diff(removed: tuple[str, ...], added: tuple[str, ...]) -> None:
    """Print which ``permissions.deny`` rules a settings.json refresh changes.

    A replacement that silently drops deny rules reads as data loss even when it is the
    intended fix being delivered (issue #684). Naming the rules lets the reader see at a
    glance whether the change is the one they expect.
    """
    for rule in removed:
        print(f"     - {rule}")
    for rule in added:
        print(f"     + {rule}")


#: Git-hygiene files the scaffold ships but `update` must never overwrite. A hub
#: legitimately extends both (#699), so they are additive-only: created when absent,
#: and otherwise *reported* against the template rather than merged or replaced.
_GIT_HYGIENE_FILES: tuple[tuple[str, str], ...] = (
    (".gitignore", "gitignore.template"),
    (".gitattributes", "gitattributes.template"),
)


def _git_hygiene_gaps(repo_root: Path) -> list[tuple[str, list[str]]]:
    """Return ``[(path, template rules the local file lacks)]``.

    Neither file is in ``_managed_scaffold_map()``, and deliberately so: they carry no
    managed marker and a hub is expected to add its own rules, so the usual
    replace-on-version-bump handling would discard local edits.

    The cost of leaving them out entirely was silence. A hub scaffolded before a rule
    existed never received it while ``update --check`` reported "All managed files are up
    to date" -- one real hub sat 36 lines against the template's 52, missing both the
    ``ontology-hub-publish/**`` allowlist and the ``**/.import/*`` block whose stated
    purpose is keeping PII-adjacent client evidence out of Git, with 3617 files tracked
    under ``.import/`` as a result. A rule that exists to keep client data out of a
    repository cannot apply only to hubs created after it shipped.
    """
    gaps: list[tuple[str, list[str]]] = []
    for rel_path, template_name in _GIT_HYGIENE_FILES:
        template = _SCAFFOLD_DIR / template_name
        local = repo_root / rel_path
        if not template.is_file() or not local.is_file():
            continue
        present = {
            line.strip()
            for line in local.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        }
        missing = [
            line.strip()
            for line in template.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#") and line.strip() not in present
        ]
        if missing:
            gaps.append((rel_path, missing))
    return gaps


def _create_missing_git_hygiene(repo_root: Path) -> list[str]:
    """Write any Git-hygiene file the repo does not have yet. Never overwrites."""
    created: list[str] = []
    for rel_path, template_name in _GIT_HYGIENE_FILES:
        template = _SCAFFOLD_DIR / template_name
        local = repo_root / rel_path
        if template.is_file() and not local.exists():
            shutil.copy2(template, local)
            created.append(rel_path)
    return created


def _report_git_hygiene_gaps(gaps: list[tuple[str, list[str]]]) -> None:
    for rel_path, missing in gaps:
        print(f"⚠  {rel_path} is missing {len(missing)} rule(s) the template ships:")
        # Every rule, not a head slice: the ones that matter most on a real hub -- the
        # `ontology-hub-publish/**` allowlist and the `**/.import/*` client-evidence
        # block -- sort late in the template, so truncating hid exactly the lines the
        # operator needed to see.
        for rule in missing:
            print(f"   {rule}")
        print(
            "   Not applied automatically: this file is yours to extend, so merge the "
            "rules you want by hand. See scaffold guidance in CICD.md."
        )


def _derived_workflow_substitutions(repo_root: Path) -> dict[str, str]:
    """Return workflow placeholders derivable from an existing repo, or ``{}``.

    Only ``DBT_CI_PROFILE_YAML``, and only for a dataplatform. It is the one value that
    kept `--refresh-workflows` from installing a *missing* PR gate (#705), and both of
    its inputs are already on disk: the profile name in ``dbt_project.yml`` and the
    adapter in the ``dbt-*`` pin the scaffold wrote into ``pyproject.toml``. Reporting a
    gap the operator has no supported way to close is worse than the gap.

    Returns ``{}`` rather than guessing whenever either input is unreadable, which
    leaves the caller's existing report-and-skip path in charge.
    """
    project_file = repo_root / "dbt_project.yml"
    pyproject = repo_root / "pyproject.toml"
    if not project_file.is_file() or not pyproject.is_file():
        return {}
    try:
        document = yaml.safe_load(project_file.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    profile = (document or {}).get("profile") if isinstance(document, dict) else None
    if not isinstance(profile, str) or not profile.strip():
        return {}
    try:
        pins = pyproject.read_text(encoding="utf-8")
    except OSError:
        return {}
    adapter = next(
        (
            canonical
            for canonical, distribution in DBT_ADAPTER_PACKAGES.items()
            if distribution in pins
        ),
        None,
    )
    if adapter is None:
        return {}
    from .setup import _ci_profile_yaml_block

    derived = {"DBT_CI_PROFILE_YAML": _ci_profile_yaml_block(profile.strip(), adapter)}
    # The deploy workflow's {ORG}/{HUB_REPO} name the hub, which the packages.yml pin
    # already records (#1114): without them a missing deploy workflow could not be
    # installed, and promote.yml would have nothing to call.
    packages = repo_root / "packages.yml"
    if packages.is_file():
        try:
            org, _, repo = _parse_hub_package_pin(
                packages.read_text(encoding="utf-8")
            ).org_repo.partition("/")
        except (OSError, ValueError):
            org = repo = ""
        if org and repo:
            derived.update({"ORG": org, "HUB_REPO": repo})
    return derived


def _migrate_dataplatform_custom_models(repo_root: Path, check: bool) -> None:
    """Migrate a legacy ``models/custom/`` directory to ``models/downstream_only/``.

    DD-206 Phase 1 renamed the *fresh-scaffold* placeholder, but a dataplatform
    repo scaffolded before that rename still has a real ``models/custom/``
    directory -- possibly with real user-authored dbt models in it. Nothing
    else migrates an existing repo, so ``update`` does it here, as part of its
    normal managed-file refresh.

    Idempotent: a repo with no ``models/custom/`` (never had one, or already
    migrated) is a silent no-op -- this is what makes repeated ``update`` runs
    print nothing about this step after the first successful migration.

    Never touches anything when both directories already exist -- that is a
    real conflict (e.g. a partial hand-migration) the user must resolve; this
    prints a warning and lets the rest of ``update`` continue normally.
    """
    custom_dir = repo_root / "models" / "custom"
    downstream_dir = repo_root / "models" / "downstream_only"

    if not custom_dir.is_dir():
        return  # never existed, or already migrated -- nothing to do

    if downstream_dir.exists():
        print(
            "⚠  Both models/custom/ and models/downstream_only/ exist.\n"
            "   DD-206 renamed models/custom/ to models/downstream_only/, but this repo\n"
            "   has content in both directories -- resolve the conflict by hand (merge\n"
            "   the two, or remove whichever is stale) and re-run `update`. Nothing was\n"
            "   moved automatically."
        )
        return

    if check:
        print(
            "ℹ  models/custom/ exists and will be migrated to models/downstream_only/\n"
            "   (DD-206) on the next `update` run without --check."
        )
        return

    # Prefer `git mv` -- it preserves file history -- but only when this repo
    # is (or is inside) a git repo and the move succeeds cleanly. Any failure
    # (not a git repo, dirty index conflict, etc.) falls back to a plain
    # filesystem move so the migration still completes.
    git_result = subprocess.run(
        ["git", "mv", "models/custom", "models/downstream_only"],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    if git_result.returncode != 0:
        shutil.move(str(custom_dir), str(downstream_dir))

    print(
        "📦 Migrated models/custom/ -> models/downstream_only/ (DD-206): downstream-owned\n"
        "   dbt models now live under the new path. Update any dbt selectors, docs, or\n"
        "   CI configuration that still reference models/custom/."
    )


def _migrate_analysis_file_names(repo_root: Path, check: bool) -> None:
    """Rename ``_analysis/`` files to the ``src-``/``dom-``/``hub.`` convention.

    The old names did not say what a file was keyed by: ``tms-affinity.yaml`` is about a
    source system, ``booking-alignment.yaml`` about an ontology domain. Readers accept
    both names for one minor release, so this is not needed for correctness, but it is
    what lets the fallback be removed without stranding a hub.

    Same contract as :func:`_migrate_dataplatform_custom_models`: a silent no-op once
    migrated, report-only under ``--check``, ``git mv`` with a plain-move fallback, and a
    pair where both names exist is reported and left alone rather than guessed at.
    """
    from ..core import analysis_paths
    from ..core.hub_utils import find_hub_root

    hub_root = find_hub_root(repo_root, require_model=False)
    if hub_root is None:
        return
    from ..core.source_disposition import split_legacy_ledger

    directory = analysis_paths.analysis_dir(hub_root)
    # The single ledger is split per source system rather than renamed (#943): same
    # contract -- report under --check, never lose an entry, silent once done.
    try:
        split = split_legacy_ledger(hub_root, dry_run=check)
    except Exception as exc:  # an unparseable ledger is validate's to report, not ours to eat
        print(f"⚠  Could not split table-dispositions.yaml per source system: {exc}")
        split = {}
    if split:
        verb = "will be split" if check else "Split"
        print(
            f"{'ℹ ' if check else '📦'} {verb} table-dispositions.yaml into one ledger per "
            f"source system ({sum(split.values())} entr(y/ies)):"
        )
        for system, count in split.items():
            print(f"   {system}: {count} -> src-{system}.table-dispositions.yaml")
    renames = analysis_paths.legacy_renames(directory)
    conflicts = analysis_paths.legacy_conflicts(directory)
    for old, new in conflicts:
        print(
            f"⚠  Both {old.name} and {new.name} exist in {directory.name}/. The newer "
            f"convention wins when reading; delete {old.name} once you have checked it "
            "holds nothing the other lacks. Nothing was moved automatically."
        )
    if not renames:
        return
    if check:
        print(
            f"ℹ  {len(renames)} _analysis/ file(s) use pre-5.22 names and will be renamed "
            "to the src-/dom-/hub. convention on the next `update` run without --check:"
        )
        for old, new in renames:
            print(f"   {old.name} -> {new.name}")
        return
    for old, new in renames:
        git_result = subprocess.run(
            ["git", "mv", old.name, new.name],
            cwd=directory,
            capture_output=True,
            text=True,
        )
        if git_result.returncode != 0:
            shutil.move(str(old), str(new))
    print(
        f"📦 Renamed {len(renames)} _analysis/ file(s) to the src-<system> / "
        "dom-<domain> / hub. convention, so each name says what it is about:"
    )
    for old, new in renames:
        print(f"   {old.name} -> {new.name}")


def _report_non_cascading_table_dispositions(repo_root: Path) -> None:
    """Say which table-grain dispositions no longer answer for their columns (#948).

    Before #881 any table-grain entry retired its table's gap columns from the DD-169
    gate. Since then only ``not-business-data`` and ``blueprint-gap`` do, so a hub that
    recorded table-grain ``deferred`` or ``bound`` finds the gate blocking on columns it
    believes are decided. Read-only, so it runs the same with and without ``--check``.
    """
    from ..core.alignment_report import undecided_gap_columns
    from ..core.hub_utils import find_hub_root
    from ..core.source_disposition import load_dispositions, non_cascading_table_entries

    hub_root = find_hub_root(repo_root, require_model=False)
    if hub_root is None:
        return
    entries = non_cascading_table_entries(load_dispositions(hub_root))
    if not entries:
        return
    tables = {(str(e.get("system") or ""), str(e.get("table") or "")) for e in entries}
    try:
        undecided = [
            c for c in undecided_gap_columns(hub_root) if (c.system, c.table) in tables
        ]
    except Exception:  # defensive: a broken alignment is validate's problem, not update's
        return
    if not undecided:
        return
    print(
        f"⚠  {len(entries)} table-grain disposition(s) (deferred / bound / "
        f"registered-extension) no longer decide their tables' columns (#881): "
        f"{len(undecided)} gap column(s) in those tables are undecided for the DD-169 gate."
    )
    print(
        "   Decide them with `kairos-ontology draft-gap-decisions --suggest`, then "
        "`--apply`."
    )


@click.command()
@click.option(
    "--check",
    is_flag=True,
    help="Report outdated files without modifying anything (exit 1 on drift).",
)
@click.option(
    "--upgrade",
    is_flag=True,
    help="Upgrade the toolkit dependency to the channel's latest version.",
)
@click.option(
    "--test-ref",
    metavar="BRANCH-OR-SHA",
    help="Resolve an unreleased Git ref to an immutable SHA and install it.",
)
@click.option(
    "--restore", is_flag=True, help="Restore the exact dependency source saved by --test-ref."
)
@escape_option(
    "toolkit.version-downgrade",
    "--allow-downgrade",
    is_flag=True,
    help="Allow --upgrade to move the toolkit pin backwards to an older version.",
)
@click.option(
    "--refresh-workflows",
    is_flag=True,
    help="Also rewrite scaffolded .github/workflows/*.yml that match a shipped template.",
)
@click.option("--force-managed", is_flag=True, hidden=True)
def update(check, upgrade, test_ref, restore, allow_downgrade, refresh_workflows, force_managed):
    """Update toolkit-managed files to the installed toolkit version.

    Scans .github/ for files stamped by kairos-ontology-toolkit and refreshes
    them from the currently installed package.  Missing managed files (e.g.,
    newly added skills) are created automatically.  Skills that have the
    managed marker but are no longer in the current scaffold (renamed or
    removed) are deleted.  Use --check to preview what would change without
    writing anything.

    Use --upgrade to upgrade the toolkit dependency based on the channel
    configured in [tool.kairos] of pyproject.toml (stable or preview).
    Use --test-ref to resolve a branch or SHA to an immutable Git commit, lock,
    sync, and force a managed-file refresh without changing the configured
    release channel.  Then use --restore to return to the exact dependency
    source saved before the test.

    --upgrade never moves the pin backwards: if the channel resolves to a version
    older than the hub's current pin it refuses, unless --allow-downgrade is given.

    \b
    Exit codes (with --check):
      0  All managed files are up to date
      1  One or more files are outdated, missing or stale, or a scaffolded workflow
         diverges without being declared under [tool.kairos] customized-workflows

    \b
    Managed files (do not edit manually -- `update` replaces them):
      CICD.md, CONTRIBUTING.md
      AGENTS.md -- only the block between its managed-begin/-end markers; text
        outside it is yours and is kept (an AGENTS.md without the block gets it
        prepended)
      .github/copilot-instructions.md (a pointer to AGENTS.md)
      .claude/skills/<skill>/ -- SKILL.md and every file the skill ships beside it
      the per-directory README.md guides under ontology-hub/ and .import/
      ontology-hub/decisions/{README.md,HUB-DD-template.md.template}

    Yours, and never overwritten: .gitignore, .gitattributes, .openwikiignore-style
    rule files (gaps are reported), .claude/settings.json (replaced only when it
    matches a known superseded generation), and the decisions/ and feedback/ index.md
    files, which `kairos-ontology decision` and `... feedback` regenerate from your
    own records.
    """
    selected_modes = sum((bool(upgrade), test_ref is not None, bool(restore)))
    if selected_modes > 1:
        raise click.UsageError("--upgrade, --test-ref, and --restore are mutually exclusive")
    if check and (test_ref is not None or restore):
        raise click.UsageError("--check cannot be combined with --test-ref or --restore")
    if allow_downgrade and not upgrade:
        raise click.UsageError("--allow-downgrade only applies to --upgrade")

    # --- Re-root to the real managed hub root (DD-062) -----------------------
    # `update` only ever touches the toolkit pin + managed .github/ files, which
    # live at the managed root.  Running from a content subdirectory (e.g. the
    # ontology-hub/ folder) must NOT scaffold a second hub — walk up to the real
    # root and operate there.
    from ..core.hub_utils import find_managed_root

    managed_root = find_managed_root(Path.cwd())
    if managed_root is not None and managed_root != Path.cwd().resolve():
        print(
            f"↪ Detected hub root at {managed_root} (you ran from {Path.cwd()}) — operating there."
        )
        os.chdir(managed_root)

    # Detect repo type: dataplatform (has dbt_project.yml) vs ontology-hub. Computed
    # once, up front, so both the --upgrade channel gate below and the managed-file
    # refresh further down agree on which repo kind they're operating on.
    repo_root = Path.cwd()
    is_dataplatform = (repo_root / "dbt_project.yml").is_file()
    if managed_root is not None:
        report_failed_deferred_install(repo_root)

    # --- Temporarily test or restore an exact toolkit dependency source --------
    if test_ref is not None or restore:
        if managed_root is None:
            print(
                f"❌ No ontology hub found at {Path.cwd()} or any parent directory.\n"
                "   Run this command from a hub root containing pyproject.toml."
            )
            raise SystemExit(1)

        action = "restore" if restore else "test-ref"
        refuse_when_venv_is_held(repo_root)
        snapshot: _DependencyFilesSnapshot | None = None
        expect: str | None = None
        try:
            with (
                _dependency_files_transaction(Path.cwd()) as snapshot,
                _managed_files_transaction(Path.cwd()),
            ):
                content = snapshot.pyproject_content.decode("utf-8")
                if restore:
                    without_state, state = _remove_toolkit_test_ref_state(content)
                    new_content = _rewrite_toolkit_dependency_source(
                        without_state, state.restore_source
                    )
                    installed_ref = state.restore_source
                else:
                    if _read_toolkit_test_ref_state(content) is not None:
                        raise ValueError(
                            "a toolkit test-ref session is already active; run "
                            "`kairos-ontology update --restore` first"
                        )
                    sha = _resolve_toolkit_ref_sha(test_ref)
                    if sha is None:
                        raise ValueError(
                            f"could not resolve toolkit ref {test_ref!r} to an immutable "
                            "commit SHA; verify the ref and `gh auth status`, then retry"
                        )
                    prior_source = _single_toolkit_dependency_source(content)
                    state = _ToolkitTestRefState(test_ref, sha, prior_source)
                    new_content = _rewrite_toolkit_dependency_source(
                        content, _toolkit_git_sha_source(sha)
                    )
                    new_content = _add_toolkit_test_ref_state(new_content, state)
                    installed_ref = sha
                    expect = f"sha:{sha}"

                snapshot.pyproject.write_bytes(new_content.encode("utf-8"))
                _lock_and_sync_dependency()
                refresh_code = _refresh_with_installed_toolkit(
                    False, installed_ref, rollback=snapshot, expect=expect
                )
                if refresh_code != 0:
                    raise RuntimeError(f"managed-file refresh exited with status {refresh_code}")
        except (OSError, UnicodeError, ValueError, RuntimeError) as exc:
            resync_error = _resync_restored_dependency()
            if snapshot is not None:
                _restore_dependency_files(snapshot)
            resync_guidance = f"\n   ⚠ {resync_error}" if resync_error else ""
            print(
                f"❌ Toolkit {action} failed; dependency and managed files were rolled back.\n"
                f"   {exc}{resync_guidance}"
            )
            raise SystemExit(1)

        if sys.platform == "win32":
            # The install has not happened yet: it runs after this process exits and can
            # still fail and roll back (#1180). Say so instead of a success tick.
            what = "prior toolkit dependency source" if restore else (
                f"toolkit test ref {test_ref!r} ({installed_ref})"
            )
            print(f"   Pinned the {what} in pyproject.toml; it installs once this process exits.")
        elif restore:
            print("   ✓ Restored the exact prior toolkit dependency source")
        else:
            print(f"   ✓ Toolkit test ref {test_ref!r} pinned to {installed_ref}")
        raise SystemExit(0)

    # --- Upgrade toolkit dependency via uv ------------------------------------
    if upgrade:
        if is_dataplatform and not _has_kairos_channel():
            print(
                "❌ This dataplatform repo has no [tool.kairos] channel configured.\n"
                "   The toolkit dependency is pinned as an unversioned git source, so\n"
                "   there is nothing for --upgrade to resolve against or write a result\n"
                "   into. Recently-scaffolded dataplatforms (kairos-ontology "
                "init-dataplatform)\n"
                "   get a channel-based pin automatically; see CICD.md for the manual\n"
                "   migration steps for a repo scaffolded before this existed."
            )
            raise SystemExit(1)
        refuse_when_venv_is_held(repo_root)
        channel = _read_hub_channel()
        ref = _resolve_channel(channel)
        if ref is None:
            print(
                f"⚠  Could not resolve channel '{channel}' — is 'gh' installed and authenticated?"
            )
            raise SystemExit(1)
        print(f"📦 Channel: {channel} → {ref}")

        # Update the pyproject.toml dependency pin first
        pyproject = Path.cwd() / "pyproject.toml"
        version = _tag_to_version(ref)

        # Refuse to move the pin backwards unless explicitly allowed.  Every release
        # after v5.0.2 is a pre-release, so the 'stable' channel resolves to v5.0.2:
        # a hub pinned to a current pre-release would otherwise be silently
        # downgraded to a toolkit predating the fixes its scaffold depends on.
        current_pin = _read_pinned_toolkit_version()
        if current_pin is not None and not allow_downgrade:
            from packaging.version import InvalidVersion, Version

            try:
                is_downgrade = Version(version) < Version(current_pin)
            except InvalidVersion:
                is_downgrade = False
            if is_downgrade:
                print(
                    f"❌ Refusing to downgrade the toolkit pin: channel '{channel}' resolves to\n"
                    f"   v{version}, which is OLDER than this hub's current pin v{current_pin}.\n"
                    "   Change [tool.kairos] channel, or pass --allow-downgrade to proceed."
                )
                raise SystemExit(1)

        if not pyproject.is_file():
            # Auto-generate pyproject.toml from scaffold template only for a
            # legacy managed hub (positive .github marker but no pin file yet).
            # When no managed root was found anywhere up the tree, refuse —
            # fabricating here would manufacture a spurious second hub (DD-062).
            if managed_root is None:
                print(
                    f"❌ No ontology hub found at {Path.cwd()} or any parent directory.\n"
                    "   Run this command from a hub root, or use "
                    "'kairos-ontology new-repo' / 'init' to create one."
                )
                raise SystemExit(1)
            template = _SCAFFOLD_DIR / "pyproject.toml.template"
            if template.is_file():
                repo_name = Path.cwd().name
                content = template.read_text(encoding="utf-8")
                content = content.replace("{repo_name}", repo_name)
                content = content.replace("{description}", repo_name)
                content = content.replace("{toolkit_ref}", ref)
                content = content.replace("{toolkit_version}", version)
                content = content.replace("{toolkit_channel}", channel)
                pyproject.write_text(content, encoding="utf-8")
                print("   ✓ Created pyproject.toml (was missing)")
            else:
                print("❌ pyproject.toml not found and cannot generate it")
                raise SystemExit(1)
        # The state the Windows deferred install puts back if it fails (#1180).
        prior_dependencies = _snapshot_dependency_files(Path.cwd())
        if pyproject.is_file():
            content = pyproject.read_text(encoding="utf-8")
            whl_url = _whl_url(ref)
            # Match both old git+https format and new .whl URL format, and
            # preserve any extras marker (e.g. kairos-ontology-toolkit[flatfile])
            # so optional-dependencies pins are rewritten too — otherwise they
            # stay on the old version and `uv lock` fails with conflicting URLs.
            new_content = re.sub(
                r"kairos-ontology-toolkit(\[[^\]]*\])?\s*@\s*(?:"
                r'git\+https://github\.com/Cnext-eu/kairos-ontology-toolkit\.git@[^\s"]*'
                r'|https://github\.com/Cnext-eu/kairos-ontology-toolkit/releases/download/[^\s"]*'
                r")",
                lambda m: f"kairos-ontology-toolkit{m.group(1) or ''} @ {whl_url}",
                content,
            )
            if new_content != content:
                pyproject.write_text(new_content, encoding="utf-8")
                print(f"   ✓ Updated pyproject.toml pin to {ref} (.whl)")

        # Lock and sync with uv
        print("   Syncing environment with uv ...")
        result = subprocess.run(["uv", "lock"], capture_output=True, text=True)
        if result.returncode != 0:
            print(f"❌ uv lock failed:\n{result.stderr}")
            raise SystemExit(1)
        if sys.platform == "win32":
            # On Windows the running .exe is locked and uv sync cannot replace it: the
            # install runs after this process exits (below) and can still roll back (#1180).
            if version != _toolkit_version:
                print(f"   Pinned {ref} in pyproject.toml; it installs once this process exits.")
            else:
                print(f"   ✓ Upgraded to {ref}")
        else:
            from .shared import uv_sync_command

            result = subprocess.run(uv_sync_command(), capture_output=True, text=True)
            if result.returncode != 0:
                print(f"❌ uv sync failed:\n{result.stderr}")
                raise SystemExit(1)
            print(f"   ✓ Upgraded to {ref}")

        # Upgrading the toolkit only ever moved the toolkit pin -- reference models
        # drifted independently (issue #551), sometimes for over a dozen minor
        # versions, because nothing upgraded that pin in the same pass. A hub that
        # actually pins one (an ontology hub; a dataplatform repo never does) gets
        # it upgraded here too, non-atomically with the toolkit upgrade above (that
        # upgrade was never transactional either) but never silently left behind.
        if pyproject.is_file() and "kairos-ontology-referencemodels" in pyproject.read_text(
            encoding="utf-8"
        ):
            try:
                _upgrade_refmodels(None)
            except click.ClickException as exc:
                print(
                    f"⚠  Toolkit upgraded to {ref}, but the reference-models upgrade failed:\n"
                    f"   {exc}\n"
                    "   Run `kairos-ontology update-refmodels` to retry."
                )
                raise SystemExit(1)

        # The managed-file refresh below runs in THIS process, which still has the
        # OLD toolkit loaded in memory (_toolkit_version / _SCAFFOLD_DIR are bound
        # to the previously-imported module).  If the version actually changed,
        # refresh under the NEW version's scaffold and version stamp.
        if version != _toolkit_version:
            try:
                refresh_code = _refresh_with_installed_toolkit(
                    check, ref, rollback=prior_dependencies, expect=f"version:{version}"
                )
            except RuntimeError as exc:
                print(
                    f"⚠  Could not auto-refresh managed files ({exc}).\n"
                    f"   Run `uv run kairos-ontology update` to finish the upgrade."
                )
                raise SystemExit(1)
            if refresh_code == 0 and not is_dataplatform:
                _print_regeneration_reminder()
            raise SystemExit(refresh_code)

    if is_dataplatform:
        managed_map = _managed_dataplatform_map()
    else:
        managed_map = _managed_scaffold_map()

    # --- models/custom/ -> models/downstream_only/ migration (DD-206 follow-up) --
    # DD-206 Phase 1 renamed the *fresh-scaffold* placeholder from models/custom/
    # to models/downstream_only/, but a dataplatform repo scaffolded before that
    # rename still has a real models/custom/ directory -- possibly containing
    # real user-authored dbt models, not just a placeholder. Nothing else
    # migrates that repo, so `update` does it here: automatically, idempotently
    # (silent no-op once migrated, or if the repo never had models/custom/), and
    # only for dataplatform repos -- a hub repo never has a models/ directory in
    # the first place.
    if is_dataplatform:
        _migrate_dataplatform_custom_models(repo_root, check)

    updated: list[tuple[str, str]] = []
    outdated: list[tuple[str, str]] = []
    missing: list[str] = []
    created: list[str] = []
    current: list[str] = []

    for rel_path, scaffold_src in managed_map.items():
        local_file = repo_root / rel_path
        if rel_path in _MANAGED_REGION_FILES:
            # DD-246: only the delimited region is the toolkit's; drift outside it is the
            # repository's own text and is never reported or rewritten.
            existing = local_file.read_text(encoding="utf-8") if local_file.is_file() else None
            region_ver = _get_region_version(existing) if existing is not None else None
            if region_ver == _toolkit_version and not force_managed:
                current.append(rel_path)
                continue
            new_content = _managed_region_update(
                existing, scaffold_src.read_text(encoding="utf-8"), _toolkit_version
            )
            if new_content == existing:
                current.append(rel_path)
            elif check:
                if existing is None:
                    missing.append(rel_path)
                else:
                    outdated.append((rel_path, region_ver or "unmanaged"))
            else:
                local_file.write_text(new_content, encoding="utf-8")
                if existing is None:
                    created.append(rel_path)
                else:
                    updated.append((rel_path, region_ver or "unmanaged"))
            continue
        if not local_file.is_file():
            if check:
                missing.append(rel_path)
            else:
                _copy_managed(scaffold_src, local_file)
                created.append(rel_path)
            continue

        local_content = local_file.read_text(encoding="utf-8")
        local_ver = _get_managed_version(local_content)

        if local_ver == _toolkit_version and not force_managed:
            current.append(rel_path)
            continue

        scaffold_content = scaffold_src.read_text(encoding="utf-8")
        new_content = _stamp_managed(scaffold_content, _toolkit_version)
        if local_content == new_content:
            current.append(rel_path)
            continue

        if check:
            outdated.append((rel_path, local_ver or "unmanaged"))
        else:
            local_file.write_text(new_content, encoding="utf-8")
            updated.append((rel_path, local_ver or "unmanaged"))

    # --- Skill assets without a marker (#1102) --------------------------------
    # A skill's exemplar .ttl/.yaml cannot carry the HTML-comment marker, so identity is
    # the LF-normalized bytes: a checkout's line endings never count as drift.
    for rel_path, scaffold_src in _managed_skill_assets(is_dataplatform).items():
        local_file = repo_root / rel_path
        if not local_file.is_file():
            if check:
                missing.append(rel_path)
            else:
                local_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(scaffold_src, local_file)
                created.append(rel_path)
        elif _lf_normalized_bytes(local_file) == _lf_normalized_bytes(scaffold_src):
            current.append(rel_path)
        elif check:
            outdated.append((rel_path, "differs"))
        else:
            shutil.copy2(scaffold_src, local_file)
            updated.append((rel_path, "differs"))

    # --- Stale managed-skill cleanup ----------------------------------------
    stale: list[str] = []
    removed: list[str] = []
    skills_dir = repo_root / _MANAGED_SKILLS_TREE
    scaffold_skills_dir = _SCAFFOLD_DIR / "skills"
    if skills_dir.is_dir() and scaffold_skills_dir.is_dir():
        scaffold_skill_names = {
            d.name
            for d in scaffold_skills_dir.iterdir()
            if d.is_dir() and (d / "SKILL.md").is_file()
        }
        for skill_dir in sorted(skills_dir.iterdir()):
            if not skill_dir.is_dir():
                continue
            skill_file = skill_dir / "SKILL.md"
            if not skill_file.is_file():
                continue
            if skill_dir.name in scaffold_skill_names:
                continue
            content = skill_file.read_text(encoding="utf-8")
            if not _MANAGED_MARKER_RE.search(content):
                continue
            if check:
                stale.append(skill_dir.name)
            else:
                shutil.rmtree(skill_dir)
                removed.append(skill_dir.name)

    retired_assets: list[str] = []
    removed_assets: list[str] = []
    for rel_path, scaffold_hashes in _RETIRED_MANAGED_SCAFFOLD_FILES.items():
        local_path = repo_root / rel_path
        if not local_path.is_file():
            continue
        content = local_path.read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        is_managed = bool(_MANAGED_MARKER_RE.search(content.decode("utf-8", errors="ignore")))
        if not is_managed and hashlib.sha256(content).hexdigest() not in scaffold_hashes:
            continue
        if check:
            retired_assets.append(rel_path)
        else:
            local_path.unlink()
            removed_assets.append(rel_path)

    for rel_path in _RETIRED_SCAFFOLD_DIRECTORIES:
        local_path = repo_root / rel_path
        if not local_path.is_dir() or any(local_path.iterdir()):
            continue
        if check:
            retired_assets.append(rel_path + "/")
        else:
            local_path.rmdir()
            removed_assets.append(rel_path + "/")

    # --- Reconcile .claude/settings.json (semantic-access boundary — DD-103) -
    # This file cannot be added to the managed-refresh loop above: it has no
    # version marker because `_stamp_managed` injects an HTML comment, which
    # would make the JSON invalid — and Claude Code rejects an invalid
    # settings file as a whole, silently voiding every deny rule in it.
    # Instead, `update` only ever replaces a hub's copy when its hash matches
    # a *known, superseded* scaffold generation (`_KNOWN_CLAUDE_SETTINGS_HASHES`).
    # A hand-extended settings file (extra allow rules, hooks, model config)
    # is never overwritten — it gets an advisory instead.
    #
    # This status is deliberately tracked outside the managed_map `created` /
    # `missing` / `outdated` / `updated` lists above: only the "superseded
    # hash" case is real drift that should fail `update --check` (so
    # scaffold/github-workflows/managed-check.yml catches it). A hub simply
    # missing the file, or one carrying local customizations, is reported but
    # must not flip the exit code.
    claude_settings_status: str | None = None  # "missing" | "outdated" | "advisory"
    # What changed after the generation the hub is on, so the report can name the real pending
    # change instead of one hard-coded sentence about file extensions (issue #684). None for
    # "advisory", where the hub's file matches no shipped generation and the change is unknown.
    claude_settings_change: str | None = None
    claude_settings_removed: tuple[str, ...] = ()
    claude_settings_added: tuple[str, ...] = ()
    claude_settings_src = _SCAFFOLD_DIR / "claude-settings.json"
    claude_settings_dst = repo_root / ".claude" / "settings.json"
    claude_settings_rel = ".claude/settings.json"
    # Hub-only (#1033): the deny rules guard ontology-hub/ paths and the read hooks explain a
    # domain .ttl; a dataplatform has neither, and init-dataplatform never installs the file.
    if claude_settings_src.is_file() and not is_dataplatform:
        if not claude_settings_dst.is_file():
            claude_settings_status = "missing"
            if not check:
                claude_settings_dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(claude_settings_src, claude_settings_dst)
        else:
            # Hash the LF-normalized bytes, not the raw bytes (issue #684). Git for Windows
            # checks out CRLF by default, so a raw-byte hash classifies an identical file
            # differently per platform -- which made `update --check` exit 1 on Windows and 0
            # on Linux for the same commit, and only Windows went on to replace the file. The
            # retired-managed-file loop above already normalizes for exactly this reason.
            local_hash = hashlib.sha256(_lf_normalized_bytes(claude_settings_dst)).hexdigest()
            scaffold_hash = hashlib.sha256(_lf_normalized_bytes(claude_settings_src)).hexdigest()
            if local_hash == scaffold_hash:
                pass  # already current; silent no-op
            elif local_hash in _KNOWN_CLAUDE_SETTINGS_GENERATIONS:
                claude_settings_status = "outdated"
                claude_settings_change = _KNOWN_CLAUDE_SETTINGS_GENERATIONS[local_hash]
                claude_settings_removed, claude_settings_added = _deny_rule_diff(
                    claude_settings_dst, claude_settings_src
                )
                if not check:
                    shutil.copy2(claude_settings_src, claude_settings_dst)
            else:
                claude_settings_status = "advisory"
                claude_settings_removed, claude_settings_added = _deny_rule_diff(
                    claude_settings_dst, claude_settings_src
                )

    # --- MCP server registrations (DD-245; opt-in since DD-264) ---------------
    # Opted in (`[tool.kairos] mcp = true`, set by `kairos-ontology mcp install`): created
    # when absent, never overwritten. Not opted in: a registration still exactly as the
    # scaffold shipped it is removed -- every IDE session started a server that held the
    # hub's environment, and on Windows that broke `update --test-ref`/`--upgrade`
    # (#1180). A file with other edits is the operator's and stays, with an advisory.
    # Never a --check failure. Hub-only (#1033): a dataplatform has no ontology to serve.
    from .setup import MCP_REGISTRATIONS

    hub_registrations = {} if is_dataplatform else MCP_REGISTRATIONS
    mcp_wanted = bool(hub_registrations) and mcp_opted_in(repo_root)
    for source_name, destination in hub_registrations.items():
        source = _SCAFFOLD_DIR / source_name
        target = repo_root / destination
        if not source.is_file():
            continue
        if mcp_wanted:
            if not target.exists() and not check:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
                print(f"  ✓ {destination} (Kairos MCP server registration)")
            continue
        if not target.is_file():
            continue
        if registration_is_untouched(target, source):
            if check:
                print(f"  ↺ {destination} would be removed (the MCP server is opt-in, DD-264)")
            else:
                target.unlink()
                print(
                    f"  ✓ Removed {destination}: the MCP server is opt-in (DD-264); "
                    "`kairos-ontology mcp install` adds it back"
                )
        elif registers_kairos_server(target):
            print(
                f"  ⚠  {destination} registers the Kairos MCP server and has other edits, so "
                "it is kept.\n"
                "     The server is opt-in (DD-264): remove its \"kairos\" entry, or run "
                "`kairos-ontology mcp install` to keep it."
            )

    # --- CLAUDE.md that switches AGENTS.md off (DD-246) ----------------------
    # Advisory only: the file is the repository's, and the fix is one line in it.
    _report_claude_memory_without_agents_import(repo_root)

    # --- Reconcile .github/workflows/*.yml (issue #658) ----------------------
    # Scaffolded once and never revisited, so a real fix to a workflow template
    # -- e.g. pr-validate.yml's guard against `local:` dbt package pins -- could
    # not reach any repo that already existed, and `update` reported "all managed
    # files up to date" while silently skipping them.
    #
    # Detection reverse-templates rather than hashing: some of these are rendered
    # with {ORG}/{HUB_REPO}/{DBT_CI_PROFILE_YAML} substitutions, so their on-disk
    # bytes are repo-specific and no fixed hash describes them. Refreshing is
    # opt-in because a workflow that no longer matches any shipped generation may
    # be carrying deliberate local work (real credentials, extra steps).
    refreshed_workflows: list[str] = []
    templated_destinations: set[str] = set()
    workflow_statuses: list = []
    # Read once, before the loop: a declared workflow is the hub's to keep in *any*
    # state. CICD.md promises it is never auto-refreshed and never fails `--check`, and
    # that has to hold for one pinned to an older shipped generation (`outdated`) as much
    # as for one edited past every generation (`customized`) -- #772 only covered the
    # latter, so `update --refresh-workflows` overwrote a declared, deliberately held-back
    # workflow.
    declared_workflows = declared_customized_workflows(repo_root)
    for destination, template_path in _workflow_sources(repo_root).items():
        status = classify_workflow(
            repo_root / destination,
            template_path.read_text(encoding="utf-8"),
            _superseded_workflow_templates(destination),
        )
        status = replace(status, path=destination)
        workflow_statuses.append(status)
        if template_path.name.endswith(".template"):
            templated_destinations.add(destination)
        if check or not refresh_workflows or not status.refreshable:
            continue
        if destination in declared_workflows:
            continue
        if status.state == "missing" and template_path.name.endswith(".template"):
            # A templated workflow generally needs substitution values only
            # `init-dataplatform` has, so writing it would leave {ORG} placeholders on
            # disk. But a *detected* gap with no remedy is its own problem (#705): the
            # dataplatform PR gate's sole placeholder is {DBT_CI_PROFILE_YAML}, and both
            # inputs are readable from the repo. Derive it, and fall back to reporting
            # only if anything is still unresolved afterwards.
            derived = _derived_workflow_substitutions(repo_root)
            if not derived:
                continue
            candidate = render_workflow(template_path.read_text(encoding="utf-8"), derived)
            if _PLACEHOLDER.search(_SHELL_ESCAPED.sub("", candidate)):
                continue
            (repo_root / destination).parent.mkdir(parents=True, exist_ok=True)
            (repo_root / destination).write_text(candidate, encoding="utf-8")
            refreshed_workflows.append(destination)
            continue
        rendered = render_workflow(
            template_path.read_text(encoding="utf-8"), status.substitutions or {}
        )
        (repo_root / destination).parent.mkdir(parents=True, exist_ok=True)
        (repo_root / destination).write_text(rendered, encoding="utf-8")
        refreshed_workflows.append(destination)

    outdated_workflows = [
        item.path
        for item in workflow_statuses
        if item.state == "outdated" and item.path not in declared_workflows
    ]
    customized_workflows = [item.path for item in workflow_statuses if item.state == "customized"]
    # Only *undeclared* divergence fails the check. A declared one is a deliberate,
    # reviewable choice; failing on it would break every repo with a legitimate extra
    # CI step, which is why workflows were excluded from the managed-file set (#772).
    undeclared_workflows = [
        path for path in customized_workflows if path not in declared_workflows
    ]
    missing_workflows = [
        item.path
        for item in workflow_statuses
        if item.state == "missing" and item.path not in refreshed_workflows
    ]

    git_hygiene_created = [] if check else _create_missing_git_hygiene(repo_root)
    git_hygiene_gaps = _git_hygiene_gaps(repo_root)

    # --- Hub-side _analysis/ housekeeping (DD-235, #948) --------------------
    # Printed before the report so `--check` shows it too, and never flips the exit
    # code: renames are a layout migration and the disposition note is about authored
    # decisions, neither is managed-file drift.
    if not is_dataplatform:
        _migrate_analysis_file_names(repo_root, check)
        _report_non_cascading_table_dispositions(repo_root)

    # --- Report -------------------------------------------------------------
    if check:
        if outdated:
            print(f"⚠  {len(outdated)} file(s) need updating:")
            for path, ver in outdated:
                print(f"   {path}  ({ver} → {_toolkit_version})")
        if missing:
            print(f"⚠  {len(missing)} managed file(s) missing:")
            for p in missing:
                print(f"   {p}")
        if stale:
            print(f"⚠  {len(stale)} stale managed skill(s) to remove:")
            for name in stale:
                print(f"   {_MANAGED_SKILLS_TREE}/{name}/")
        if retired_assets:
            print(f"⚠  {len(retired_assets)} retired scaffold asset(s) to remove:")
            for path in retired_assets:
                print(f"   {path}")
        if outdated_workflows:
            print(f"⚠  {len(outdated_workflows)} scaffolded workflow(s) need refreshing:")
            for path in outdated_workflows:
                print(f"   {path}")
            print("   Run `kairos-ontology update --refresh-workflows` to apply.")
        if missing_workflows:
            print(f"⚠  {len(missing_workflows)} scaffolded workflow(s) missing:")
            for path in missing_workflows:
                print(f"   {path}")
            print(
                "   This repo has no PR-time gate for the missing workflow(s). Run "
                "`kairos-ontology update --refresh-workflows`, or re-run the relevant "
                "init-dataplatform step if that reports no change needed. See CICD.md."
            )
        if customized_workflows:
            declared = [p for p in customized_workflows if p in declared_workflows]
            undeclared = [p for p in customized_workflows if p not in declared_workflows]
            if undeclared:
                print(f"⚠  {len(undeclared)} workflow(s) differ from the shipped template:")
                for path in undeclared:
                    print(f"   {path}")
                print(
                    "   They carry local edits (or a generation this toolkit no longer "
                    "ships) and were left alone — the next `update` will not revert them, "
                    "but nothing is checking them either."
                )
                print(
                    "   Declare each one you meant to edit, in this repo's pyproject.toml:"
                )
                print("     [tool.kairos]")
                print(f"     {DECLARED_WORKFLOWS_KEY} = [")
                for path in undeclared:
                    print(f'       "{path}",')
                print("     ]")
                print(
                    "   If the edit is worth having everywhere, send it upstream instead — "
                    "that is how `--no-sync` and the architecture drift gate became "
                    "defaults."
                )
            if declared:
                print(
                    f"ℹ  {len(declared)} declared workflow customization(s), left alone:"
                )
                for path in declared:
                    print(f"   {path}")
        _report_git_hygiene_gaps(git_hygiene_gaps)
        for rel_path, template_name in _GIT_HYGIENE_FILES:
            if (_SCAFFOLD_DIR / template_name).is_file() and not (repo_root / rel_path).is_file():
                print(
                    f"ℹ  {rel_path} not present — run `update` (without --check) to create it."
                )
        if claude_settings_status == "missing":
            print(
                f"ℹ  {claude_settings_rel} not present — run `update` (without --check) to create it."
            )
        elif claude_settings_status == "outdated":
            print(f"⚠  {claude_settings_rel} needs updating: {claude_settings_change}.")
            _print_deny_rule_diff(claude_settings_removed, claude_settings_added)
        elif claude_settings_status == "advisory":
            print(
                f"ℹ  {claude_settings_rel} matches no shipped generation (local"
                f" edits, or a generation this toolkit no longer ships) and was left"
                f" alone — please review and merge the updated deny rules by hand."
            )
            _print_deny_rule_diff(claude_settings_removed, claude_settings_added)
        if (
            not outdated
            and not missing
            and not stale
            and not retired_assets
            and not outdated_workflows
            and not missing_workflows
            and not git_hygiene_gaps
            and not undeclared_workflows
            and claude_settings_status != "outdated"
        ):
            print(f"✅ All managed files are up to date (v{_toolkit_version})")
        else:
            raise SystemExit(1)
    else:
        if created:
            print(f"✅ Created {len(created)} new file(s) (v{_toolkit_version}):")
            for path in created:
                print(f"   {path}")
        if updated:
            print(f"✅ Updated {len(updated)} file(s) to v{_toolkit_version}:")
            for path, ver in updated:
                print(f"   {path}  ({ver} → {_toolkit_version})")
        if removed:
            print(f"🗑️  Removed {len(removed)} stale managed skill(s):")
            for name in removed:
                print(f"   {_MANAGED_SKILLS_TREE}/{name}/")
        if removed_assets:
            print(f"🗑️  Removed {len(removed_assets)} retired scaffold asset(s):")
            for path in removed_assets:
                print(f"   {path}")
        if refreshed_workflows:
            print(f"✅ Refreshed {len(refreshed_workflows)} scaffolded workflow(s):")
            for path in refreshed_workflows:
                print(f"   {path}")
        elif outdated_workflows:
            print(f"⚠  {len(outdated_workflows)} scaffolded workflow(s) need refreshing:")
            for path in outdated_workflows:
                print(f"   {path}")
            print("   Run `kairos-ontology update --refresh-workflows` to apply.")
        still_missing_workflows = [p for p in missing_workflows if p not in refreshed_workflows]
        if still_missing_workflows:
            print(f"⚠  {len(still_missing_workflows)} scaffolded workflow(s) missing:")
            for path in still_missing_workflows:
                print(f"   {path}")
            if any(path in templated_destinations for path in still_missing_workflows):
                print(
                    "   This repo has no PR-time gate for the missing workflow(s). These need "
                    "substitution values only `init-dataplatform` has -- re-run the relevant "
                    "init-dataplatform step, or create the file manually. See CICD.md."
                )
            else:
                print(
                    "   This repo has no PR-time gate for the missing workflow(s). Run "
                    "`kairos-ontology update --refresh-workflows` to create them."
                )
        if customized_workflows:
            print(f"ℹ  {len(customized_workflows)} workflow(s) differ from the shipped template:")
            for path in customized_workflows:
                print(f"   {path}")
            print("   Left alone: they carry local edits, or a generation no longer shipped.")
        for rel_path in git_hygiene_created:
            print(f"  ✓ Created {rel_path}")
        _report_git_hygiene_gaps(git_hygiene_gaps)
        if claude_settings_status == "missing":
            print(f"  ✓ Created {claude_settings_rel} (denies raw ttl/rdf/owl Grep)")
        elif claude_settings_status == "outdated":
            print(f"  ✓ Updated {claude_settings_rel}: {claude_settings_change}")
            _print_deny_rule_diff(claude_settings_removed, claude_settings_added)
        elif claude_settings_status == "advisory":
            print(
                f"ℹ  {claude_settings_rel} matches no shipped generation (local"
                f" edits, or a generation this toolkit no longer ships) and was left"
                f" alone — please review and merge the updated deny rules by hand."
            )
            _print_deny_rule_diff(claude_settings_removed, claude_settings_added)
        if (
            not updated
            and not created
            and not removed
            and not removed_assets
            and not git_hygiene_created
            and not git_hygiene_gaps
        ):
            print(f"✅ All managed files are up to date (v{_toolkit_version})")

    # --- Ensure package.json exists (Mermaid CLI for SVG export) -------------
    if not check:
        pkg_json = repo_root / "package.json"
        pkg_src = _SCAFFOLD_DIR / "ontology-hub" / "package.json.template"
        if not pkg_json.is_file() and pkg_src.is_file():
            shutil.copy2(pkg_src, pkg_json)
            print("  ✓ Created package.json (run 'npm install' for Mermaid CLI SVG export)")

    # --- Ensure .env.example exists (AI provider config) ---------------------
    if not check:
        env_example_src = _SCAFFOLD_DIR / ".env.example"
        env_example_dst = repo_root / ".env.example"
        if not env_example_dst.is_file() and env_example_src.is_file():
            shutil.copy2(env_example_src, env_example_dst)
            print("  ✓ Created .env.example (AI provider configuration template)")

    # --- Ensure .devcontainer exists (VS Code Dev Container) -----------------
    if not check:
        devcontainer_dst = repo_root / ".devcontainer"
        devcontainer_src = _SCAFFOLD_DIR / ".devcontainer"
        if not devcontainer_dst.exists() and devcontainer_src.is_dir():
            shutil.copytree(devcontainer_src, devcontainer_dst)
            print("  ✓ Created .devcontainer/ (VS Code Dev Container with Node.js)")


#: The commands whose output a hub tracks and `pr-validate.yml` regenerates and diffs.
#: Kept in step with that workflow's `compile` and `architecture` jobs.
HUB_REGENERATION_COMMANDS = (
    # First: an upgrade also moves the reference-models pin, and compile emits the seeds
    # this regenerates (DD-257). A no-op in a hub that generated none.
    "uv run kairos-ontology export-reference-list --all",
    "uv run kairos-ontology compile --all --emit --confirm-emit",
    "uv run kairos-ontology project --target erd --target ddd",
)


def _print_regeneration_reminder() -> None:
    """Name the commands that bring a hub's tracked output up to the new toolkit (#1121).

    An upgrade changes no authored input, but a new toolkit can draw or emit different
    bytes, and CI fails the pull request on any difference from what is committed. The
    upgrade itself does not regenerate: emitting is a reviewable change of its own.
    """
    print(
        "\nNext: regenerate the hub's tracked output with the new toolkit and commit it.\n"
        "CI regenerates the same files and fails the pull request on any difference:"
    )
    for command in HUB_REGENERATION_COMMANDS:
        print(f"  {command}")


def _upgrade_refmodels(version_tag: str | None) -> str:
    """Upgrade the hub's pinned reference-models release, and return the new tag.

    Shared by the standalone ``update-refmodels`` command and ``update --upgrade``
    (issue #551), so both install the exact same resolved wheel rather than one of
    them trusting the pip index. Raises :class:`click.ClickException` on any
    failure — a caller that wants to treat this as a non-fatal partial failure
    (as ``update --upgrade`` does) must catch it itself.
    """
    repo_dir = Path.cwd()
    pyproject = repo_dir / "pyproject.toml"

    tag = _resolve_refmodels_tag(version_tag)
    if tag is None:
        raise click.ClickException(
            "Could not resolve a reference-models release "
            "(is 'gh' installed and authenticated?). Pin left unchanged."
        )

    # Install the exact resolved wheel — never the pip index, which has no
    # kairos-ontology-referencemodels package to find at all (it ships only as a
    # GitHub Release wheel, DD-158), so "uv pip install --upgrade <name>" without
    # --version silently did nothing while still reporting success.
    whl_url = _refmodels_whl_url(tag)
    print(f"   Installing kairos-ontology-referencemodels {tag} …")
    result = subprocess.run(["uv", "pip", "install", whl_url], capture_output=True, text=True)
    if result.returncode != 0:
        raise click.ClickException(f"uv pip install failed:\n{result.stderr.strip()}")
    print("   ✓ Package installed")

    try:
        installed_version = importlib.metadata.version("kairos-ontology-referencemodels")
    except importlib.metadata.PackageNotFoundError:
        raise click.ClickException(
            "kairos-ontology-referencemodels not found after install — check uv environment."
        )

    if pyproject.is_file():
        content = pyproject.read_text(encoding="utf-8")
        new_content = re.sub(
            r"kairos-ontology-referencemodels\s*@\s*(?:"
            r"git\+https://github\.com/Cnext-eu/kairos-ontology-referencemodels\.git@[^\s\"]*"
            r"|https://github\.com/Cnext-eu/kairos-ontology-referencemodels/releases/download/[^\s\"]*"
            r")",
            f"kairos-ontology-referencemodels @ {whl_url}",
            content,
        )
        if new_content != content:
            pyproject.write_text(new_content, encoding="utf-8")
            print(f"   ✓ Updated pyproject.toml pin to {tag} (.whl)")
        else:
            print(f"   ℹ  pyproject.toml already pinned to {tag}")

    print("   Syncing lockfile with uv ...")
    result = subprocess.run(["uv", "lock"], capture_output=True, text=True)
    if result.returncode != 0:
        raise click.ClickException(f"uv lock failed:\n{result.stderr.strip()}")

    click.echo(f"  ✓ Reference models updated: v{installed_version} ({tag})")
    return tag


@click.command(name="update-refmodels")
@click.option(
    "--version",
    "version_tag",
    type=str,
    default=None,
    help="Specific version tag to pin (e.g. v1.33.1). Default: latest published release.",
)
def update_refmodels(version_tag):
    """Update the reference-models package to the latest (or a specific) release.

    Resolves the latest published GitHub release the same way scaffolding does
    (draft-filtered, version-ordered — not the pip index, which has no
    kairos-ontology-referencemodels package to find), installs that exact wheel,
    rewrites the pin in ``pyproject.toml``, and refreshes the lockfile.

    \b
    Examples:
        kairos-ontology update-refmodels
        kairos-ontology update-refmodels --version v1.33.1
    """
    _upgrade_refmodels(version_tag)


@click.command(name="bump-hub")
@click.argument("ref")
def bump_hub(ref):
    """Pin the hub dbt package in packages.yml to REF's full commit SHA.

    When REF is a hub release carrying the Power BI archive, also write
    hub-release.lock (tag, commit, archive SHA-256), which the promote
    workflow deploys (DD-256): the dbt package and the semantic model always
    move together, through the pull request that commits both.

    Run from a dataplatform repository root containing packages.yml (DD-206
    §2, §12 item 4). REF is a hub branch, tag, or commit SHA; it is resolved
    against the hub's GitHub repository -- read from the existing ``git:``
    line in packages.yml, commented or not -- to an immutable 40-character
    commit SHA via `gh api`. The hub package block is uncommented and pinned
    on first use, and its ``revision:`` is updated in place on every
    subsequent bump. Fails closed if REF cannot be resolved: packages.yml is
    left untouched.

    \b
    Examples:
      kairos-ontology bump-hub v1.4.0
      kairos-ontology bump-hub main
      kairos-ontology bump-hub 0123456789abcdef0123456789abcdef01234567
    """
    packages_path = Path.cwd() / "packages.yml"
    if not packages_path.is_file():
        print(
            f"❌ {packages_path} not found.\n"
            "   Run this command from a dataplatform repository root."
        )
        raise SystemExit(1)

    content = packages_path.read_text(encoding="utf-8")
    try:
        pin = _parse_hub_package_pin(content)
    except ValueError as exc:
        print(f"❌ {exc}")
        raise SystemExit(1)

    sha = _resolve_hub_ref_sha(ref, pin.org_repo, pin.host)
    if sha is None:
        print(
            f"❌ Could not resolve hub ref {ref!r} against {pin.org_repo} to an immutable\n"
            "   commit SHA; verify the ref and `gh auth status`, then retry."
        )
        raise SystemExit(1)

    new_content = _rewrite_hub_package_pin(content, sha)
    packages_path.write_text(new_content, encoding="utf-8")

    previous = pin.previous_revision or "(none)"
    action = "Uncommented and pinned" if pin.was_commented else "Updated"
    print(f"✅ {action} hub package pin in {packages_path.name}")
    print(f"   Hub:      {pin.org_repo}")
    print(f"   Ref:      {ref}")
    print(f"   Previous: {previous}")
    print(f"   New SHA:  {sha}")
    _write_hub_release_lock(Path.cwd(), ref, sha, pin.org_repo, pin.host)


def _write_hub_release_lock(root: Path, ref: str, sha: str, org_repo: str, host: str) -> None:
    """Record REF's Power BI release beside the new pin, or say why it was not (DD-256)."""
    from ..core.hub_release_lock import (
        HUB_RELEASE_LOCK_PATH,
        HubReleaseLock,
        HubReleaseLockError,
        read_hub_release_lock,
        render_hub_release_lock,
    )

    digest = _fetch_hub_release_archive_sha256(ref, org_repo, host)
    if digest is None:
        try:
            existing = read_hub_release_lock(root)
        except HubReleaseLockError:
            existing = None
        if existing is not None and existing.hub_sha != sha:
            print(
                f"⚠️  {ref!r} is not a hub release with a Power BI archive, so "
                f"{HUB_RELEASE_LOCK_PATH} still deploys {existing.tag}.\n"
                "   The promote workflow fails closed while the two disagree: bump to a "
                f"release tag, or delete {HUB_RELEASE_LOCK_PATH} to promote dbt only."
            )
        return
    lock = HubReleaseLock(tag=ref.strip(), hub_sha=sha, archive_sha256=digest)
    (root / HUB_RELEASE_LOCK_PATH).write_text(render_hub_release_lock(lock), encoding="utf-8")
    print(f"✅ Wrote {HUB_RELEASE_LOCK_PATH}: {lock.tag}, archive SHA-256 {digest}")
    print("   Commit it with packages.yml; the promote workflow deploys this release.")
