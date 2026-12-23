# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Deterministic zip archives for hub release assets (#1244).

A release asset is evidence only when the same input always gives the same bytes. ``zip -r``
stamps every member with its file's modification time, and a checkout sets that to "now", so
``dbt-artifacts.zip`` changed SHA-256 on every run even when the tracked files had not. That made
a re-run's archive impossible to compare with the one already attached.

Members here are written in sorted order with a fixed timestamp and fixed permissions, so the
archive depends on member paths and contents only. ``gold_release_package`` packs the Power BI
archive through the same function.
"""

from __future__ import annotations

import hashlib
import zipfile
from collections.abc import Mapping
from io import BytesIO
from pathlib import Path

#: The earliest timestamp a zip member can carry. Any fixed value works; this one says
#: plainly that it is not a real modification time.
FIXED_ZIP_DATETIME = (1980, 1, 1, 0, 0, 0)


def deterministic_zip(members: Mapping[str, str | bytes]) -> bytes:
    """Return zip bytes for *members* (archive path -> content), independent of call order.

    Text is encoded as UTF-8, which is what ``ZipFile.writestr`` does with a ``str``, so a
    caller passing text gets the same bytes it got from ``writestr`` directly.
    """
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(members):
            info = zipfile.ZipInfo(path, date_time=FIXED_ZIP_DATETIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, members[path])
    return buffer.getvalue()


def tree_members(root: Path) -> dict[str, bytes]:
    """Read every regular file under *root*, keyed by its POSIX path relative to *root*.

    Refuses a symlink anywhere in the tree: following one would package bytes from outside
    the reviewed output, and storing it would ship a link a consumer may resolve anywhere.
    Directories are not members; extraction recreates them from the file paths.
    """
    if not root.is_dir():
        raise ValueError(f"{root} is not a directory")
    members: dict[str, bytes] = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"refusing to package a symlink: {path.relative_to(root).as_posix()}")
        if path.is_file():
            members[path.relative_to(root).as_posix()] = path.read_bytes()
    return members


def write_tree_archive(root: Path, output: Path) -> str | None:
    """Zip the files under *root* into *output* plus an ``<output>.sha256`` sidecar.

    Returns the archive's SHA-256, or ``None`` without writing anything when *root* holds no
    file, so a caller never attaches an empty archive.
    """
    members = tree_members(root)
    if not members:
        return None
    return write_members_archive(members, output)


def write_members_archive(members: Mapping[str, str | bytes], output: Path) -> str:
    """Zip *members* into *output* plus an ``<output>.sha256`` sidecar; return the SHA-256.

    The sidecar has the ``sha256sum`` layout (``<digest>  <name>``) that
    ``sha256sum --check`` reads.
    """
    data = deterministic_zip(members)
    digest = hashlib.sha256(data).hexdigest()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(data)
    output.with_name(f"{output.name}.sha256").write_text(
        f"{digest}  {output.name}\n", encoding="utf-8"
    )
    return digest
