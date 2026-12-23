# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Tests for init-dataplatform CLI command and dataplatform scaffold."""

import json
import os
import subprocess

import re

import pytest
from click.testing import CliRunner

from kairos_ontology.core.adapters import DBT_CORE_REQUIREMENT, dbt_adapter_requirement

from kairos_ontology.cli.main import cli
from kairos_ontology.cli.setup import _activate_profile_platform


@pytest.fixture(scope="module")
def mock_hub(tmp_path_factory):
    """Create a mock ontology-hub directory structure (module-scoped)."""
    tmp_path = tmp_path_factory.mktemp("hub")
    hub = tmp_path / "ontology-hub"
    hub.mkdir()
    (hub / "model" / "ontologies").mkdir(parents=True)
    (hub / "model" / "extensions").mkdir(parents=True)
    (hub / "model" / "mappings").mkdir(parents=True)
    (hub / "integration" / "sources" / "adminpulse").mkdir(parents=True)

    # Create a vocabulary TTL with table definitions
    vocab = hub / "integration" / "sources" / "adminpulse" / "adminpulse.vocabulary.ttl"
    vocab.write_text(
        "@prefix ap: <https://kairos.cnext.eu/source/adminpulse#> .\n"
        "@prefix kairos-bronze: <https://kairos.cnext.eu/bronze#> .\n"
        "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
        'ap:adminpulse a kairos-bronze:SourceSystem ; rdfs:label "adminpulse" .\n'
        "ap:tblClient a kairos-bronze:SourceTable ;\n"
        "    kairos-bronze:sourceSystem ap:adminpulse ;\n"
        '    kairos-bronze:tableName "tblClient" ;\n'
        '    rdfs:label "tblClient" .\n'
        "ap:tblInvoice a kairos-bronze:SourceTable ;\n"
        "    kairos-bronze:sourceSystem ap:adminpulse ;\n"
        '    kairos-bronze:tableName "tblInvoice" ;\n'
        '    rdfs:label "tblInvoice" .\n',
        encoding="utf-8",
    )

    # Create VERSION.json
    (tmp_path / "VERSION.json").write_text(
        json.dumps({"version": "1.2.0", "toolkit_version": "3.8.0"}),
        encoding="utf-8",
    )

    # Initialize git repo
    subprocess.run(["git", "init"], cwd=tmp_path, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=tmp_path, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init", "--allow-empty"],
        cwd=tmp_path,
        capture_output=True,
    )
    subprocess.run(
        ["git", "remote", "add", "origin", "https://github.com/TestOrg/test-ontology-hub.git"],
        cwd=tmp_path,
        capture_output=True,
    )

    return tmp_path


@pytest.fixture(scope="module")
def dataplatform_output(mock_hub):
    """Run init-dataplatform once and return the output directory (module-scoped)."""
    runner = CliRunner()
    dp_dir = mock_hub / "test-dataplatform"

    old_cwd = os.getcwd()
    try:
        os.chdir(mock_hub)
        result = runner.invoke(
            cli,
            [
                "init-dataplatform",
                "test-dataplatform",
                "--path",
                str(mock_hub),
            ],
        )
    finally:
        os.chdir(old_cwd)

    assert result.exit_code == 0, result.output
    return dp_dir


class TestActivateProfilePlatform:
    """Unit tests for the marker-driven profiles.yml.example toggle helper."""

    TEMPLATE = (
        "{PROJECT_NAME}:\n"
        "  target: dev\n"
        "  outputs:\n"
        "\n"
        "# --- PLATFORM: alpha ---\n"
        "    # Alpha docs\n"
        "    # @config\n"
        "    dev:\n"
        "      type: alpha\n"
        "      value: 1\n"
        "    # @endconfig\n"
        "      # always a comment\n"
        "# --- END PLATFORM ---\n"
        "\n"
        "# --- PLATFORM: beta ---\n"
        "    # Beta docs\n"
        "    # @config\n"
        "    # dev:\n"
        "    #   type: beta\n"
        "    #   value: 2\n"
        "    # @endconfig\n"
        "# --- END PLATFORM ---\n"
    )

    def test_activates_requested_platform_only(self):
        out = _activate_profile_platform(self.TEMPLATE, "beta")
        assert "\n      type: beta\n" in out
        assert "\n      type: alpha" not in out
        assert "#   type: alpha" in out
        assert "#   type: beta" not in out

    def test_leaves_non_config_comment_untouched_when_active(self):
        out = _activate_profile_platform(self.TEMPLATE, "alpha")
        assert "type: alpha" in out
        assert "# always a comment" in out

    def test_strips_marker_lines(self):
        out = _activate_profile_platform(self.TEMPLATE, "alpha")
        assert "@config" not in out
        assert "@endconfig" not in out
        assert "PLATFORM:" not in out

    def test_only_one_active_block(self):
        import re

        out = _activate_profile_platform(self.TEMPLATE, "beta")
        active_types = [m.group(1) for m in re.finditer(r"^\s*type:\s*(\S+)", out, re.MULTILINE)]
        assert active_types == ["beta"]


def _run_in_hub(runner, mock_hub, args):
    """Run CLI command with cwd set to the mock hub directory."""
    old_cwd = os.getcwd()
    try:
        os.chdir(mock_hub)
        return runner.invoke(cli, args)
    finally:
        os.chdir(old_cwd)


