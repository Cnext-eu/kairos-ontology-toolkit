# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Deterministic hub release archives (#1244)."""

from __future__ import annotations

import hashlib
import os
import time
import zipfile
from io import BytesIO
from pathlib import Path

import pytest

from kairos_ontology.core.release_archive import (
    FIXED_ZIP_DATETIME,
    deterministic_zip,
    tree_members,
    write_tree_archive,
)


def _tree(root: Path) -> Path:
    (root / "models" / "silver").mkdir(parents=True)
    (root / "dbt_project.yml").write_bytes(b"name: kairos\n")
    (root / "models" / "silver" / "customer.sql").write_bytes(b"select 1\n")
    return root


def test_same_files_give_the_same_bytes_whatever_their_mtimes(tmp_path):
    first = _tree(tmp_path / "a")
    second = _tree(tmp_path / "b")
    later = time.time() + 3600
    for path in second.rglob("*"):
        os.utime(path, (later, later))

    assert write_tree_archive(first, tmp_path / "a.zip") == write_tree_archive(
        second, tmp_path / "b.zip"
    )
    assert (tmp_path / "a.zip").read_bytes() == (tmp_path / "b.zip").read_bytes()


def test_archive_members_are_sorted_files_with_a_fixed_timestamp(tmp_path):
    root = _tree(tmp_path / "dbt")
    data = deterministic_zip(tree_members(root))

    with zipfile.ZipFile(BytesIO(data)) as archive:
        infos = archive.infolist()
        assert [info.filename for info in infos] == [
            "dbt_project.yml",
            "models/silver/customer.sql",
        ]
        assert {info.date_time for info in infos} == {FIXED_ZIP_DATETIME}
        assert archive.read("models/silver/customer.sql") == b"select 1\n"


def test_sidecar_holds_the_digest_in_sha256sum_layout(tmp_path):
    root = _tree(tmp_path / "dbt")
    output = tmp_path / "out" / "dbt-artifacts.zip"

    digest = write_tree_archive(root, output)

    assert digest == hashlib.sha256(output.read_bytes()).hexdigest()
    sidecar = output.with_name("dbt-artifacts.zip.sha256")
    assert sidecar.read_text(encoding="utf-8") == f"{digest}  dbt-artifacts.zip\n"


def test_text_and_bytes_members_pack_identically():
    assert deterministic_zip({"a.txt": "é\n"}) == deterministic_zip({"a.txt": "é\n".encode()})


def test_empty_tree_writes_nothing(tmp_path):
    root = tmp_path / "dbt"
    (root / "models").mkdir(parents=True)
    output = tmp_path / "dbt-artifacts.zip"

    assert write_tree_archive(root, output) is None
    assert not output.exists()
    assert not output.with_name("dbt-artifacts.zip.sha256").exists()


def test_missing_root_is_refused(tmp_path):
    with pytest.raises(ValueError, match="not a directory"):
        tree_members(tmp_path / "absent")


def test_symlink_is_refused(tmp_path):
    root = _tree(tmp_path / "dbt")
    outside = tmp_path / "secret.txt"
    outside.write_text("x", encoding="utf-8")
    try:
        (root / "models" / "link.sql").symlink_to(outside)
    except OSError:
        pytest.skip("this platform cannot create symlinks without privileges")

    with pytest.raises(ValueError, match="symlink: models/link.sql"):
        tree_members(root)
