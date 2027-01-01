"""SASE CONTEXT section rendering for the prompt panel header."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from rich.text import Text

from sase.ace.patch.models import DeltaEntry
from sase.ace.tui.artifact_reads import ArtifactReadDisplayEvent
from sase.ace.tui.bead_touches import BeadTouchEntry
from sase.ace.tui.glossary_reads import GlossaryReadDisplayEvent
from sase.ace.tui.opened_workspaces import OpenedWorkspaceDisplayEvent
from sase.ace.tui.skill_uses import SkillUseDisplayEvent

from ...models.agent import Agent
from ...models.fold_state import FoldLevel
from ..file_panel._linked_deltas import LinkedDeltaGroup
from ._artifact_files import ArtifactFilePath
from ._agent_artifacts_lane import append_agent_artifacts_lane
from ._agent_bead_touches import (
    BEAD_TOUCHES_SECTION_ID,
    ResponsiveBeadTouchesSection,
    bead_touches_section_for,
)
from ._agent_bead_section import BEAD_SECTION_ID, ResponsiveBeadSection
from ._agent_context_common import (
    COLOR_ARTIFACTS_SUBHEADER,
    COLOR_BEAD_SUBHEADER,
    COLOR_GLOSSARY_SUBHEADER,
    COLOR_MEMORY_SUBHEADER,
    COLOR_PLAN_SUBHEADER,
    COLOR_SKILLS_SUBHEADER,
    COLOR_TRUNCATION,
    COLOR_WORKSPACE_SUBHEADER,
    append_context_lane_header,
)
from ._agent_glossary_reads import append_agent_glossary_reads_section
from ._agent_memory_reads import (
    ResponsiveMemoryReadsSection,
    append_agent_memory_reads_section,
)
from ._agent_opened_workspaces import append_agent_opened_workspaces_section
from ._agent_plan_section import ResponsivePlanSection
from ._agent_skill_uses import append_agent_skills_section
from ._agent_display_state import DetailContextLane, HeaderHintState
from ._helpers import (
    append_fold_anchor,
    append_major_section_divider,
    append_section_heading,
)

if TYPE_CHECKING:
    from sase.ace.tui.memory_reads import MemoryReadDisplayEvent

_COLOR_HEADER = "bold #D7AF5F underline"
# The authored plan is the agent's stated intent; keep the bead context directly
# beneath it when both lanes are present.
CONTEXT_LANE_ORDER = (
    "PLAN",
    "BEAD",
    "ARTIFACTS",
    "MEMORY",
    "GLOSSARY",
    "SKILLS",
    "WORKSPACES",
)

# Which resolved `DetailContextLane` backs each `CONTEXT_LANE_ORDER` label.
# PLAN and BEAD deliberately share `plan-bead` (bead sase-l6.3): if that
# lane is still resolving, both render their own pending row rather than
# trying to merge into one, since which of the two will end up with
# content is not known until the lane actually lands.
_LANE_LABEL_BACKING: dict[str, DetailContextLane] = {
    "PLAN": "plan-bead",
    "BEAD": "plan-bead",
    "ARTIFACTS": "artifacts",
    "MEMORY": "memory",
    "GLOSSARY": "glossary",
    "SKILLS": "skills",
    "WORKSPACES": "workspaces",
}
_LANE_LABEL_PENDING_STYLE: dict[str, str] = {
    "PLAN": COLOR_PLAN_SUBHEADER,
    "BEAD": COLOR_BEAD_SUBHEADER,
    "ARTIFACTS": COLOR_ARTIFACTS_SUBHEADER,
    "MEMORY": COLOR_MEMORY_SUBHEADER,
    "GLOSSARY": COLOR_GLOSSARY_SUBHEADER,
    "SKILLS": COLOR_SKILLS_SUBHEADER,
    "WORKSPACES": COLOR_WORKSPACE_SUBHEADER,
}
_LANE_PENDING_DETAIL = "resolving…"


def append_agent_context_section(
    text: Text,
    *,
    memory_reads: tuple[MemoryReadDisplayEvent, ...] = (),
    glossary_reads: tuple[GlossaryReadDisplayEvent, ...] = (),
    skill_uses: tuple[SkillUseDisplayEvent, ...] = (),
    opened_workspaces: tuple[OpenedWorkspaceDisplayEvent, ...] = (),
    bead_section: ResponsiveBeadSection | None = None,
    plan_section: ResponsivePlanSection | None = None,
    agent: Agent | None = None,
    delta_entries: list[DeltaEntry] | None = None,
    linked_delta_groups: tuple[LinkedDeltaGroup, ...] = (),
    artifact_file_paths: list[ArtifactFilePath] | None = None,
    artifact_reads: tuple[ArtifactReadDisplayEvent, ...] = (),
    bead_touch_entries: tuple[BeadTouchEntry, ...] = (),
    hint_state: HeaderHintState | None = None,
    memory_version_chips: dict[str, Any] | None = None,
    memory_version_pins: dict[str, Any] | None = None,
    memory_launch_row: Any | None = None,
    memory_launch_pin: Any | None = None,
    responsive_ranges: dict[str, tuple[int, int]] | None = None,
    fold_level: FoldLevel | None = None,
    section_fold_overrides: Mapping[str, FoldLevel] | None = None,
    ready_lanes: frozenset[DetailContextLane] | None = None,
    bead_touches_section_out: list[ResponsiveBeadTouchesSection] | None = None,
    memory_section_out: list[ResponsiveMemoryReadsSection] | None = None,
) -> tuple[int, int] | None:
    """Append present SASE CONTEXT lanes in the declared narrative order.

    ``ready_lanes`` distinguishes a lane that has not resolved yet from one
    that resolved to nothing (bead sase-l6.4): when it is not ``None``, a
    label whose backing lane is absent renders a dim, non-interactive
    "resolving…" row instead of being silently skipped, so streamed lanes
    render progressively without the section visibly reshuffling once the
    rest land. Passing ``None`` keeps the legacy behavior of treating "no
    data" and "not requested" identically.
    """

    def append_bead_lane(lane: Text) -> None:
        if bead_section is None:
            return
        if (
            hint_state is not None
            and bead_section.summary.attachments
            and not bead_section.attachment_hints
        ):
            from ._agent_bead_attachments import number_attachments

            bead_section.attachment_hints = number_attachments(
                bead_section.summary.id,
                bead_section.visible_attachment_names(),
                hint_state,
            )
        actual_path = bead_section.summary.actual_plan_path
        if (
            hint_state is not None
            and bead_section.hint_number is None
            and actual_path is not None
        ):
            hint_number = hint_state.hint_counter
            hint_state.hint_mappings[hint_number] = actual_path
            hint_state.hint_counter += 1
            bead_section.hint_number = hint_number
        lane.append_text(bead_section.logical_text)

    def append_plan_lane(lane: Text) -> None:
        if plan_section is None:
            return
        if hint_state is not None and plan_section.hint_number is None:
            hint_number = hint_state.hint_counter
            hint_state.hint_mappings[hint_number] = plan_section.summary.actual_path
            hint_state.hint_counter += 1
            plan_section.hint_number = hint_number
        lane.append_text(plan_section.logical_text)

    captured_beads_range: list[tuple[int, int]] = []

    def append_artifacts_lane(lane: Text) -> None:
        section = (
            bead_touches_section_for(bead_touch_entries, hint_state)
            if bead_touch_entries
            else None
        )
        if section is not None and bead_touches_section_out is not None:
            bead_touches_section_out.append(section)
        relative = append_agent_artifacts_lane(
            lane,
            agent=agent,
            delta_entries=delta_entries,
            linked_delta_groups=linked_delta_groups,
            artifact_file_paths=artifact_file_paths,
            artifact_reads=artifact_reads,
            bead_touch_entries=bead_touch_entries,
            hint_state=hint_state,
            bead_touches_section=section,
        )
        if relative is not None:
            captured_beads_range.append(relative)

    lane_renderers: dict[str, Callable[[Text], None]] = {
        "BEAD": append_bead_lane,
        "PLAN": append_plan_lane,
        "MEMORY": lambda lane: append_agent_memory_reads_section(
            lane,
            events=memory_reads,
            hint_state=hint_state,
            chips=memory_version_chips,
            version_pins=memory_version_pins,
            launch_row=memory_launch_row,
            launch_pin=memory_launch_pin,
            section_out=memory_section_out,
        ),
        "GLOSSARY": lambda lane: append_agent_glossary_reads_section(
            lane,
            events=glossary_reads,
            hint_state=hint_state,
        ),
        "SKILLS": lambda lane: append_agent_skills_section(
            lane,
            events=skill_uses,
        ),
        "WORKSPACES": lambda lane: append_agent_opened_workspaces_section(
            lane,
            events=opened_workspaces,
            memory_reads=memory_reads,
            memory_reads_ready=ready_lanes is None or "memory" in ready_lanes,
            agent=agent,
            linked_delta_groups=linked_delta_groups,
        ),
        "ARTIFACTS": append_artifacts_lane,
    }
    rendered_lanes: list[tuple[str, Text]] = []
    for label in CONTEXT_LANE_ORDER:
        lane = Text()
        if ready_lanes is not None and _LANE_LABEL_BACKING[label] not in ready_lanes:
            append_context_lane_header(
                lane,
                label,
                label_style=_LANE_LABEL_PENDING_STYLE[label],
                details=_LANE_PENDING_DETAIL,
                details_style=COLOR_TRUNCATION,
            )
        else:
            lane_renderers[label](lane)
        if lane:
            rendered_lanes.append((label, lane))
    if not rendered_lanes:
        return None

    append_major_section_divider(text)
    agent_session_lane_levels: dict[str, FoldLevel] | None = None
    if fold_level is None:
        append_section_heading(text, "SASE CONTEXT", style=_COLOR_HEADER)
    else:
        from ._agent_display_agent_session import (
            effective_agent_session_fold_level,
        )
        from ._fold_language import append_fold_glyph

        heading = Text()
        heading.append("SASE CONTEXT", style=_COLOR_HEADER)
        heading.append(f" · {len(rendered_lanes)}", style="dim")
        append_section_heading(text, heading, section_id="sase-context")
        lane_ids = {
            "BEAD": BEAD_SECTION_ID,
            "PLAN": "plan",
            "ARTIFACTS": "artifacts",
            "MEMORY": "memory-reads",
            "GLOSSARY": "glossary-reads",
            "SKILLS": "skill-uses",
            "WORKSPACES": "opened-workspaces",
        }
        agent_session_lane_levels = {
            label: effective_agent_session_fold_level(
                lane_ids[label],
                fold_level,
                section_fold_overrides,
            )
            for label, _lane in rendered_lanes
        }

    def register_memory_rows() -> None:
        if responsive_ranges is not None and memory_section_out:
            end = len(text)
            responsive_ranges["MEMORY"] = (
                end - len(memory_section_out[0].logical_text),
                end,
            )

    plan_range: tuple[int, int] | None = None
    for index, (label, lane) in enumerate(rendered_lanes):
        if index:
            text.append("\n")
        if agent_session_lane_levels is not None:
            lane_level = agent_session_lane_levels[label]
            line_end = lane.plain.find("\n")
            if line_end < 0:
                line_end = len(lane)
            source_heading = lane[:line_end]
            heading = Text()
            append_fold_glyph(heading, lane_level)
            heading.append_text(source_heading[2:])
            section_id = {
                "BEAD": BEAD_SECTION_ID,
                "PLAN": "plan",
                "ARTIFACTS": "artifacts",
                "MEMORY": "memory-reads",
                "GLOSSARY": "glossary-reads",
                "SKILLS": "skill-uses",
                "WORKSPACES": "opened-workspaces",
            }[label]
            lane_start = len(text)
            append_fold_anchor(text, heading, section_id=section_id)
            if lane_level == FoldLevel.COLLAPSED or line_end >= len(lane):
                continue
            body_start = len(text)
            text.append_text(lane[line_end + 1 :])
            if label == "MEMORY":
                register_memory_rows()
            if responsive_ranges is not None:
                _register_session_lane_responsive_range(
                    responsive_ranges,
                    label=label,
                    body_start=body_start,
                    line_end=line_end,
                    plan_section=plan_section,
                    bead_section=bead_section,
                    captured_beads_range=captured_beads_range,
                    ready_lanes=ready_lanes,
                    text=text,
                )
            if label == "PLAN":
                plan_range = (lane_start, len(text))
            continue
        lane_start = len(text)
        text.append_text(lane)
        if label == "MEMORY":
            register_memory_rows()
        if responsive_ranges is not None and label in {"BEAD", "PLAN"}:
            responsive_ranges[label] = (lane_start, len(text))
        if (
            responsive_ranges is not None
            and label == "ARTIFACTS"
            and captured_beads_range
        ):
            relative_start, relative_end = captured_beads_range[0]
            responsive_ranges[BEAD_TOUCHES_SECTION_ID] = (
                lane_start + relative_start,
                lane_start + relative_end,
            )
        if label == "PLAN":
            plan_range = (lane_start, len(text))
    return plan_range


def _plan_bead_lane_ready(
    ready_lanes: frozenset[DetailContextLane] | None,
) -> bool:
    """Return whether PLAN/BEAD have resolved, vs the ``resolving…`` placeholder."""
    return ready_lanes is None or "plan-bead" in ready_lanes


def _register_session_lane_responsive_range(
    responsive_ranges: dict[str, tuple[int, int]],
    *,
    label: str,
    body_start: int,
    line_end: int,
    plan_section: ResponsivePlanSection | None,
    bead_section: ResponsiveBeadSection | None,
    captured_beads_range: list[tuple[int, int]],
    ready_lanes: frozenset[DetailContextLane] | None,
    text: Text,
) -> None:
    """Record body-only responsive ranges under a session-container fold heading."""
    if (
        label == "PLAN"
        and plan_section is not None
        and _plan_bead_lane_ready(ready_lanes)
    ):
        plan_section.include_header = False
        responsive_ranges["PLAN"] = (body_start, len(text))
        return
    if (
        label == "BEAD"
        and bead_section is not None
        and _plan_bead_lane_ready(ready_lanes)
    ):
        bead_section.include_header = False
        responsive_ranges["BEAD"] = (body_start, len(text))
        return
    if label == "ARTIFACTS" and captured_beads_range:
        relative_start, relative_end = captured_beads_range[0]
        offset = body_start - (line_end + 1)
        responsive_ranges[BEAD_TOUCHES_SECTION_ID] = (
            relative_start + offset,
            relative_end + offset,
        )