class TestInitDataplatform:
    def test_creates_dbt_project(self, dataplatform_output):
        dp_dir = dataplatform_output
        assert dp_dir.exists()
        assert (dp_dir / "dbt_project.yml").exists()
        assert (dp_dir / "packages.yml").exists()
        assert (dp_dir / "pyproject.toml").exists()
        assert (dp_dir / "README.md").exists()
        assert (dp_dir / "CICD.md").exists()
        assert (dp_dir / "CONTRIBUTING.md").exists()

    def test_creates_downstream_only_models_dir_not_custom(self, dataplatform_output):
        dp_dir = dataplatform_output
        assert (dp_dir / "models" / "downstream_only").is_dir()
        assert not (dp_dir / "models" / "custom").exists()

    def test_cicd_guide_is_managed_and_describes_exact_sha_promotion(
        self, dataplatform_output
    ):
        cicd = (dataplatform_output / "CICD.md").read_text(encoding="utf-8")
        assert "kairos-ontology-toolkit:managed" in cicd
        assert "full 40-character hub commit SHA" in cicd
        # DD-256: one promote.yml run carries the same commit through each environment.
        assert "promote.yml" in cicd
        assert "uat:  waits for approval -> dbt build + deploy, same S" in cicd
        assert "### Add an environment" in cicd
        assert "forward-port" in cicd
        assert "kairos-ontology update --upgrade" in cicd
        assert "powerbi-semantic-model.zip" in cicd
        assert "both `SemanticModel` and `Report`" in cicd
        assert "downstream deployment is read-only" in cicd

    def test_cicd_guide_distinguishes_pr_default_from_opt_in_build(self, dataplatform_output):
        """CICD.md prose must match pr-validate.yml: parse/compile default, build opt-in.

        DD-206 group C, task 3: the scaffolded PR workflow's default is schema-level
        only (no warehouse credentials); a full `dbt build` is documented as an
        additional opt-in step that needs its own credential-isolated `ci` target.
        """
        cicd = (dataplatform_output / "CICD.md").read_text(encoding="utf-8")
        assert "pr-validate.yml" in cicd
        assert "no warehouse credentials required" in cicd
        assert "uv run dbt parse --profiles-dir .dbt --target ci" in cicd
        assert "uv run dbt compile --profiles-dir .dbt --target ci" in cicd
        assert "validate-source-bindings" in cicd
        assert "Opt-in: full" in cicd
        assert "uv run dbt build --profiles-dir .dbt --target ci" in cicd
        assert "credential-isolated" in cicd
        # The old unconditional framing ("full build is the default") must be gone.
        assert "full build\nis the default" not in cicd
        assert "The full build is the default" not in cicd

    def test_contributing_guide_is_managed_and_describes_branch_prefixes(
        self, dataplatform_output
    ):
        contributing = (dataplatform_output / "CONTRIBUTING.md").read_text(encoding="utf-8")
        assert "kairos-ontology-toolkit:managed" in contributing
        assert "bump/hub-" in contributing
        assert "hotfix/" in contributing
        assert "kairos-ontology update --upgrade" in contributing

    def test_packages_yml_has_hub_reference(self, dataplatform_output):
        packages = (dataplatform_output / "packages.yml").read_text(encoding="utf-8")
        assert "TestOrg" in packages or "test-ontology-hub" in packages

    def test_sources_yml_populated_from_vocabulary(self, dataplatform_output):
        sources = (dataplatform_output / "models" / "_sources.yml").read_text(encoding="utf-8")
        assert "adminpulse" in sources
        assert "tblClient" in sources
        assert "tblInvoice" in sources

    def test_extraction_macro_copied(self, dataplatform_output):
        macro = dataplatform_output / "macros" / "extract_source_schema.sql"
        assert macro.exists()
        content = macro.read_text(encoding="utf-8")
        assert "extract_source_schema" in content

    def test_generate_schema_name_macro_copied(self, dataplatform_output):
        macro = dataplatform_output / "macros" / "generate_schema_name.sql"
        assert macro.exists()
        content = macro.read_text(encoding="utf-8")
        assert "generate_schema_name" in content

    def test_pyproject_has_toolkit_dependency(self, dataplatform_output):
        pyproject = (dataplatform_output / "pyproject.toml").read_text(encoding="utf-8")
        assert "kairos-ontology-toolkit" in pyproject

    def test_pyproject_pins_toolkit_the_same_way_as_the_hub(self, dataplatform_output):
        """Aligned with the hub's mechanism (#20): a wheel-URL pin + [tool.kairos]
        channel, not an unpinned [tool.uv.sources] git dependency `update --upgrade`
        can't resolve or rewrite."""
        pyproject = (dataplatform_output / "pyproject.toml").read_text(encoding="utf-8")
        assert (
            "kairos-ontology-toolkit @ https://github.com/Cnext-eu/"
            "kairos-ontology-toolkit/releases/download/" in pyproject
        )
        assert "[tool.kairos]" in pyproject
        assert "channel = " in pyproject
        assert "[tool.uv.sources]" not in pyproject

    def test_version_pinned_from_hub(self, dataplatform_output):
        packages = (dataplatform_output / "packages.yml").read_text(encoding="utf-8")
        assert "v1.2.0" in packages

    def test_gitignore_created(self, dataplatform_output):
        gitignore = (dataplatform_output / ".gitignore").read_text(encoding="utf-8")
        assert "target/" in gitignore
        assert "dbt_packages/" in gitignore

    def test_copilot_instructions_created(self, dataplatform_output):
        ci = dataplatform_output / ".github" / "copilot-instructions.md"
        assert ci.exists()
        content = ci.read_text(encoding="utf-8")
        assert "Kairos Dataplatform" in content
        assert "kairos-ontology-toolkit" in content
        assert "AGENTS.md" in content

    def test_agents_md_created(self, dataplatform_output):
        """DD-246: the dataplatform's agent instructions are the managed block of AGENTS.md."""
        agents = (dataplatform_output / "AGENTS.md").read_text(encoding="utf-8")
        assert agents.startswith("<!-- kairos-ontology-toolkit:managed-begin v")
        assert "# Kairos Dataplatform — Agent instructions" in agents
        assert "<!-- kairos-ontology-toolkit:managed-end -->" in agents
        assert "## Repository notes" in agents

    def test_skills_subset_created(self, dataplatform_output):
        skills_dir = dataplatform_output / ".claude" / "skills"
        assert skills_dir.exists()

        # Driven off the registry, not a copy of it: a hardcoded list silently
        # disagrees with the shipped set the moment the subset changes (DD-219).
        from kairos_ontology.cli.shared import _DATAPLATFORM_SKILLS

        for skill in _DATAPLATFORM_SKILLS:
            skill_file = skills_dir / skill / "SKILL.md"
            assert skill_file.exists(), f"Missing skill: {skill}"
            content = skill_file.read_text(encoding="utf-8")
            assert "kairos-ontology-toolkit" in content

        # The whole folder, not SKILL.md alone: a file SKILL.md links to must exist (#1102).
        from kairos_ontology.cli.shared import _SCAFFOLD_DIR

        for skill in _DATAPLATFORM_SKILLS:
            shipped = {p.name for p in (_SCAFFOLD_DIR / "skills" / skill).iterdir() if p.is_file()}
            installed = {p.name for p in (skills_dir / skill).iterdir() if p.is_file()}
            assert installed == shipped, skill

        # Cnext-internal, deliberately not shipped (DD-219): SC-merge-pr documents this
        # repository's own release process, SC-document drives a Cnext Outline workspace.
        for excluded in ("SC-merge-pr", "SC-document", "kairos-toolkit-dogfood"):
            assert not (skills_dir / excluded).exists(), excluded

        # Should NOT have ontology-hub-specific skills
        assert not (skills_dir / "kairos-design-domain").exists()
        assert not (skills_dir / "kairos-execute-project").exists()

    def test_promote_workflow_created(self, dataplatform_output):
        """DD-256: the managed promotion workflow ships with every dataplatform."""
        promote = dataplatform_output / ".github" / "workflows" / "promote.yml"
        content = promote.read_text(encoding="utf-8")
        assert "uses: ./.github/workflows/deploy-powerbi-semantic-model.yml" in content
        assert "kairos-ontology-toolkit" in content.splitlines()[0]

    def test_fabric_deploy_workflow_created(self, dataplatform_output):
        wf = dataplatform_output / ".github" / "workflows" / "deploy-powerbi-semantic-model.yml"
        assert wf.exists()
        content = wf.read_text(encoding="utf-8")
        assert "powerbi-semantic-model.zip" in content
        assert "fabric-cicd" in content
        # DD-206 #12 item 10: normalization moved into hub Gold emission; the
        # dataplatform side no longer scaffolds or invokes a mutating helper script.
        assert "package_fabric_semantic_model.py" not in content
        assert "TestOrg" in content
        assert "test-ontology-hub" in content
        # DD-256: the release comes from the reviewed hub-release.lock, not a typed default.
        assert "kairos-ontology hub-release" in content

    def test_fabric_deploy_workflow_verifies_hub_sha_and_archive_checksum(
        self, dataplatform_output
    ):
        """DD-206 §8 dataplatform responsibility items 1-3: accept and verify the
        expected hub SHA and archive SHA-256 before extraction, fail closed on either
        mismatch.
        """
        wf = dataplatform_output / ".github" / "workflows" / "deploy-powerbi-semantic-model.yml"
        content = wf.read_text(encoding="utf-8")

        assert "expected_hub_sha" in content
        assert "expected_archive_sha256" in content
        assert "sha256sum powerbi-semantic-model.zip" in content
        # Both verification steps run, and fail closed, before extraction.
        verify_hub_sha = content.index("expected_hub_sha")
        verify_checksum = content.index("Verify archive SHA-256")
        unpack = content.index("Unpack semantic model package")
        assert verify_hub_sha < unpack
        assert verify_checksum < unpack
        assert content.count("exit 1") >= 2

    def test_fabric_deploy_workflow_gates_on_dbt_build_success(self, dataplatform_output):
        """DD-206 §12 item 9 / §8 dataplatform responsibility item 7: deploy only
        after the target environment's dbt build already succeeded. GitHub Actions has
        no native cross-workflow `needs:` for two independently workflow_dispatch
        -triggered workflows, so this is a verified, documented manual-ordering input
        rather than a silent precondition.
        """
        wf = dataplatform_output / ".github" / "workflows" / "deploy-powerbi-semantic-model.yml"
        content = wf.read_text(encoding="utf-8")

        assert "dbt_build_run_id" in content
        assert "gh run view" in content
        dbt_gate = content.index("Verify target environment's dbt build already succeeded")
        download = content.index("Download semantic model package")
        assert dbt_gate < download

    def test_fabric_deploy_workflow_deploys_both_item_types(self, dataplatform_output):
        """DD-206 §8 dataplatform responsibility item 6: deploy both SemanticModel and
        Report item types, not SemanticModel alone.
        """
        wf = dataplatform_output / ".github" / "workflows" / "deploy-powerbi-semantic-model.yml"
        content = wf.read_text(encoding="utf-8")

        assert '"SemanticModel", "Report"' in content

    def test_fabric_deploy_workflow_fails_fast_without_hub_repo_token(self, dataplatform_output):
        """#760: the default GITHUB_TOKEN is scoped to this repository, so falling back to
        it for the cross-repo `gh` calls only moved the failure to a confusing "release not
        found" later. The workflow now names the missing secret up front and never falls
        back.
        """
        wf = dataplatform_output / ".github" / "workflows" / "deploy-powerbi-semantic-model.yml"
        content = wf.read_text(encoding="utf-8")

        assert "|| github.token" not in content
        assert "::error::No hub repository token" in content
        assert "HUB_REPO_TOKEN secret with Contents:read" in content
        preflight = content.index("Verify a hub repository token is configured")
        first_hub_call = content.index("Verify hub release tag resolves")
        assert preflight < first_hub_call
        # Only the hub-facing steps use the hub token -- a GitHub App's when one is set up
        # (DD-256), else the secret; the same-repo run check keeps github.token.
        assert (
            content.count(
                "GH_TOKEN: ${{ steps.hub_app.outputs.token || secrets.HUB_REPO_TOKEN }}"
            )
            == 2
        )
        assert "GH_TOKEN: ${{ github.token }}" in content

    @pytest.mark.parametrize(
        "workflow", ("deploy-powerbi-semantic-model.yml", "pr-validate.yml")
    )
    def test_every_uv_run_follows_uv_setup_and_locked_sync(self, dataplatform_output, workflow):
        """#983: the deploy workflow's connection-override step called `uv run` in a job
        that never installed uv nor synced the locked environment, so the deploy failed
        before publishing. Every `uv run` must come after both steps.
        """
        wf = dataplatform_output / ".github" / "workflows" / workflow
        lines = wf.read_text(encoding="utf-8").splitlines()
        executable = [
            (i, line) for i, line in enumerate(lines) if not line.lstrip().startswith("#")
        ]
        setup = next(i for i, line in executable if "astral-sh/setup-uv@" in line)
        sync = next(i for i, line in executable if "uv sync --locked" in line)
        uv_runs = [i for i, line in executable if "uv run" in line]
        assert uv_runs, f"{workflow} no longer runs anything through uv"
        assert setup < sync < min(uv_runs)

    # --- DD-238 / #982: advisory post-deploy Best Practice Analyzer ----------------

    def test_the_bpa_notebook_is_scaffolded_with_the_toolkit_pin(self, dataplatform_output):
        from kairos_ontology.core.projections.dbt.bpa_notebook import (
            NOTEBOOK_DISPLAY_NAME,
            SEMANTIC_LINK_LABS_PIN,
        )

        notebook = dataplatform_output / "fabric" / "KairosModelBpa.Notebook"
        content = (notebook / "notebook-content.py").read_text(encoding="utf-8")
        assert content.startswith("# Fabric notebook source")
        assert f"%pip install semantic-link-labs=={SEMANTIC_LINK_LABS_PIN}" in content
        assert "# PARAMETERS CELL" in content
        platform = json.loads((notebook / ".platform").read_text(encoding="utf-8"))
        assert platform["metadata"] == {"type": "Notebook", "displayName": NOTEBOOK_DISPLAY_NAME}

    def test_the_bpa_notebook_is_read_only_over_the_model(self, dataplatform_output):
        """DD-206: the advisory run never writes the deployed model."""
        content = (
            dataplatform_output / "fabric" / "KairosModelBpa.Notebook" / "notebook-content.py"
        ).read_text(encoding="utf-8")
        assert "readonly=True" in content
        assert "readonly=False" not in content
        assert "run_model_bpa(" in content
        assert "check_fallback_reason(" in content
        assert "get_direct_lake_guardrails(" in content

    def test_the_bpa_step_runs_after_publish_and_never_blocks(self, dataplatform_output):
        wf = dataplatform_output / ".github" / "workflows" / "deploy-powerbi-semantic-model.yml"
        content = wf.read_text(encoding="utf-8")
        publish = content.index("Publish semantic model and report to Fabric workspace")
        advisory = content.index("Advisory Best Practice Analyzer run (non-blocking)")
        assert publish < advisory
        step = content[advisory:]
        assert "continue-on-error: true" in step
        assert "if: ${{ steps.release.outputs.deploy == 'true' && inputs.run_bpa_advisory }}" in step
        assert "run_bpa_advisory:" in content
        # Every path out of the script is exit 0: absent notebook, no capacity, and the end.
        assert step.count("sys.exit(0)") >= 3
        assert "sys.exit(1)" not in step
        # Skips cleanly without capacity (no XMLA endpoint for Semantic Link Labs).
        assert 'workspace.get("capacityId")' in step
        assert "jobType=RunNotebook" in step

    def test_the_bpa_step_publishes_only_the_notebook(self, dataplatform_output):
        wf = dataplatform_output / ".github" / "workflows" / "deploy-powerbi-semantic-model.yml"
        step = wf.read_text(encoding="utf-8").split("Advisory Best Practice Analyzer run")[1]
        assert 'item_type_in_scope=["Notebook"]' in step
        assert "unpublish" not in step

    def test_the_bpa_step_analyses_every_model_in_its_own_mode(self, dataplatform_output):
        """#982: a multi-product archive got BPA on its first model only, and that model
        took its storage mode from whichever TMDL anywhere in the package said directLake."""
        wf = dataplatform_output / ".github" / "workflows" / "deploy-powerbi-semantic-model.yml"
        step = wf.read_text(encoding="utf-8").split("Advisory Best Practice Analyzer run")[1]
        assert 'for platform in sorted(Path("semantic-model").rglob(' in step
        assert "next(Path(" not in step
        assert '(platform.parent / "definition").rglob("*.tmdl")' in step

    def test_the_bpa_step_allows_the_notebook_to_install_its_library(self, dataplatform_output):
        """#982: a live run failed at `%pip install`, which Fabric blocks in a job run."""
        wf = dataplatform_output / ".github" / "workflows" / "deploy-powerbi-semantic-model.yml"
        step = wf.read_text(encoding="utf-8").split("Advisory Best Practice Analyzer run")[1]
        assert '"_inlineInstallationEnabled": {"value": True, "type": "bool"}' in step
        notebook = dataplatform_output / "fabric/KairosModelBpa.Notebook/notebook-content.py"
        assert "%pip install semantic-link-labs==" in notebook.read_text(encoding="utf-8")

    def test_the_bpa_step_notes_an_unframed_direct_lake_model(self, dataplatform_output):
        _, workflow = self._deploy(dataplatform_output)
        step = next(
            item
            for item in workflow["jobs"]["deploy"]["steps"]
            if item.get("name") == "Advisory Best Practice Analyzer run (non-blocking)"
        )
        assert step["env"]["REFRESH_AFTER_PUBLISH"] == "${{ inputs.refresh_after_publish }}"
        assert "::notice::" in step["run"] and "refresh_after_publish is false" in step["run"]

    def test_every_fabric_step_reads_the_workspace_id_the_same_way(self, dataplatform_output):
        """#982: the override step read vars-then-secrets, publish/refresh/BPA read only
        secrets, so an Environment *variable* broke publish while the override passed."""
        _, workflow = self._deploy(dataplatform_output)
        sources = {
            item["name"]: item["env"]["FABRIC_WORKSPACE_ID"]
            for item in workflow["jobs"]["deploy"]["steps"]
            if "FABRIC_WORKSPACE_ID" in item.get("env", {})
        }
        raw = "${{ vars.FABRIC_WORKSPACE_ID || secrets.FABRIC_WORKSPACE_ID }}"
        # The resolver's inputs (DD-255) read the Environment's value as given...
        inputs = {"Resolve the environment from its dbt target", "Apply the environment's Gold connection"}
        assert {name for name, value in sources.items() if value == raw} == inputs
        # ...and every step that uses the workspace reads the resolved one first: publish,
        # refresh, the two authored-report steps (#1102), BPA.
        used = {name: value for name, value in sources.items() if name not in inputs}
        assert len(used) == 5, used
        assert set(used.values()) == {
            "${{ steps.resolve.outputs.models_workspace_id || vars.FABRIC_WORKSPACE_ID "
            "|| secrets.FABRIC_WORKSPACE_ID }}"
        }

    # --- DD-239: Fabric deploy per GitHub Environment, framed after publish ----------

    @staticmethod
    def _deploy(dataplatform_output):
        import yaml

        path = dataplatform_output / ".github" / "workflows" / "deploy-powerbi-semantic-model.yml"
        text = path.read_text(encoding="utf-8")
        return text, yaml.safe_load(text)

    def test_the_deploy_job_runs_in_the_target_github_environment(self, dataplatform_output):
        text, workflow = self._deploy(dataplatform_output)
        assert workflow["jobs"]["deploy"]["environment"] == "${{ inputs.target_environment }}"
        assert "environment:<target_environment>" in text  # the OIDC subject is documented

    def test_the_override_step_receives_both_ids(self, dataplatform_output):
        _, workflow = self._deploy(dataplatform_output)
        step = next(
            item
            for item in workflow["jobs"]["deploy"]["steps"]
            if item.get("name") == "Apply the environment's Gold connection"
        )
        assert set(step["env"]) >= {"FABRIC_WORKSPACE_ID", "FABRIC_ITEM_ID"}

    def test_the_environment_key_is_normalised_once_for_every_step(self, dataplatform_output):
        """#1114: fabric-cicd matches keys case-sensitively; the hub emits them lowercase.

        A step-level `TARGET_ENVIRONMENT` would shadow the normalised `$GITHUB_ENV` value
        with the raw input, so no step may set it.
        """
        _, workflow = self._deploy(dataplatform_output)
        steps = workflow["jobs"]["deploy"]["steps"]
        assert steps[0]["name"] == "Normalise the environment key"
        assert "tr '[:upper:]' '[:lower:]'" in steps[0]["run"]
        assert 'echo "TARGET_ENVIRONMENT=$KEY" >> "$GITHUB_ENV"' in steps[0]["run"]
        assert all("TARGET_ENVIRONMENT" not in (step.get("env") or {}) for step in steps)
        default = workflow[True]["workflow_dispatch"]["inputs"]["target_environment"]["default"]
        assert default == "dev"

    def test_a_direct_lake_model_is_framed_after_publish_and_blocks(self, dataplatform_output):
        text, workflow = self._deploy(dataplatform_output)
        names = [item.get("name", "") for item in workflow["jobs"]["deploy"]["steps"]]
        publish = names.index("Publish semantic model and report to Fabric workspace")
        refresh = names.index("Refresh the semantic model (Direct Lake)")
        assert refresh == publish + 1
        step = workflow["jobs"]["deploy"]["steps"][refresh]
        assert step["if"] == (
            "${{ steps.release.outputs.deploy == 'true' && inputs.refresh_after_publish }}"
        )
        assert "continue-on-error" not in step, "a model that cannot frame must fail the deploy"
        assert '"mode: directLake"' in step["run"], "DirectQuery models are skipped"
        assert "sys.exit(1)" in step["run"]
        assert "refresh_after_publish:" in text

    def test_fabric_cicd_is_pinned_to_the_toolkit_version(self, dataplatform_output):
        from kairos_ontology.core.projections.dbt.deploy_pins import FABRIC_CICD_PIN

        text, _ = self._deploy(dataplatform_output)
        assert f'"fabric-cicd=={FABRIC_CICD_PIN}"' in text
        assert "pip install fabric-cicd " not in text

    def test_login_allows_a_fabric_only_service_principal(self, dataplatform_output):
        _, workflow = self._deploy(dataplatform_output)
        login = next(
            item
            for item in workflow["jobs"]["deploy"]["steps"]
            if item.get("uses", "").startswith("azure/login@")
        )
        assert login["with"]["allow-no-subscriptions"] is True

    def test_kairos_cli_calls_run_in_skill_context(self, dataplatform_output):
        _, workflow = self._deploy(dataplatform_output)
        assert workflow["env"]["KAIROS_SKILL_CONTEXT"] == "1"

    def test_no_orphan_sweep_that_would_delete_the_bi_engineers_reports(self, dataplatform_output):
        """DD-239 / DD-236: reports built as separate items live in the same workspace."""
        text, _ = self._deploy(dataplatform_output)
        assert "unpublish_all_orphan_items" not in text

    def test_pr_validate_workflow_explains_private_hub_failure_mode(self, dataplatform_output):
        """#760: a public hub is legitimate (exit 0 stays), but the message must say what a
        private-hub operator will see and do."""
        wf = dataplatform_output / ".github" / "workflows" / "pr-validate.yml"
        content = wf.read_text(encoding="utf-8")

        assert "assuming a public hub package" in content
        assert "dbt deps will fail with 'Repository not found'" in content
        assert "add HUB_REPO_TOKEN (Contents:read on the hub) as a repository secret" in content

    def test_the_unread_deploy_settings_example_is_not_scaffolded(self, dataplatform_output):
        """DD-239: nothing read it; it only restated what the workflow and CICD.md own."""
        cfg = dataplatform_output / ".github" / "fabric" / "deployment-settings.json.example"
        assert not cfg.exists()

    def test_fabric_package_script_is_not_scaffolded(self, dataplatform_output):
        """DD-206 #12 item 10: the mutating packaging helper is gone from the hub
        scaffold; TMDL/PBIP normalization now happens once, in hub Gold emission.
        """
        script = dataplatform_output / "scripts" / "package_fabric_semantic_model.py"
        assert not script.exists()

    def test_pr_validate_workflow_created(self, dataplatform_output):
        """DD-206 §4 "Dataplatform pull request": schema-level default PR gate.

        Restores pinned deps, runs `dbt deps`/`parse`/`compile` against a
        placeholder `ci` target (no warehouse credentials), then validates
        physical source bindings. Deliberately NOT a full `dbt build` by
        default -- see CICD.md for the opt-in addition.
        """
        wf = dataplatform_output / ".github" / "workflows" / "pr-validate.yml"
        assert wf.exists()
        content = wf.read_text(encoding="utf-8")

        assert "pull_request" in content
        assert "branches: [main]" in content
        assert "runs-on: ubuntu-latest" in content

        assert "uv sync --locked" in content
        assert "uv run --no-sync dbt deps" in content
        assert "uv run --no-sync dbt parse --profiles-dir .dbt --target ci" in content
        assert "uv run --no-sync dbt compile --profiles-dir .dbt --target ci" in content
        assert "kairos-ontology validate-source-bindings" in content
        # Group B dependency must be documented, not silently assumed.
        assert "feature/cicd-group-b-source-binding" in content

        # Full `dbt build` must only appear as a commented-out, opt-in step.
        assert "uv run --no-sync dbt build --profiles-dir .dbt --target ci" in content
        for line in content.splitlines():
            if "dbt build" in line:
                assert line.strip().startswith("#"), (
                    f"dbt build must stay opt-in (commented out) by default: {line!r}"
                )

        # The placeholder profile step must use no real credential-shaped value.
        assert "offline.invalid" in content
        assert "target: ci" in content

    def test_pr_validate_workflow_no_warehouse_credentials_needed(self, dataplatform_output):
        """No default step may require *warehouse* credentials.

        `secrets.HUB_REPO_TOKEN` is deliberately exempt (#705): it authenticates
        `dbt deps` against a private or Enterprise-hosted hub *package repository*, not a
        warehouse, and the step no-ops when the secret is absent so a public hub is
        unaffected. Asserted by name rather than by banning the string `secrets.`, which
        would have blocked the fix for a gap that made the workflow uninstallable.
        """
        wf = dataplatform_output / ".github" / "workflows" / "pr-validate.yml"
        content = wf.read_text(encoding="utf-8")
        for token in ("DBT_FABRIC_", "DBT_DATABRICKS_"):
            assert token not in content, f"unexpected credential reference: {token}"
        secret_refs = set(re.findall(r"secrets\.([A-Z_]+)", content))
        # The GitHub App key (DD-256) is the same kind of exemption: hub package access.
        assert secret_refs <= {"HUB_REPO_TOKEN", "KAIROS_HUB_APP_PRIVATE_KEY"}, (
            f"unexpected secrets: {secret_refs}"
        )

    def test_pr_validate_workflow_does_not_run_dbt_compile(self, dataplatform_output):
        """#705: dbt-fabric resolves an Azure credential eagerly during compile.

        Measured against the shipped placeholder profile, no credential-free
        `authentication:` value lets `dbt compile` succeed, while `dbt parse` passes in
        every case. Shipping it enabled made the workflow fail on every run.
        """
        wf = dataplatform_output / ".github" / "workflows" / "pr-validate.yml"
        for line in wf.read_text(encoding="utf-8").splitlines():
            if "dbt compile" in line:
                assert line.strip().startswith("#"), f"dbt compile must stay disabled: {line!r}"

    def test_pr_validate_workflow_scopes_source_binding_validation(self, dataplatform_output):
        """Unscoped it walks every `sources:` catalog under models/, so a dataplatform's
        own Bronze catalogs each produce an `unknown` finding at severity error (#705)."""
        wf = dataplatform_output / ".github" / "workflows" / "pr-validate.yml"
        assert "--models-dir" in wf.read_text(encoding="utf-8")

    def test_pr_validate_workflow_guards_against_local_package_pins(self, dataplatform_output):
        """A `local:` packages.yml pin must fail CI, pointing at `bump-hub` instead."""
        wf = dataplatform_output / ".github" / "workflows" / "pr-validate.yml"
        content = wf.read_text(encoding="utf-8")
        assert "local:" in content
        assert "bump-hub" in content
        # The guard step must run before any dependency install/build step.
        guard_index = content.index("Guard against local")
        deps_index = content.index("Install toolkit and dbt adapter")
        assert guard_index < deps_index

    # --- DD-253 / #1102: reports this repository authors ------------------------------

    def test_authored_reports_folder_is_scaffolded(self, dataplatform_output):
        from kairos_ontology.core.authored_reports import check_authored_reports, load_manifest

        reports = dataplatform_output / "powerbi" / "reports"
        readme = (reports / "README.md").read_text(encoding="utf-8")
        assert "kairos-ontology-toolkit:managed" in readme
        assert "stage-authored-reports" in readme
        manifest = load_manifest(reports)
        assert manifest is not None and manifest.reports == ()
        assert check_authored_reports(reports) == []

    def test_cicd_guide_scopes_read_only_to_the_hub_archive(self, dataplatform_output):
        cicd = (dataplatform_output / "CICD.md").read_text(encoding="utf-8")
        assert "report JSON **of the hub archive**" in cicd
        assert "### Authored reports" in cicd
        assert "FABRIC_REPORTS_WORKSPACE_ID" in cicd

    def test_authored_reports_publish_after_framing_in_their_own_pass(self, dataplatform_output):
        _, workflow = self._deploy(dataplatform_output)
        steps = workflow["jobs"]["deploy"]["steps"]
        names = [step.get("name", "") for step in steps]
        archive = names.index("Publish semantic model and report to Fabric workspace")
        refresh = names.index("Refresh the semantic model (Direct Lake)")
        bind = names.index("Bind authored reports to this workspace's semantic models")
        publish = names.index("Publish authored reports to Fabric workspace")
        bpa = names.index("Advisory Best Practice Analyzer run (non-blocking)")
        assert archive < refresh < bind < publish < bpa

        guard = (
            "${{ steps.release.outputs.deploy == 'true' && hashFiles('powerbi/reports/**/definition.pbir') != '' }}"
        )
        for step in (steps[bind], steps[publish]):
            assert step["if"] == guard
            # Never the hub archive: it stays read-only over item content (DD-206).
            assert "semantic-model" not in step["run"]
        assert "stage-authored-reports" in steps[bind]["run"]
        assert 'item_type_in_scope=["Report"]' in steps[publish]["run"]
        assert 'Path("authored-reports")' in steps[publish]["run"]
        assert "unpublish" not in steps[publish]["run"]

    def test_pr_validate_checks_authored_reports(self, dataplatform_output):
        import yaml

        wf = dataplatform_output / ".github" / "workflows" / "pr-validate.yml"
        steps = [
            step
            for job in yaml.safe_load(wf.read_text(encoding="utf-8"))["jobs"].values()
            for step in job["steps"]
        ]
        (check,) = [s for s in steps if s.get("name") == "Check authored Power BI reports"]
        assert "check-authored-reports" in check["run"]
        assert "powerbi/reports" in check["if"]


