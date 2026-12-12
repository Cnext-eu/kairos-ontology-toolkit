# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""``core.yaml_io.safe_load`` stays fast and stays safe (#968, #1221).

An automated security fix once replaced the C loader with ``yaml.safe_load``, silently
making every ``compile --all`` several times slower in YAML parsing. These tests make that
kind of rewrite fail loudly instead.
"""

from __future__ import annotations

import io

import pytest
import yaml

from kairos_ontology.core import yaml_io


@pytest.mark.skipif(not yaml.__with_libyaml__, reason="PyYAML built without libyaml")
def test_uses_libyaml_c_loader_when_available():
    assert yaml_io.SAFE_LOADER is yaml.CSafeLoader


def test_loader_is_a_safe_loader():
    assert yaml_io.SAFE_LOADER in {getattr(yaml, "CSafeLoader", None), yaml.SafeLoader}


def test_safe_load_routes_through_safe_loader(monkeypatch):
    calls: list[object] = []
    real = yaml_io.SAFE_LOADER

    def spy(stream):
        calls.append(stream)
        return real(stream)

    monkeypatch.setattr(yaml_io, "SAFE_LOADER", spy)
    assert yaml_io.safe_load("a: 1") == {"a": 1}
    assert calls == ["a: 1"]


@pytest.mark.parametrize(
    "text",
    [
        "a: 1\nb: [x, 2, true, null]\nc: {d: 1.5}\n",
        "- 2026-12-11\n- '010'\n- 0x1F\n- ~\n",
        "anchor: &x {k: v}\nalias: *x\n",
        "",
    ],
)
def test_matches_pure_python_safe_load(text):
    assert yaml_io.safe_load(text) == yaml.safe_load(text)


def test_accepts_bytes_and_streams():
    assert yaml_io.safe_load(b"k: v") == {"k": "v"}
    assert yaml_io.safe_load(io.StringIO("k: v")) == {"k": "v"}


def test_rejects_python_object_tags():
    with pytest.raises(yaml.constructor.ConstructorError):
        yaml_io.safe_load("!!python/object/apply:os.system ['echo pwned']")


def test_malformed_yaml_raises_yaml_error():
    with pytest.raises(yaml.YAMLError):
        yaml_io.safe_load("a: [1, 2")
