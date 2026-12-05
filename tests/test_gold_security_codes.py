# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""The fail-closed security policy codes (DD-113-security), one test per code.

These codes predate DD-263 but had no direct test; the security module moved into
``gold_security/`` and its behaviour must stay exactly what it was.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.test_gold_projector import _generate, _gold_text, _write_gold

_BINDINGS = (
    '    kairos-ext:securityBinding "Client.client_id=ClientReader:RLS",\n'
    '                               "Client.email=ClientProtected:OLS" ;\n'
)


def _with_bindings(tmp_path: Path, *bindings: str) -> Path:
    text = _gold_text("client")
    assert _BINDINGS in text
    values = ",\n                               ".join(f'"{item}"' for item in bindings)
    return _write_gold(
        tmp_path,
        "client",
        text.replace(_BINDINGS, f"    kairos-ext:securityBinding {values} ;\n", 1),
    )


def test_acme_policy_renders_one_deny_all_and_one_ols_permission():
    roles = _generate("client")["client/Client.SemanticModel/definition/roles/security.tmdl"]
    assert roles.count("role '") == 2
    assert roles.count("filterExpression: FALSE()") == 1
    assert "tablePermission dim_client" in roles
    # OLS is nested under its table's permission: TOM refuses it at role level.
    assert "\ttablePermission dim_client\n\t\tcolumnPermission email\n" in roles


def test_binding_without_role_kind_is_invalid(tmp_path: Path):
    with pytest.raises(ValueError, match="security.invalid-binding"):
        _generate("client", gold_path=_with_bindings(tmp_path, "Client.client_id=ClientReader"))


def test_binding_to_undeclared_role_fails(tmp_path: Path):
    with pytest.raises(ValueError, match="security.unknown-role"):
        _generate("client", gold_path=_with_bindings(tmp_path, "Client.client_id=SomebodyElse:RLS"))


def test_binding_to_unknown_column_fails(tmp_path: Path):
    with pytest.raises(ValueError, match="security.missing-column-binding"):
        _generate("client", gold_path=_with_bindings(tmp_path, "Client.no_such=ClientReader:RLS"))


def test_binding_to_unknown_table_fails(tmp_path: Path):
    with pytest.raises(ValueError, match="security.missing-column-binding"):
        _generate(
            "client", gold_path=_with_bindings(tmp_path, "Nowhere.client_id=ClientReader:RLS")
        )


def test_policy_that_is_not_fail_closed_is_refused(tmp_path: Path):
    text = _gold_text("client").replace(
        "kairos-ext:failClosed true", "kairos-ext:failClosed false", 1
    )
    with pytest.raises(ValueError, match="security.not-fail-closed"):
        _generate("client", gold_path=_write_gold(tmp_path, "client", text))
