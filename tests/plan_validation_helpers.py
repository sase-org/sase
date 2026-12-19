"""Reusable valid plan documents for approval-boundary tests."""

VALID_TALE_PLAN = """---
tier: tale
title: Approved implementation
goal: Deliver the approved implementation
size: small
---
# Plan

Implement the requested change.
"""

VALID_EPIC_PLAN = """---
tier: epic
title: Approved implementation
goal: Deliver the approved implementation in ordered phases
phases:
  - id: implementation
    title: Implement the requested change
    depends_on: []
    description: "implementation: deliver and verify the approved implementation."
    size: small
---
# Plan

Implement the requested change.
"""

VALID_LEGEND_PLAN = """---
tier: legend
title: Multi-epic platform program
goal: Ship coordinated epics end to end
research: research:202612/program_research.md
phases:
  - id: core
    title: Core architecture
    depends_on: []
    description: Core architecture section delivers the foundational epic.
    size: xlarge
  - id: surface
    title: Surface integration
    depends_on: [core]
    description: Surface integration section delivers the follow-on epic.
    size: xlarge
  - id: polish
    title: Polish and docs
    depends_on: [surface]
    description: Polish section cleans up docs and checks.
    size: small
---
# Legend Plan
Coordinate the program.
"""

# sase-1yx-shaped legend: 4 xlarge child-epic phases, 1 large Rails support
# phase, 6 remaining prep/pilot/go-live support phases, and 6 waves.
SASE_1YX_LEGEND_RESEARCH = "research:202612/sase_1yx/sase_1yx__final.md"
SASE_1YX_LEGEND_PLAN = f"""---
tier: legend
title: sase-1yx platform program
goal: Coordinate four commissioned epics plus rails, prep, and go-live work
research: {SASE_1YX_LEGEND_RESEARCH}
phases:
  - id: prep
    title: Prep and inventory
    depends_on: []
    description: "prep: inventory environments and freeze the cutover window."
    size: small
  - id: research-pilot
    title: Research pilot
    depends_on: [prep]
    description: "research-pilot: prove the research-backed approach on one slice."
    size: small
  - id: rails
    title: Shared rails
    depends_on: [research-pilot]
    description: "rails: land shared platform rails for the commissioned epics."
    size: large
  - id: core-a
    title: Core epic A
    depends_on: [research-pilot]
    description: "core-a: ship the first commissioned child epic."
    size: xlarge
  - id: core-b
    title: Core epic B
    depends_on: [research-pilot]
    description: "core-b: ship the second commissioned child epic."
    size: xlarge
  - id: core-c
    title: Core epic C
    depends_on: [rails, core-a]
    description: "core-c: ship the third commissioned child epic."
    size: xlarge
  - id: core-d
    title: Core epic D
    depends_on: [core-b]
    description: "core-d: ship the fourth commissioned child epic."
    size: xlarge
  - id: go-live-pilot
    title: Go-live pilot
    depends_on: [core-c, core-d]
    description: "go-live-pilot: dry-run the cutover on a canary slice."
    size: small
  - id: go-live
    title: Go live
    depends_on: [go-live-pilot]
    description: "go-live: cut production over to the new platform."
    size: small
  - id: polish
    title: Polish
    depends_on: [go-live-pilot]
    description: "polish: close remaining docs and operator runbooks."
    size: small
  - id: docs
    title: Docs
    depends_on: [go-live-pilot]
    description: "docs: publish the operator handbook."
    size: small
---
# sase-1yx Legend Plan
Coordinate the four commissioned epics and supporting rails.
"""

# ``VALID_EPIC_PLAN`` with a hand-authored trailing-text annotation on the
# machine-owned ``PARENT`` header bullet -- the exact mistake that motivated
# the ``header-invalid`` diagnostic (see plan_header_validation.md).
MALFORMED_HEADER_EPIC_PLAN = VALID_EPIC_PLAN.replace(
    "---\n# Plan",
    "---\n\n"
    "- **PARENT:** [202608/parent.md](202608/parent.md) (epic sase-1, closed)\n\n"
    "# Plan",
)
