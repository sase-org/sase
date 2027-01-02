"""Section and field helpers for human-readable bead detail rendering.

This module is the import surface; the implementation lives in focused
siblings. Patch the module that defines a helper, not this facade:

- :mod:`sase.bead._cli_detail_sections_agents` — AGENTS of a run
- :mod:`sase.bead._cli_detail_sections_links` — LINKS and REFERENCED BY
- :mod:`sase.bead._cli_detail_sections_runs` — RUNS and the For line
- :mod:`sase.bead._cli_detail_sections_body` — creation reason, task-type
  sections, and description
- :mod:`sase.bead._cli_detail_sections_lifecycle` — snooze, return, flag, and
  close history
- :mod:`sase.bead._cli_detail_sections_followers` — FOLLOWERS and its first line
- :mod:`sase.bead._cli_detail_sections_notes` — notes, changes, and +1 evidence
- :mod:`sase.bead._cli_detail_sections_fields` — single-field values
- :mod:`sase.bead._cli_detail_sections_prose` — the prose layout they share
"""

from __future__ import annotations

from sase.bead._cli_detail_sections_agents import render_agent_lines
from sase.bead._cli_detail_sections_body import (
    description_and_task_type_lines,
    render_creation_reason_lines,
    render_task_type_section_lines,
)
from sase.bead._cli_detail_sections_fields import (
    display_design_path,
    lineage_kind,
    phase_size_field,
    task_type_field,
)
from sase.bead._cli_detail_sections_followers import (
    follower_intro,
    render_follower_lines,
)
from sase.bead._cli_detail_sections_lifecycle import (
    render_close_history_lines,
    render_flag_lines,
    render_return_lines,
    render_snooze_lines,
)
from sase.bead._cli_detail_sections_links import render_artifact_link_section_lines
from sase.bead._cli_detail_sections_notes import (
    render_bead_edit_lines,
    render_bead_note_lines,
    render_plus_one_evidence_lines,
)
from sase.bead._cli_detail_sections_runs import render_run_lines, render_works_on_line

__all__ = [
    "description_and_task_type_lines",
    "display_design_path",
    "follower_intro",
    "lineage_kind",
    "phase_size_field",
    "render_agent_lines",
    "render_artifact_link_section_lines",
    "render_bead_edit_lines",
    "render_bead_note_lines",
    "render_close_history_lines",
    "render_creation_reason_lines",
    "render_flag_lines",
    "render_follower_lines",
    "render_plus_one_evidence_lines",
    "render_return_lines",
    "render_run_lines",
    "render_snooze_lines",
    "render_task_type_section_lines",
    "render_works_on_line",
    "task_type_field",
]
