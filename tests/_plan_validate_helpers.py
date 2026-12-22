"""Plan documents shared by the strict plan validation tests."""

from __future__ import annotations

VALID_TALE = """---
tier: tale
title: Strict plan validation
goal: Ship strict plan validation
size: small
---
# Plan

Implement it.
"""

VALID_EPIC = """---
tier: epic
title: Strict plan validation
goal: Plans are validated before execution
parent_bead: sase-parent.2
phases:
  - id: core
    title: Core validator
    depends_on: []
    description: "core: build the shared validation engine."
    size: medium
  - id: cli
    title: CLI integration
    depends_on: [core]
    description: "cli: wire the validator into the command."
    size: large
---
# Plan

Implement it.
"""

# ``VALID_EPIC`` with a hand-authored trailing-text annotation on the
# machine-owned ``PARENT`` header bullet -- the exact mistake that motivated
# the ``header-invalid`` diagnostic (see plan_header_validation.md).
MALFORMED_HEADER_EPIC = VALID_EPIC.replace(
    "---\n# Plan",
    "---\n\n"
    "- **PARENT:** [202608/parent.md](202608/parent.md) (epic sase-1, closed)\n\n"
    "# Plan",
)