class TestInitDataplatformEdgeCases:
    def test_pyproject_includes_dbt_adapter(self, mock_hub):
        runner = CliRunner()
        dp_dir = mock_hub / "test-dp-adapter"

        _run_in_hub(
            runner,
            mock_hub,
            [
                "init-dataplatform",
                "test-dp-adapter",
                "--path",
                str(mock_hub),
                "--platform",
                "fabric-warehouse",
            ],
        )

        pyproject = (dp_dir / "pyproject.toml").read_text(encoding="utf-8")
        # The declared requirements, shared with the hub scaffold (#789). dbt-core is
        # pinned explicitly: dbt-fabric only declares a floor, so without it the
        # dataplatform resolved a newer dbt-core than the hub that emits its models.
        assert dbt_adapter_requirement("fabric-warehouse") in pyproject
        assert f"dbt-core{DBT_CORE_REQUIREMENT}" in pyproject

    def test_pr_validate_ci_profile_matches_platform(self, mock_hub):
        """The placeholder CI profile's `type:` must track --platform, not always fabric."""
        runner = CliRunner()
        dp_dir = mock_hub / "test-dp-databricks-ci"

        result = _run_in_hub(
            runner,
            mock_hub,
            [
                "init-dataplatform",
                "test-dp-databricks-ci",
                "--path",
                str(mock_hub),
                "--platform",
                "databricks",
            ],
        )
        assert result.exit_code == 0, result.output

        wf = dp_dir / ".github" / "workflows" / "pr-validate.yml"
        content = wf.read_text(encoding="utf-8")
        assert "type: databricks" in content
        assert "type: fabric" not in content
        assert "host: offline.invalid" in content
        assert "test_dp_databricks_ci:" in content
        assert "target: ci" in content

    def test_default_name_derived_from_hub(self, mock_hub, tmp_path_factory):
        runner = CliRunner()
        output_dir = tmp_path_factory.mktemp("derived")

        result = _run_in_hub(
            runner,
            mock_hub,
            [
                "init-dataplatform",
                "--path",
                str(output_dir),
            ],
        )

        assert result.exit_code == 0, result.output
        assert (output_dir / "test-dataplatform").exists()

    def test_fails_if_dir_exists(self, mock_hub):
        dp_dir = mock_hub / "existing-dp"
        dp_dir.mkdir(exist_ok=True)

        runner = CliRunner()
        result = _run_in_hub(
            runner,
            mock_hub,
            [
                "init-dataplatform",
                "existing-dp",
                "--path",
                str(mock_hub),
            ],
        )

        assert result.exit_code != 0
        assert "already exists" in result.output


