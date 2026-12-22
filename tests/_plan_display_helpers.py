"""Plan header-block builders shared by the plan-display tests."""

from __future__ import annotations

from tests.plan_validation_helpers import VALID_TALE_PLAN

PROVENANCE_HEADER = """- **PROMPT:** [202607/prompts/tale.md](prompts/tale.md)
- **PARENT:** [202607/epic.md](https://example.invalid/plans/blob/main/202607/epic.md)
- **BEAD:** [sase-ai.8](https://example.invalid/beads/blob/main/pages/sase-ai/sase-ai.8.md)
- **AGENTS:**
  - [user.host.sase-1a.1](https://example.invalid/agents/blob/main/agents/user.host.sase-1a.1/README.md)
  - user.host.sase-1a.2
- **COMMITS:**
  - [1a67048](https://example.invalid/repo/commit/1a67048fbac199943e9798dd65f8af8901b2986b) — fix: dismiss stale
    buttons
"""


def plan_with_header(header: str) -> str:
    frontmatter, body = VALID_TALE_PLAN.split("---\n", 2)[1:]
    return f"---\n{frontmatter}---\n\n{header}\n{body}"
