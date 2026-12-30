"""Responsive wait lanes for the agent detail header."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from rich.cells import cell_len
from rich.console import Console, ConsoleOptions, RenderResult
from rich.table import Table
from rich.text import Text

from sase.agent.status_buckets import QUEUED_STATUS_COLOR
from sase.bead_status_presentation import BEAD_STATUS_VALUES
from sase.bead.stranded_presentation import (
    STRANDED_BREADCRUMB_STYLE,
    STRANDED_GLYPH,
    STRANDED_LEAF_STYLE,
    blocked_sentence,
    stranded_age_label,
)
from sase.core.agent_tribe import InvalidTribeError, parse_tribe_reference
from sase.core.runner_slots import DEFAULT_QUEUE_WEIGHT
from sase.core.time import parse_local
from sase.macro._directive_types import WAIT_FOR_EPIC_DEFAULT
from sase.plan_chain import PLAN_CHAIN_PLAN_SUFFIX

from ...agent_completion import AgentWaitStatusMaps, missing_wait_dependency_names
from ...models.agent import Agent
from ...models.agent_wait_targets import WaitTargetView, agent_wait_target_views
from ...models.agent_runner_slots import (
    format_capacity_value,
    format_queue_weight_badge_value,
)
from ...models.tribe_display import (
    compose_tribe_identity_style,
    named_tribe_identity_colors,
)
from ...wait_status_presentation import (
    FOLLOW_GLYPH,
    FOLLOW_GLYPH_STYLE,
    FOLLOW_PENDING_STYLE,
    WAIT_BEAD_ID_STYLE,
    WAIT_UNRESOLVABLE_GLYPH,
    WAIT_UNRESOLVABLE_GLYPH_STYLE,
    append_wait_bead_status_badge as _append_wait_bead_status_badge,
    append_wait_status_badge as _append_wait_status_badge,
)

if TYPE_CHECKING:
    from sase.core.wait_dependency_resolution import TribeWaitBinding
    from sase.core.wait_epic_follow_view import EpicFollowView

WAIT_SECTION_ID = "wait"
WAIT_FIELD_LABEL = "Wait: "
WAIT_FIELD_LABEL_STYLE = "bold #87D7FF"
_WAITING_VALUE_STYLE = "#FF87D7"
_WAIT_TAG_STYLES: dict[str, str] = {
    "agents": "dim #AF87FF",
    "tribes": "dim #FFD75F",
    "beads": "dim #FFAF00",
    "hoods": "dim #5FD7D7",
    "time": "dim #87D7FF",
    "capacity": f"dim {QUEUED_STATUS_COLOR}",
}
type WaitLane = tuple[str, Text]


def _append_unresolvable_wait_marker(text: Text) -> None:
    text.append(" ")
    text.append(
        WAIT_UNRESOLVABLE_GLYPH,
        style=WAIT_UNRESOLVABLE_GLYPH_STYLE,
    )
    text.append(" (reserved - never resolves)", style="dim #FF5F5F")


def _append_clan_wait_members(
    value: Text,
    clan_members: Sequence[tuple[str, str]],
) -> None:
    """Append the established expanded clan-member wait detail."""
    done_count = sum(bucket == "Done" for _label, bucket in clan_members)
    value.append(" (", style="dim #AF87FF")
    value.append("all clan members", style="bold #AF87FF")
    value.append(
        f" · {done_count}/{len(clan_members)} done: ",
        style="dim #AF87FF",
    )
    for member_index, (label, bucket) in enumerate(clan_members):
        if member_index:
            value.append(" · ", style="dim #AF87FF")
        value.append(label, style=_WAITING_VALUE_STYLE)
        _append_wait_status_badge(value, bucket)
    value.append(")", style="dim #AF87FF")


def _tribe_target(
    reference: str,
    *,
    tribe_wait_bindings: Mapping[tuple[object, str], TribeWaitBinding] | None = None,
    identity: object = None,
) -> str | None:
    """Return the resolved tribe for one wait reference, else ``None``.

    A binding already resolved with full config/store context (the same one
    ``collect_agent_wait_status_maps`` computed) wins over the cheap
    context-free parse below, so an independent stored ``job`` identity
    renders as ``job`` here too instead of the alias-collapsed ``chop``.
    """
    if tribe_wait_bindings is not None:
        binding = tribe_wait_bindings.get((identity, reference))
        if binding is not None:
            return binding.tribe
    try:
        return parse_tribe_reference(reference)
    except InvalidTribeError:
        return None


_FOLLOW_STATUS_WORDS: dict[str, str] = {
    "open": "open",
    "claimed": "claimed",
    "ready": "ready",
    "snoozed": "snoozed",
    "in_progress": "in progress",
    "closed": "closed",
}

_FOLLOW_RESOLUTION_WORDS: tuple[str, ...] = ("canceled", "superseded")


def _follow_since_text(since: float) -> str | None:
    """Return the `since HH:MM` suffix for a follow stage, if it has a time."""
    if not isinstance(since, (int, float)) or since <= 0:
        return None
    moment = parse_local(float(since))
    return moment.strftime("%H:%M") if moment is not None else None


def _append_follow_annotation(
    value: Text,
    name: str,
    *,
    view: object = None,
    armed: bool = False,
    statuses_by_id: Mapping[str, str | None] | None = None,
    epic_follow_progress: Mapping[str, object] | None = None,
) -> None:
    """Append the in-place `↪` hand-off narration for one `[agents]` target.

    A cold epic cache renders the epic ID (and `since` when known) with no
    status token, so the lane never claims a bead is missing. Pure in-memory
    formatting over already-loaded state: never touches the filesystem.
    """
    # Imported lazily to keep the TUI startup closure lean.
    from sase.core.wait_epic_follow_view import EpicFollowView, describe_epic_follow

    if not isinstance(view, EpicFollowView):
        if armed:
            value.append(f" {FOLLOW_GLYPH}", style=FOLLOW_PENDING_STYLE)
        elif WAIT_FOR_EPIC_DEFAULT and not name.endswith(PLAN_CHAIN_PLAN_SUFFIX):
            value.append(" · agent only", style="dim #AF87FF")
        return
    if view.state == "launching":
        value.append(f" {FOLLOW_GLYPH}", style=FOLLOW_GLYPH_STYLE)
        value.append(" epic launching…", style=FOLLOW_PENDING_STYLE)
        since_text = _follow_since_text(view.since)
        if since_text is not None:
            value.append(f" · since {since_text}", style="dim #AF87FF")
        return
    if view.state == "following":
        for epic_id in view.epic_ids:
            value.append(f" {FOLLOW_GLYPH}", style=FOLLOW_GLYPH_STYLE)
            value.append(f" {epic_id}", style=WAIT_BEAD_ID_STYLE)
            status = statuses_by_id.get(epic_id) if statuses_by_id is not None else None
            if status in BEAD_STATUS_VALUES:
                _append_wait_bead_status_badge(value, status)
                word = _FOLLOW_STATUS_WORDS[status]
                if status == "closed" and epic_follow_progress is not None:
                    progress = epic_follow_progress.get(epic_id)
                    resolution = getattr(progress, "resolution", None)
                    if resolution in _FOLLOW_RESOLUTION_WORDS:
                        word = str(resolution)
                value.append(f" {word}", style="dim #AF87FF")
                if epic_follow_progress is not None:
                    progress = epic_follow_progress.get(epic_id)
                    closed = getattr(progress, "closed", None)
                    total = getattr(progress, "total", None)
                    if isinstance(closed, int) and isinstance(total, int) and total > 0:
                        value.append(
                            f" · {closed}/{total} phases",
                            style="dim #AF87FF",
                        )
            elif status is not None:
                _append_wait_bead_status_badge(value, status)
                value.append(" unknown", style="dim #AF87FF")
        since_text = _follow_since_text(view.since)
        if since_text is not None:
            value.append(f" · since {since_text}", style="dim #AF87FF")
        return
    if view.state == "blocked":
        # Share the phrasing with the CLI/Telegram surfaces: strip the
        # `blocked: <target>'s ` prefix the lane's target name already shows.
        tail = describe_epic_follow(view)
        prefix = f"blocked: {view.target}'s "
        if tail.startswith(prefix):
            tail = tail[len(prefix) :]
        resume_suffix = (
            f" (resume: {view.resume_command})" if view.resume_command else ""
        )
        body = tail
        if resume_suffix and tail.endswith(resume_suffix):
            body = tail[: -len(resume_suffix)]
        value.append(f" {FOLLOW_GLYPH}", style=FOLLOW_GLYPH_STYLE)
        value.append(" !", style=WAIT_UNRESOLVABLE_GLYPH_STYLE)
        if body:
            value.append(f" {body}", style="dim #FF5F5F")
        if view.resume_command:
            value.append(f" · resume: {view.resume_command}", style="dim #FF5F5F")


def build_wait_lanes(
    agent: Agent,
    *,
    agent_status_buckets: Mapping[str, str] | None,
    clan_wait_member_statuses: Mapping[str, Sequence[tuple[str, str]]] | None,
    tribe_wait_bindings: Mapping[tuple[object, str], TribeWaitBinding] | None,
    wait_bead_statuses: Sequence[tuple[str, str | None]] | None,
    epic_follow_progress: Mapping[str, object] | None = None,
    wait_status_maps: AgentWaitStatusMaps | None = None,
) -> tuple[WaitLane, ...]:
    """Build ordered, styled values for each active wait dimension."""
    from sase.ace.tui.models.agent import (
        format_compact_duration,
        format_wait_until,
        wait_display_agent,
        wait_remaining_seconds,
    )

    # Imported lazily to keep the TUI startup closure lean.
    from sase.core.wait_epic_follow_view import (
        armed_follow_targets,
        authored_wait_beads,
        epic_follow_views,
    )

    wait_agent = wait_display_agent(agent)
    lanes: list[WaitLane] = []

    def _resolved_tribe(name: str) -> str | None:
        return _tribe_target(
            name,
            tribe_wait_bindings=tribe_wait_bindings,
            identity=wait_agent.identity,
        )

    ordinary_targets = agent_wait_target_views(
        wait_agent,
        wait_status_maps,
        status_buckets=agent_status_buckets,
    )
    tribe_targets = tuple(
        (name, tribe)
        for name in wait_agent.waiting_for
        if (tribe := _resolved_tribe(name)) is not None
    )

    if ordinary_targets:
        value = Text()
        missing_names = missing_wait_dependency_names(
            agent,
            agent_status_buckets,
            wait_status_maps,
        )
        views_by_target: dict[str, EpicFollowView] = {}
        for follow_view in epic_follow_views(wait_agent):
            views_by_target.setdefault(follow_view.target, follow_view)
        armed_set = set(armed_follow_targets(wait_agent))
        statuses_by_id = (
            dict(wait_bead_statuses) if wait_bead_statuses is not None else None
        )
        for index, target_view in enumerate(ordinary_targets):
            if index:
                value.append(", ", style=_WAITING_VALUE_STYLE)
            name = target_view.reference or target_view.label
            value.append(target_view.label, style=_WAITING_VALUE_STYLE)
            if target_view.turn_name:
                value.append(f" → turn {target_view.turn_name}", style="dim #AF87FF")
            clan_members = (
                clan_wait_member_statuses.get(name)
                if clan_wait_member_statuses is not None
                else None
            )
            if clan_members is not None:
                _append_clan_wait_members(value, clan_members)
            elif missing_names is not None:
                _append_wait_status_badge(value, target_view.bucket)
            _append_follow_annotation(
                value,
                name,
                view=views_by_target.get(name),
                armed=name in armed_set,
                statuses_by_id=statuses_by_id,
                epic_follow_progress=epic_follow_progress,
            )
            _append_bare_wait_provenance(value, target_view)
        lanes.append(("agents", value))

    if tribe_targets:
        value = Text()
        colors = named_tribe_identity_colors(
            {tribe for _reference, tribe in tribe_targets}
        )
        for index, (reference, tribe) in enumerate(tribe_targets):
            if index:
                value.append(", ", style=_WAITING_VALUE_STYLE)
            value.append(
                reference,
                style=compose_tribe_identity_style(colors[tribe], bold=True),
            )
            binding = (
                tribe_wait_bindings.get((wait_agent.identity, reference))
                if tribe_wait_bindings is not None
                else None
            )
            if binding is not None and binding.state == "reserved":
                _append_unresolvable_wait_marker(value)
                continue
            if binding is None or binding.name is None:
                value.append(" (next launch)", style="dim #AF87FF")
                continue
            value.append(" → ", style="dim #AF87FF")
            value.append(binding.name, style=_WAITING_VALUE_STYLE)
            target_bucket = (
                "Done"
                if binding.state == "bound"
                else (
                    agent_status_buckets.get(binding.name)
                    if agent_status_buckets is not None
                    else None
                )
            )
            if target_bucket is not None:
                _append_wait_status_badge(value, target_bucket)
            clan_members = (
                clan_wait_member_statuses.get(binding.name)
                if binding.kind == "clan" and clan_wait_member_statuses is not None
                else None
            )
            if clan_members is not None:
                _append_clan_wait_members(value, clan_members)
        lanes.append(("tribes", value))

    # Followed epics are narrated in `[agents]` and never repeated here:
    # only beads the user authored appear in `[beads]`.
    authored_beads = authored_wait_beads(wait_agent)
    if authored_beads:
        value = Text()
        if wait_bead_statuses is None:
            value.append(
                ", ".join(authored_beads),
                style=_WAITING_VALUE_STYLE,
            )
        else:
            authored_statuses_by_id = dict(wait_bead_statuses)
            from sase.ace.tui.models.agent_stranded import (
                cached_stranded_report_for_agent,
            )

            report = cached_stranded_report_for_agent(agent)
            verdicts = (
                {item.bead_id: item for item in report.report.verdicts}
                if report is not None
                else {}
            )
            for index, bead_id in enumerate(authored_beads):
                if index:
                    value.append(", ", style=_WAITING_VALUE_STYLE)
                value.append(bead_id, style=_WAITING_VALUE_STYLE)
                verdict = verdicts.get(bead_id)
                if verdict is not None and verdict.state in {"stranded", "blocked"}:
                    style = (
                        STRANDED_LEAF_STYLE
                        if verdict.state == "stranded"
                        else STRANDED_BREADCRUMB_STYLE
                    )
                    value.append(f" {STRANDED_GLYPH} ", style=style)
                    if verdict.state == "stranded":
                        value.append("stranded", style=STRANDED_LEAF_STYLE)
                        if report is not None:
                            age = stranded_age_label(verdict.since, report.generated_at)
                            if age:
                                value.append(f" {age}", style=STRANDED_LEAF_STYLE)
                    else:
                        value.append(blocked_sentence(verdict), style=style)
                else:
                    _append_wait_bead_status_badge(
                        value,
                        authored_statuses_by_id.get(bead_id),
                    )
        lanes.append(("beads", value))

    if wait_agent.waiting_for_hoods:
        value = Text(
            ", ".join(wait_agent.waiting_for_hoods),
            style=_WAITING_VALUE_STYLE,
        )
        lanes.append(("hoods", value))

    time_part: str | None = None
    if wait_agent.wait_until:
        time_part = f"until {format_wait_until(wait_agent.wait_until)}"
    elif wait_agent.wait_duration:
        time_part = format_compact_duration(wait_agent.wait_duration)
    if time_part:
        value = Text(time_part, style=_WAITING_VALUE_STYLE)
        remaining = wait_remaining_seconds(agent)
        if remaining is not None and remaining > 0:
            value.append(
                f" ({format_compact_duration(remaining)} left)",
                style="dim #AF87FF",
            )
        lanes.append(("time", value))

    has_slot_wait = bool(
        wait_agent.slot_requested_at and _runner_wait_has_detail(wait_agent)
    )
    if has_slot_wait:
        value = Text()
        parts = _runner_capacity_parts(wait_agent)
        if parts:
            value.append(parts[0], style=_WAITING_VALUE_STYLE)
            for part in parts[1:]:
                value.append(f" · {part}", style="dim #AF87FF")
        capacity_explicit = (
            wait_agent.queue_capacity_explicit or wait_agent.wait_runners_explicit
        )
        capacity = (
            wait_agent.queue_capacity
            if wait_agent.queue_capacity is not None
            else wait_agent.wait_runners
        )
        multiplier = wait_agent.queue_capacity_multiplier
        threshold = capacity if capacity is not None else 0
        if multiplier is not None and capacity is None:
            from sase.macro.queue_directive import format_queue_capacity_multiplier

            formatted = format_queue_capacity_multiplier(multiplier)
            if formatted is not None:
                if value.plain:
                    value.append(" · ", style="dim #AF87FF")
                from ._multiplier_budget import append_multiplier_budget_note

                value.append(f"capacity budget {formatted}", style=_WAITING_VALUE_STYLE)
                append_multiplier_budget_note(
                    value,
                    wait_agent,
                    style=_WAITING_VALUE_STYLE,
                    raised_style="bold #AF87FF",
                )
        elif capacity_explicit:
            if value.plain:
                value.append(" · ", style="dim #AF87FF")
            if threshold == 0:
                value.append("legacy capacity=0", style=_WAITING_VALUE_STYLE)
                value.append(
                    " (exact-weight drain budget)",
                    style="bold #AF87FF",
                )
            else:
                value.append(
                    f"capacity budget {threshold}",
                    style=_WAITING_VALUE_STYLE,
                )
                notes = []
                resolved = authored_admission_limit(wait_agent)
                if resolved is not None and resolved > threshold:
                    notes.append(f"raised to {format_capacity_value(resolved)}")
                if threshold == 1 and _capacity_budget_runs_alone(
                    wait_agent, threshold
                ):
                    notes.append("runs alone")
                if notes:
                    value.append(f" ({', '.join(notes)})", style="bold #AF87FF")
        position = wait_agent.runner_slot_queue_position
        queue_size = wait_agent.runner_slot_queue_size
        if position is not None and queue_size is not None:
            if value.plain:
                value.append(" · ", style="dim #AF87FF")
            value.append(
                f"queue #{position} of {queue_size}",
                style="dim #AF87FF",
            )
        if wait_agent.wait_priority_explicit and wait_agent.wait_priority is not None:
            if value.plain:
                value.append(" · ", style="dim #AF87FF")
            value.append(
                f"priority {wait_agent.wait_priority}",
                style="dim #AF87FF",
            )
        for blocker_label in _runner_capacity_blocker_labels(wait_agent):
            if value.plain:
                value.append(" · ", style="dim #AF87FF")
            value.append(blocker_label, style="dim #AF87FF")
        lanes.append(("capacity", value))

    return tuple(lanes)


def _append_bare_wait_provenance(value: Text, target: WaitTargetView) -> None:
    if target.origin == "explicit":
        return
    from sase.ace.tui.util.macro_syntax import MACRO_TOKEN_STYLES

    rule_label = (
        "previous prompt"
        if target.origin == "bare_previous_prompt"
        else "latest named agent"
    )
    value.append(" · via ", style="dim #AF87FF")
    value.append("%w", style=MACRO_TOKEN_STYLES["directive"])
    value.append(f" ({rule_label})", style="dim #AF87FF")


def _wait_gutter_width(lanes: Sequence[WaitLane]) -> int:
    """Return the padded width of the widest present wait tag."""
    if not lanes:
        return 0
    return max(cell_len(f"[{tag}]") for tag, _value in lanes) + 1


def _runner_wait_has_detail(agent: Agent) -> bool:
    return bool(
        agent.wait_runners_explicit
        or agent.queue_capacity_explicit
        or agent.wait_priority_explicit
        or agent.queue_weight_invalid
        or format_queue_weight_badge_value(
            agent.queue_weight,
            explicit=agent.queue_weight_explicit,
        )
        is not None
        or _runner_capacity_explanation_blockers(agent)
        or _has_authored_capacity_multiplier(agent)
    )


def _has_authored_capacity_multiplier(agent: Agent) -> bool:
    """Return whether a valid multiplier stands in for absent integer capacity."""
    if agent.queue_capacity is not None or agent.wait_runners is not None:
        return False
    if agent.queue_capacity_multiplier is None:
        return False
    from sase.macro.queue_directive import format_queue_capacity_multiplier

    return format_queue_capacity_multiplier(agent.queue_capacity_multiplier) is not None


def _runner_capacity_parts(agent: Agent) -> tuple[str, ...]:
    if agent.queue_weight_invalid:
        return ()
    free = _runner_free_capacity(agent)
    capacity_budget = (
        agent.wait_runners_explicit
        or (
            agent.queue_capacity_explicit
            and agent.queue_capacity_multiplier is not None
        )
    ) and free is not None
    if format_queue_weight_badge_value(
        agent.queue_weight,
        explicit=agent.queue_weight_explicit,
    ) is None and not (capacity_budget or _runner_capacity_explanation_blockers(agent)):
        return ()
    weight = (
        agent.queue_weight if agent.queue_weight is not None else DEFAULT_QUEUE_WEIGHT
    )
    parts = [f"needs {format_capacity_value(weight)}"]
    if free is not None:
        parts.append(f"{format_capacity_value(free)} free")
    return tuple(parts)


def _runner_free_capacity(agent: Agent) -> float | None:
    for blocker in agent.runner_capacity_blockers:
        free = blocker.get("free_capacity")
        if isinstance(free, (int, float)) and not isinstance(free, bool):
            return max(float(free), 0.0)
    if (
        agent.runner_occupied_capacity is not None
        and agent.runner_admission_limit is not None
    ):
        return max(agent.runner_admission_limit - agent.runner_occupied_capacity, 0.0)
    if agent.runner_occupied_capacity is None or agent.runner_effective_limit is None:
        return None
    return max(agent.runner_effective_limit - agent.runner_occupied_capacity, 0.0)


def authored_admission_limit(agent: Agent) -> float | None:
    """Return the units that *agent*'s authored budget resolves to.

    The waiter's own admission snapshot wins. Without one, the shared Rust rule
    applies the machine limit and lifts the budget to the agent's weight.
    """
    if agent.runner_admission_limit is not None:
        return agent.runner_admission_limit
    if agent.queue_weight_invalid:
        return None
    from sase.macro.queue_directive import queue_admission_limit

    return queue_admission_limit(
        capacity=(
            agent.queue_capacity
            if agent.queue_capacity is not None
            else agent.wait_runners
        ),
        explicit=agent.queue_capacity_explicit or agent.wait_runners_explicit,
        multiplier=agent.queue_capacity_multiplier,
        weight=(
            agent.queue_weight
            if agent.queue_weight is not None
            else DEFAULT_QUEUE_WEIGHT
        ),
        effective_limit=agent.runner_effective_limit,
    )


def _capacity_budget_runs_alone(agent: Agent, threshold: int) -> bool:
    weight = (
        agent.queue_weight if agent.queue_weight is not None else DEFAULT_QUEUE_WEIGHT
    )
    if isinstance(weight, bool) or not isinstance(weight, (int, float)):
        return False
    weight_float = float(weight)
    return math.isfinite(weight_float) and weight_float >= float(threshold)


def _runner_capacity_explanation_blockers(
    agent: Agent,
) -> tuple[dict[str, object], ...]:
    return tuple(
        blocker
        for blocker in agent.runner_capacity_blockers
        if blocker.get("code") not in {None, "queue-order"}
    )


def _runner_capacity_blocker_labels(agent: Agent) -> tuple[str, ...]:
    labels: list[str] = []
    for blocker in _runner_capacity_explanation_blockers(agent):
        code = blocker.get("code")
        if code == "insufficient-capacity":
            continue
        if code == "capacity-condition":
            continue
        if code == "weight-exceeds-limit":
            labels.append("weight exceeds admission limit")
        elif code == "invalid-request-weight":
            labels.append("invalid weight")
        elif code == "invalid-capacity-limit":
            labels.append("invalid capacity limit")
        elif code == "deference-window":
            labels.append("priority deference window")
        elif isinstance(blocker.get("message"), str):
            labels.append(str(blocker["message"]))
    return tuple(dict.fromkeys(labels))


@dataclass(slots=True)
class ResponsiveWaitSection:
    """Wait dimensions that wrap beneath one aligned value column."""

    lanes: tuple[WaitLane, ...]

    @property
    def logical_text(self) -> Text:
        """Return the styled, unwrapped wait block used for inspection."""
        gutter_width = _wait_gutter_width(self.lanes)
        text = Text(end="")
        for index, (tag, value) in enumerate(self.lanes):
            if index == 0:
                text.append(WAIT_FIELD_LABEL, style=WAIT_FIELD_LABEL_STYLE)
            else:
                text.append(" " * cell_len(WAIT_FIELD_LABEL))
            token = f"[{tag}]"
            text.append(token, style=_WAIT_TAG_STYLES[tag])
            text.append(" " * (gutter_width - cell_len(token)))
            text.append_text(value)
            text.append("\n")
        return text

    def __rich_console__(
        self,
        console: Console,
        options: ConsoleOptions,
    ) -> RenderResult:
        gutter_width = _wait_gutter_width(self.lanes)
        for index, (tag, value) in enumerate(self.lanes):
            value.overflow = "fold"
            value.no_wrap = False
            table = Table.grid(padding=0)
            table.add_column(width=cell_len(WAIT_FIELD_LABEL), no_wrap=True)
            table.add_column(width=gutter_width, no_wrap=True)
            table.add_column(overflow="fold")
            label_text = (
                Text(WAIT_FIELD_LABEL, style=WAIT_FIELD_LABEL_STYLE)
                if index == 0
                else Text()
            )
            table.add_row(
                label_text,
                Text(f"[{tag}]", style=_WAIT_TAG_STYLES[tag]),
                value,
            )
            yield from console.render(table, options)


__all__ = [
    "WAIT_FIELD_LABEL",
    "WAIT_FIELD_LABEL_STYLE",
    "WAIT_SECTION_ID",
    "ResponsiveWaitSection",
    "WaitLane",
    "authored_admission_limit",
    "build_wait_lanes",
]
