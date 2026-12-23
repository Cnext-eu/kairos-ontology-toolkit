# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Cnext.eu
"""Versions of the deploy tooling the scaffolded dataplatform workflow installs (DD-239).

Pinned here, in the toolkit, and bumped only by a toolkit release -- the same manual
refresh as the vendored BPA rules and the ``semantic-link-labs`` pin (DD-238). The deploy
workflow template carries the literal version; ``tests/test_init_dataplatform.py`` fails
when the two disagree.
"""

from __future__ import annotations

#: Verified against 1.6.0, whose signatures are unchanged from 1.5.0:
#: ``FabricWorkspace(repository_directory=, token_credential=, item_type_in_scope=,
#: environment=, workspace_id=)`` and ``publish_all_items``; ``parameter.yml`` is still read
#: from the root of ``repository_directory``. What 1.6.0 changed does not reach a Kairos
#: deploy: ``publish_all_items`` gains an optional ``deployment_plan`` the workflow never
#: passes; strict environment mapping is behind a feature flag the workflow never sets; two
#: in-scope items with the same type and name now fail parsing, which a Kairos release cannot
#: produce because the stub report and every semantic model are named after distinct
#: products and authored reports may not take a stub's name; and Python 3.11 is the new
#: minimum, below the workflow's 3.12.
FABRIC_CICD_PIN = "1.6.0"
