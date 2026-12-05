# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Optional Gold semantic-model security module (DD-113, DD-263).

Everything that reads, checks or renders a ``kairos-ext:SecurityPolicy`` lives here. The
Gold pipeline calls into it only when a policy is authored, so a hub without security
never runs this code, and nothing outside the Gold projection may import it
(``tests/test_gold_security_boundary.py``). The package imports only spec modules and
the leaf helper modules (``policy_rdf``, ``policy_common``, ``gold_tmdl``), never the
binder, normalizer, shaper or renderer that call it.

Deliberately empty: import the submodule you need.
"""