class TestCodeWorkspaceGeneration:
    """init-dataplatform offers a multi-root .code-workspace spanning hub + dataplatform (#9)."""

    def test_creates_workspace_with_both_folders(self, mock_hub):
        runner = CliRunner()
        result = _run_in_hub(
            runner,
            mock_hub,
            ["init-dataplatform", "ws-dp", "--path", str(mock_hub)],
        )
        assert result.exit_code == 0, result.output

        workspace_path = mock_hub / "ws-dp.code-workspace"
        assert workspace_path.exists()
        document = json.loads(workspace_path.read_text(encoding="utf-8"))
        folder_paths = {entry["path"] for entry in document["folders"]}
        assert mock_hub.resolve().as_posix() in folder_paths
        assert (mock_hub / "ws-dp").resolve().as_posix() in folder_paths

    def test_rerun_is_idempotent_and_preserves_user_additions(self, mock_hub):
        runner = CliRunner()
        _run_in_hub(
            runner, mock_hub, ["init-dataplatform", "ws-dp2", "--path", str(mock_hub)]
        )
        workspace_path = mock_hub / "ws-dp2.code-workspace"
        document = json.loads(workspace_path.read_text(encoding="utf-8"))
        document["folders"].append({"path": "/some/user-added/folder"})
        document["settings"]["user.custom"] = True
        workspace_path.write_text(json.dumps(document), encoding="utf-8")

        # Re-scaffolding a second, differently-named dataplatform must not touch an
        # unrelated existing workspace file for a different name.
        _run_in_hub(
            runner, mock_hub, ["init-dataplatform", "ws-dp3", "--path", str(mock_hub)]
        )

        reloaded = json.loads(workspace_path.read_text(encoding="utf-8"))
        assert {"path": "/some/user-added/folder"} in reloaded["folders"]
        assert reloaded["settings"]["user.custom"] is True


