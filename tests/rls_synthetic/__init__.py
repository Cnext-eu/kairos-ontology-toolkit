# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Synthetic data, an independent oracle and a DAX-pattern interpreter for RLS leak tests.

DD-263. Compile checks prove a policy is declared consistently; they cannot prove the
generated filters show each user exactly the rows the policy grants. Nothing in CI runs
DAX, so two independent paths are compared on the same synthetic rows:

- ``oracle``: the DD-263 semantics, written from the decision record, reading the
  *authored* policy. It shares no code with ``gold_security/security_render.py``.
- ``dax_eval``: a deliberately narrow interpreter of the DAX shapes the renderer emits,
  reading the *generated* ``roles/security.tmdl``. It fails loudly on any shape it does
  not know, so a renderer change cannot slip past it.

A leak is a row ``dax_eval`` shows and the oracle does not; over-blocking is the reverse.

- ``fixtures``: the small acme and v5-hub bases the unit tests mutate.
- ``rls_hub``: ``tests/scenarios/rls-hub``, the hub proven end to end, with its seeds and
  the committed ``expected/<persona>.json``. The dev Fabric run deploys that hub, loads
  those seeds and compares each persona's query results with those files; there the
  engine replaces ``dax_eval``.
"""
