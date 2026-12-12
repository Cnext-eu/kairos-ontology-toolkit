# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""One YAML loader for hot paths: libyaml's C loader when available (#943, #968, #1221).

``yaml.safe_load`` is the pure-Python implementation. On a real hub a 0.99 MB ledger took
0.88 s with it and 0.09 s with ``CSafeLoader``, for the same value, and ``compile --all``
spent 47% of its time in it. Both loaders are safe loaders; the C one is chosen only
when PyYAML was built with libyaml.

The loader is driven directly rather than through ``yaml.load(stream, Loader=...)``: that
call shape is what security scanners flag, and an automated fix once rewrote it to
``yaml.safe_load``, silently dropping the C loader (#1221).
``tests/test_yaml_io.py`` pins both the loader class and that it stays a safe loader.
"""

from __future__ import annotations

from typing import IO, Any

import yaml

#: ``CSafeLoader`` when PyYAML was built with libyaml, else the pure-Python ``SafeLoader``.
#: Both resolve only the standard YAML tags; neither constructs arbitrary Python objects.
SAFE_LOADER: type = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def safe_load(stream: str | bytes | IO[str] | IO[bytes]) -> Any:
    """``yaml.safe_load``, using the C safe loader when PyYAML has it."""
    loader = SAFE_LOADER(stream)
    try:
        return loader.get_single_data()
    finally:
        loader.dispose()
