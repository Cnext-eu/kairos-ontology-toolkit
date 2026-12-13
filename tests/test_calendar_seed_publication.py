# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""A holiday seed only the calendar reads is published with the plan (DD-268 §6).

``dim_date`` renders ``ref('<seed>')`` for ``holidaySource "seed:<name>"``. Seeds reached the
generated project only through a binding's ``ref()`` closure, so a calendar-only seed was left
behind and the generated project failed ``dbt parse``.
"""

from __future__ import annotations

from pathlib import Path

from kairos_ontology.core.compiler.kernel import (
    _calendar_seed_dependencies,
    _calendar_seed_files,
    _calendar_seed_names,
    build_compile_plan,
    resolve_scope,
)
from kairos_ontology.core.compiler.scope import BuildScope, ProvenanceInput

_SCENARIO = Path(__file__).parent / "scenarios" / "semantic-model-hub"


def _hub(tmp_path: Path, holiday_source: str = "seed:be_holidays") -> Path:
    extension = tmp_path / "model/extensions/billing-gold-ext.ttl"
    extension.parent.mkdir(parents=True)
    extension.write_text(
        "@prefix kairos-ext: <https://kairos.cnext.eu/ext#> .\n"
        f'<urn:calendar> kairos-ext:holidaySource "{holiday_source}" .\n',
        encoding="utf-8",
    )
    seeds = tmp_path / "integration/transforms/dbt/seeds/hub-lists"
    seeds.mkdir(parents=True)
    (seeds / "be_holidays.csv").write_text("holiday_date,calendar_code\n", encoding="utf-8")
    (seeds / "be_holidays.yml").write_text("version: 2\n", encoding="utf-8")
    (seeds / "unrelated.csv").write_text("code\nX\n", encoding="utf-8")
    return tmp_path


def _scope(hub: Path, files: list[Path]) -> BuildScope:
    return BuildScope(
        domain="billing",
        hub_root=str(hub),
        api_version="kairos.eu/v5",
        adapter="fabric",
        namespace="https://example.test/",
        toolkit_version="0",
        inputs=tuple(
            ProvenanceInput(path.relative_to(hub).as_posix(), path.read_text(encoding="utf-8"))
            for path in files
        ),
    )


def test_the_seed_name_is_read_from_the_extension(tmp_path):
    hub = _hub(tmp_path)
    assert _calendar_seed_names(hub / "model/extensions/billing-gold-ext.ttl") == ("be_holidays",)


def test_the_seed_and_its_properties_are_planned(tmp_path):
    hub = _hub(tmp_path)
    files = _calendar_seed_files(hub, hub / "model/extensions/billing-gold-ext.ttl")
    planned = _calendar_seed_dependencies(_scope(hub, files), ())
    assert [(item.path, item.kind, item.model_name) for item in planned] == [
        ("seeds/hub-lists/be_holidays.csv", "seed", "be_holidays"),
        ("seeds/hub-lists/be_holidays.yml", "seed_properties", ""),
    ]
    # A seed a binding's closure already publishes keeps that one entry.
    assert _calendar_seed_dependencies(_scope(hub, files), planned) == planned


def test_no_seed_source_plans_nothing(tmp_path):
    hub = _hub(tmp_path, holiday_source="none-approved")
    extension = hub / "model/extensions/billing-gold-ext.ttl"
    assert _calendar_seed_names(extension) == ()
    assert _calendar_seed_files(hub, extension) == []
    assert _calendar_seed_dependencies(_scope(hub, []), ()) == ()


def test_a_malformed_or_broken_extension_plans_nothing(tmp_path):
    hub = _hub(tmp_path, holiday_source="seed:Not A Seed")
    extension = hub / "model/extensions/billing-gold-ext.ttl"
    assert _calendar_seed_names(extension) == ()
    extension.write_text("this is not turtle", encoding="utf-8")
    assert _calendar_seed_names(extension) == ()
    assert _calendar_seed_names(hub / "model/extensions/missing-gold-ext.ttl") == ()


def test_a_missing_seed_is_skipped_here(tmp_path):
    """The compile reports a missing seed (calendar.missing-holiday-seed); not this step."""
    hub = _hub(tmp_path, holiday_source="seed:absent")
    assert _calendar_seed_files(hub, hub / "model/extensions/billing-gold-ext.ttl") == []


def test_the_scenario_plan_publishes_and_hashes_its_holiday_seed():
    seed = "integration/transforms/dbt/seeds/reference/public_holidays.csv"
    scope, _ = resolve_scope(_SCENARIO, "billing")
    assert seed in {item.name for item in scope.inputs}
    plan = build_compile_plan(_SCENARIO, "billing")
    assert ("seeds/reference/public_holidays.csv", "seed") in {
        (item.path, item.kind) for item in plan.dbt_dependencies
    }