class TestProfilesExamplePlatformSelection:
    """The committed profiles.yml is pre-activated for --platform (DD-255)."""

    def _profiles_example(self, mock_hub, name, platform=None):
        runner = CliRunner()
        args = ["init-dataplatform", name, "--path", str(mock_hub)]
        if platform is not None:
            args += ["--platform", platform]
        result = _run_in_hub(runner, mock_hub, args)
        assert result.exit_code == 0, result.output
        return (mock_hub / name / "profiles.yml").read_text(encoding="utf-8")

    @staticmethod
    def _active_types(content):
        """Return the set of dbt adapter `type:` values that are NOT commented out."""
        import re

        return {
            m.group(1)
            for line in content.splitlines()
            if (m := re.match(r"^\s*type:\s*(\S+)", line))
        }

    def test_default_platform_activates_fabric_warehouse(self, mock_hub):
        """DD-215: the default is Warehouse, and Lakehouse is no longer offered at all."""
        content = self._profiles_example(mock_hub, "dp-default")
        assert self._active_types(content) == {"fabric"}
        assert '"{your-warehouse-name}"' in content
        assert "fabric-lakehouse" not in content
        assert '"{your-lakehouse-name}"' not in content

    def test_fabric_warehouse_platform_activates_warehouse_block(self, mock_hub):
        content = self._profiles_example(mock_hub, "dp-fabric-wh", platform="fabric-warehouse")
        assert self._active_types(content) == {"fabric"}
        assert '"{your-warehouse-name}"' in content
        # #761: the bare `ServicePrincipal` spelling is rejected by dbt-fabric 1.11, and
        # `ActiveDirectoryServicePrincipal` appends `Authority Id=` which the mssql-python
        # driver refuses; `environment` reads AZURE_TENANT_ID/AZURE_CLIENT_ID/
        # AZURE_CLIENT_SECRET and is the spelling that works.
        active_auth = [
            line.strip()
            for line in content.splitlines()
            if line.strip().startswith("authentication:")
        ]
        # DD-256: CI switches to `cli` (the azure/login session) through this variable;
        # unset, as locally, it renders to `environment`.
        assert active_auth == [
            "authentication: \"{{ env_var('DBT_FABRIC_AUTHENTICATION', 'environment') }}\""
        ] * 3, active_auth
        assert "authentication: ServicePrincipal" not in content
        assert "DBT_FABRIC_TENANT_ID" not in content
        assert "AZURE_TENANT_ID" in content

    def test_databricks_platform_activates_databricks_block(self, mock_hub):
        content = self._profiles_example(mock_hub, "dp-databricks", platform="databricks")
        assert self._active_types(content) == {"databricks"}
        assert '"{your-catalog}"' in content

    def test_generated_profile_is_valid_yaml_with_one_target_per_environment(self, mock_hub):
        import yaml

        content = self._profiles_example(mock_hub, "dp-yaml-check", platform="databricks")
        parsed = yaml.safe_load(content)
        [profile] = parsed.values()
        assert profile["target"] == "dev"
        assert list(profile["outputs"]) == ["dev", "uat", "prod"]
        assert {item["type"] for item in profile["outputs"].values()} == {"databricks"}

    def test_no_leftover_marker_lines(self, mock_hub):
        content = self._profiles_example(mock_hub, "dp-markers", platform="fabric-warehouse")
        assert "@config" not in content
        assert "PLATFORM:" not in content

    def test_profile_is_committed_and_names_the_environment_authority(self, mock_hub):
        content = self._profiles_example(mock_hub, "dp-guidance", platform="fabric-warehouse")
        assert "COMMIT THIS FILE" in content
        assert "resolve-environment --target uat" in content
        gitignore = (mock_hub / "dp-guidance" / ".gitignore").read_text(encoding="utf-8")
        assert "profiles.yml" not in gitignore.replace(".dbt/profiles.yml", "")
        assert ".dbt/profiles.yml" in gitignore
        assert not (mock_hub / "dp-guidance" / ".dbt" / "profiles.yml.example").exists()

    def test_the_generated_profile_resolves_once_filled_in(self, mock_hub):
        """The scaffold and the resolver agree: fill the placeholders and it resolves."""
        from kairos_ontology.core.dbt_environment import (
            EnvironmentResolutionError,
            resolve_environment,
        )

        self._profiles_example(mock_hub, "dp-resolve", platform="fabric-warehouse")
        project = mock_hub / "dp-resolve"
        with pytest.raises(EnvironmentResolutionError, match="scaffold placeholder"):
            resolve_environment(project, "uat", environ={}, offline=True)

        profile = project / "profiles.yml"
        profile.write_text(
            profile.read_text(encoding="utf-8")
            .replace("{your-uat-workspace}", "abc")
            .replace("{your-warehouse-name}", "gold_wh"),
            encoding="utf-8",
        )
        resolved = resolve_environment(project, "UAT", environ={}, offline=True)
        assert resolved.environment == "uat"
        assert resolved.target_type == "fabric"

    def test_secret_fields_use_env_var_placeholders(self, mock_hub):
        content = self._profiles_example(mock_hub, "dp-secrets", platform="fabric-warehouse")
        # #761: `authentication: environment` reads the Azure SDK variables directly, so the
        # fabric block carries no tenant/client keys at all -- it documents the variable
        # names instead. Nothing credential-shaped may appear in the file.
        for name in ("AZURE_TENANT_ID", "AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET"):
            assert name in content
        for key in ("tenant_id:", "client_id:", "client_secret:"):
            assert key not in content, key

        dbx_content = self._profiles_example(mock_hub, "dp-secrets-dbx", platform="databricks")
        assert "env_var('DBT_DATABRICKS_TOKEN')" in dbx_content


class TestUpdateDataplatform:
    """Tests for the update command in a dataplatform repo context."""

    def test_update_detects_dataplatform(self, tmp_path):
        """Update should use dataplatform map when dbt_project.yml exists."""
        runner = CliRunner()

        # Create a minimal dataplatform repo structure
        (tmp_path / "dbt_project.yml").write_text("name: test\n", encoding="utf-8")
        github_dir = tmp_path / ".github"
        github_dir.mkdir()

        old_cwd = os.getcwd()
        try:
            os.chdir(tmp_path)
            result = runner.invoke(cli, ["update"])
        finally:
            os.chdir(old_cwd)

        assert result.exit_code == 0, result.output
        # Should create copilot-instructions for dataplatform
        ci = github_dir / "copilot-instructions.md"
        assert ci.exists()
        content = ci.read_text(encoding="utf-8")
        assert "Kairos Dataplatform" in content
        cicd = tmp_path / "CICD.md"
        assert cicd.exists()
        assert "kairos-ontology-toolkit:managed" in cicd.read_text(encoding="utf-8")

    def test_update_creates_skill_subset(self, tmp_path):
        """Update in dataplatform repo should only create the skill subset."""
        runner = CliRunner()

        (tmp_path / "dbt_project.yml").write_text("name: test\n", encoding="utf-8")
        (tmp_path / ".github").mkdir()

        old_cwd = os.getcwd()
        try:
            os.chdir(tmp_path)
            result = runner.invoke(cli, ["update"])
        finally:
            os.chdir(old_cwd)

        assert result.exit_code == 0, result.output
        skills_dir = tmp_path / ".claude" / "skills"

        # Dataplatform skills present
        assert (skills_dir / "kairos-help" / "SKILL.md").exists()
        assert (skills_dir / "kairos-toolkit-ops" / "SKILL.md").exists()

        # Hub-only skills absent
        assert not (skills_dir / "kairos-design-domain").exists()
        assert not (skills_dir / "kairos-execute-project").exists()

    @staticmethod
    def _update(tmp_path, *args):
        (tmp_path / "dbt_project.yml").write_text("name: test\n", encoding="utf-8")
        (tmp_path / ".github").mkdir(exist_ok=True)
        old_cwd = os.getcwd()
        try:
            os.chdir(tmp_path)
            return CliRunner().invoke(cli, ["update", *args])
        finally:
            os.chdir(old_cwd)

    def test_update_adds_the_authored_reports_readme_but_not_a_manifest(self, tmp_path):
        """DD-253: the README is the toolkit's; reports.yml is the repository's own."""
        result = self._update(tmp_path)

        assert result.exit_code == 0, result.output
        readme = tmp_path / "powerbi" / "reports" / "README.md"
        assert "kairos-ontology-toolkit:managed" in readme.read_text(encoding="utf-8")
        assert not (tmp_path / "powerbi" / "reports" / "reports.yml").exists()

    def test_update_installs_no_hub_only_agent_files(self, tmp_path):
        """#1033: the settings deny-list, read hooks and MCP server serve a hub's ontology."""
        result = self._update(tmp_path)

        assert result.exit_code == 0, result.output
        assert not (tmp_path / ".claude" / "settings.json").exists()
        assert not (tmp_path / ".mcp.json").exists()
        assert not (tmp_path / ".vscode" / "mcp.json").exists()
        assert "MCP server registration" not in result.output

    def test_update_check_does_not_ask_for_claude_settings(self, tmp_path):
        result = self._update(tmp_path, "--check")

        assert ".claude/settings.json" not in result.output

    def test_update_leaves_hub_only_files_a_dataplatform_already_has(self, tmp_path):
        """Files an earlier `update` installed may have been extended; they are not removed."""
        settings = tmp_path / ".claude" / "settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text('{"permissions": {"deny": []}}\n', encoding="utf-8")
        mcp = tmp_path / ".mcp.json"
        mcp.write_text('{"mcpServers": {}}\n', encoding="utf-8")

        result = self._update(tmp_path)

        assert result.exit_code == 0, result.output
        assert settings.read_text(encoding="utf-8") == '{"permissions": {"deny": []}}\n'
        assert mcp.read_text(encoding="utf-8") == '{"mcpServers": {}}\n'


class TestUpdateModelsCustomMigration:
    """Tests for the idempotent models/custom/ -> models/downstream_only/ migration
    that `update` runs for existing dataplatform repos (DD-206 follow-up)."""

    @staticmethod
    def _dataplatform_repo(tmp_path):
        """Create a minimal dataplatform repo (dbt_project.yml + .github/)."""
        (tmp_path / "dbt_project.yml").write_text("name: test\n", encoding="utf-8")
        (tmp_path / ".github").mkdir()
        return tmp_path

    @staticmethod
    def _invoke_update(tmp_path, args=None):
        runner = CliRunner()
        old_cwd = os.getcwd()
        try:
            os.chdir(tmp_path)
            return runner.invoke(cli, ["update", *(args or [])])
        finally:
            os.chdir(old_cwd)

    def test_already_migrated_repo_is_noop(self, tmp_path):
        """Only models/downstream_only/ present -> nothing printed about migration."""
        self._dataplatform_repo(tmp_path)
        downstream_dir = tmp_path / "models" / "downstream_only"
        downstream_dir.mkdir(parents=True)
        (downstream_dir / ".gitkeep").write_text("", encoding="utf-8")

        result = self._invoke_update(tmp_path)

        assert result.exit_code == 0, result.output
        assert "models/custom" not in result.output
        assert "DD-206" not in result.output
        # Untouched
        assert (downstream_dir / ".gitkeep").exists()

    def test_migrates_real_user_model_file(self, tmp_path):
        """models/custom/my_model.sql, no models/downstream_only/ -> file moves over."""
        self._dataplatform_repo(tmp_path)
        custom_dir = tmp_path / "models" / "custom"
        custom_dir.mkdir(parents=True)
        (custom_dir / "my_model.sql").write_text(
            "select 1 as id\n", encoding="utf-8"
        )

        result = self._invoke_update(tmp_path)

        assert result.exit_code == 0, result.output
        assert "Migrated models/custom" in result.output
        assert "DD-206" in result.output
        assert not custom_dir.exists()
        migrated = tmp_path / "models" / "downstream_only" / "my_model.sql"
        assert migrated.exists()
        assert migrated.read_text(encoding="utf-8") == "select 1 as id\n"

    def test_conflict_when_both_directories_exist(self, tmp_path):
        """Both directories populated -> neither touched, warning printed, update still succeeds."""
        self._dataplatform_repo(tmp_path)
        custom_dir = tmp_path / "models" / "custom"
        custom_dir.mkdir(parents=True)
        (custom_dir / "old_model.sql").write_text("select 1\n", encoding="utf-8")
        downstream_dir = tmp_path / "models" / "downstream_only"
        downstream_dir.mkdir(parents=True)
        (downstream_dir / "new_model.sql").write_text("select 2\n", encoding="utf-8")

        result = self._invoke_update(tmp_path)

        assert result.exit_code == 0, result.output
        assert "Both models/custom/ and models/downstream_only/ exist" in result.output
        # Neither directory was modified
        assert (custom_dir / "old_model.sql").read_text(encoding="utf-8") == "select 1\n"
        assert (downstream_dir / "new_model.sql").read_text(encoding="utf-8") == "select 2\n"
        # The rest of `update` still ran normally (managed-file refresh happened)
        assert (tmp_path / ".github" / "copilot-instructions.md").exists()

    def test_second_update_run_is_silent(self, tmp_path):
        """Running `update` twice: the second run prints nothing about migration."""
        self._dataplatform_repo(tmp_path)
        custom_dir = tmp_path / "models" / "custom"
        custom_dir.mkdir(parents=True)
        (custom_dir / "my_model.sql").write_text("select 1\n", encoding="utf-8")

        first = self._invoke_update(tmp_path)
        assert first.exit_code == 0, first.output
        assert "Migrated models/custom" in first.output

        second = self._invoke_update(tmp_path)
        assert second.exit_code == 0, second.output
        assert "models/custom" not in second.output
        assert "DD-206" not in second.output
        # Still migrated, nothing reverted
        assert (tmp_path / "models" / "downstream_only" / "my_model.sql").exists()
        assert not custom_dir.exists()

    def test_noop_for_hub_repo(self, tmp_path):
        """No dbt_project.yml (hub repo) -> migration step never runs."""
        (tmp_path / ".github").mkdir()
        custom_dir = tmp_path / "models" / "custom"
        custom_dir.mkdir(parents=True)
        (custom_dir / "my_model.sql").write_text("select 1\n", encoding="utf-8")

        result = self._invoke_update(tmp_path)

        assert result.exit_code == 0, result.output
        assert "models/custom" not in result.output
        assert "DD-206" not in result.output
        # Left completely alone
        assert (custom_dir / "my_model.sql").exists()
        assert not (tmp_path / "models" / "downstream_only").exists()
