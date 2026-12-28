"""Two-row compact identity lines for prompt-panel documents."""

from __future__ import annotations

from pathlib import Path

from rich.text import Text

from sase.ace.tui.widgets.update_accents import UPDATE_RECOVERY_GLYPH
from sase.agent.status_buckets import QUEUED_STATUS, QUEUED_STATUS_COLOR
from sase.llm_provider.model_label import model_value_text
from sase.plan_tier_presentation import PLAN_TIER_PRESENTATIONS
from sase.project_display_names import humanize_cl_name

from ...models.agent import Agent, wait_display_agent
from ...tool_runs.header_chip import header_chip_for_node
from ...tool_runs.snapshot import get_snapshot
from ...agent_count_chip import format_agent_count_chip
from ...models.agent_tribe_summary import AgentTribeSummarySnapshot
from ...models.fold_scale import TRIBE_FOLD_SCALE, FoldScale, fold_scale_position
from ...models.fold_state import FoldLevel
from ...models.tribe_display import tribe_identity_style
from .._agent_list_styling import (
    _AGENT_NAME_ANNOTATION_STYLE,
    _AGENT_SESSION_NAME_STYLE,
    _NAMED_PROC_ID_STYLE,
)
from ._agent_display_header_metadata_identity import UNASSIGNED_AGENT_NAME_DISPLAY
from ._agent_display_state import DetailHeaderSummary
from ._agent_display_tribe_common import STATUS_STYLES as _TRIBE_STATUS_STYLES
from ._agent_turn_section import ResponsiveTurnSection
from ._agent_wait_section import ResponsiveWaitSection
from ._fold_language import FOLD_CHARS, FOLD_STYLES
from ._workflow_render import WORKFLOW_STATUS_STYLES

CHIP_SEPARATOR_STYLE = "dim"
_MACRO_KIND_STYLES: dict[str, tuple[str, str]] = {
    "workflow": ("⌘", "bold #FFAF5F"),
    "swarm": ("❋", "bold #FF87D7"),
}
_MACRO_DEFAULT_GLYPH = "▣"
_MACRO_DEFAULT_STYLE = "bold #87FFAF"
_MACRO_CHIP_LIMIT = 3
_WAIT_CHIP_GLYPH = "⏳"
_WAIT_CHIP_GLYPH_STYLE = "#AF87FF"
_MACHINE_CHIP_GLYPH = "⌨"
_MACHINE_CHIP_STYLE = "bold #5FD7FF"
_RETRY_CHIP_STYLE = "#FF8700"
_FEED_ERROR_CHIP_STYLE = "#FFAF5F"
_ACTIVITY_CHIP_STYLE = "bold #D7AF5F"
_AUTO_APPROVE_DEFAULT_STYLE = "bold #BCBCBC"
_NAME_FALLBACK_STYLE = "dim"
_FALLBACK_LINE_STYLE = "dim"
_MAX_CWD_CELLS = 48


def chips_row(chips: list[Text]) -> Text:
    """Join styled chips into one truncating compact row."""
    row = Text(no_wrap=True, overflow="ellipsis")
    for index, chip in enumerate(chips):
        if index:
            row.append(" · ", style=CHIP_SEPARATOR_STYLE)
        row.append_text(chip)
    return row


def compact_text(first: Text, second: Text) -> Text:
    """Combine two rows into one two-line compact renderable."""
    compact = Text(no_wrap=True, overflow="ellipsis")
    compact.append_text(first)
    compact.append("\n")
    compact.append_text(second)
    return compact


def _name_chip(agent: Agent) -> Text:
    """Return the row-1 name chip in the node's kind name style."""
    chip = Text()
    presented_name = agent.presented_agent_name or agent.agent_name
    if not presented_name:
        chip.append(UNASSIGNED_AGENT_NAME_DISPLAY, style=_NAME_FALLBACK_STYLE)
        return chip
    if agent.is_agent_session_container_row:
        style = _AGENT_SESSION_NAME_STYLE
    elif agent.is_named_proc:
        style = _NAMED_PROC_ID_STYLE
    else:
        style = _AGENT_NAME_ANNOTATION_STYLE
    chip.append(presented_name, style=style)
    return chip


def _auto_approve_chip(agent: Agent) -> Text | None:
    """Return the row-1 auto-approve chip when autonomous."""
    if not agent.approve:
        return None
    kind = agent.auto_approve_plan_action or "plan"
    if kind == "plan":
        token, style = ("⚡ PLAN", "bold #5FD7FF")
    elif kind == "tale":
        token, style = ("⚡ TALE", PLAN_TIER_PRESENTATIONS["tale"].rich_style)
    elif kind == "epic":
        token, style = ("⚡ EPIC", PLAN_TIER_PRESENTATIONS["epic"].rich_style)
    elif kind == "legend":
        token, style = ("⚡ LEGEND", PLAN_TIER_PRESENTATIONS["legend"].rich_style)
    else:
        token = f"⚡ {kind.upper()}"
        style = _AUTO_APPROVE_DEFAULT_STYLE
    chip = Text()
    chip.append(token, style=style)
    return chip


def _machine_chip(agent: Agent) -> Text | None:
    """Return the row-1 remote machine chip for fleet rows."""
    if not agent.fleet_origin_alias:
        return None
    chip = Text()
    chip.append(
        f"{_MACHINE_CHIP_GLYPH} {agent.fleet_origin_alias}", style=_MACHINE_CHIP_STYLE
    )
    return chip


def _turn_count_chip(turn_section: ResponsiveTurnSection | None) -> Text:
    """Return the agent_session ``N turns`` row-1 summary chip."""
    total = 0
    if turn_section is not None:
        total = len(turn_section.lanes) + turn_section.hidden_count
    chip = Text()
    chip.append(f"{total} turns", style=CHIP_SEPARATOR_STYLE)
    return chip


def _macro_chips(summary: DetailHeaderSummary | None) -> list[Text]:
    """Return at most three macro chips plus a dim overflow count."""
    macros = (summary.macros_used if summary is not None else None) or []
    chips: list[Text] = []
    for item in macros[:_MACRO_CHIP_LIMIT]:
        glyph, style = _MACRO_KIND_STYLES.get(
            str(item.get("kind") or ""),
            (_MACRO_DEFAULT_GLYPH, _MACRO_DEFAULT_STYLE),
        )
        chip = Text()
        chip.append(f"{glyph} #{item.get('name') or 'unknown'}", style=style)
        chips.append(chip)
    if len(macros) > _MACRO_CHIP_LIMIT:
        overflow = Text()
        overflow.append(f"+{len(macros) - _MACRO_CHIP_LIMIT}", style="dim")
        chips.append(overflow)
    return chips


def _queue_chip(agent: Agent) -> Text | None:
    """Return the runner-slot queue chip for queued agents."""
    if agent.status != QUEUED_STATUS:
        return None
    wait_agent = wait_display_agent(agent)
    position = wait_agent.runner_slot_queue_position
    size = wait_agent.runner_slot_queue_size
    chip = Text()
    if position is not None:
        label = f"Queue #{position}"
        if size is not None:
            label += f"/{size}"
    else:
        label = "Queue pending"
    chip.append(label, style=f"bold {QUEUED_STATUS_COLOR}")
    return chip


def _wait_chip(wait_section: ResponsiveWaitSection | None) -> Text | None:
    """Return the first-wait-lane chip with an overflow count."""
    if wait_section is None or not wait_section.lanes:
        return None
    chip = Text()
    chip.append(f"{_WAIT_CHIP_GLYPH} ", style=_WAIT_CHIP_GLYPH_STYLE)
    chip.append_text(wait_section.lanes[0][1])
    if len(wait_section.lanes) > 1:
        chip.append(f" +{len(wait_section.lanes) - 1}", style="dim")
    return chip


def _retry_chip(agent: Agent) -> Text | None:
    """Return the retry-history chip when retries exist or fallback is live."""
    if not (agent.retry_count > 0 or agent.using_fallback or agent.attempt_history):
        return None
    chip = Text()
    chip.append(f"↻ {agent.retry_count}/{agent.max_retries}", style=_RETRY_CHIP_STYLE)
    if agent.using_fallback:
        chip.append(" fallback", style=_RETRY_CHIP_STYLE)
    return chip


def _auto_restart_chip(agent: Agent) -> Text | None:
    """Return the update-recovery chip for same-name replacements."""
    provenance = agent.auto_restart_provenance
    if not provenance:
        return None
    culprit = provenance.get("culprit_commit")
    label = (
        f"{UPDATE_RECOVERY_GLYPH} auto-restarted {culprit[:12]}"
        if isinstance(culprit, str) and culprit
        else f"{UPDATE_RECOVERY_GLYPH} auto-restarted"
    )
    chip = Text()
    chip.append(label, style="bold #FFAF5F")
    return chip


def _feed_error_chip(agent: Agent) -> Text | None:
    """Return the remote feed-error chip for fleet rows with diagnostics."""
    if not agent.fleet_diagnostic:
        return None
    chip = Text()
    chip.append(agent.fleet_diagnostic, style=_FEED_ERROR_CHIP_STYLE)
    return chip


def _activity_chip(agent: Agent) -> Text | None:
    """Return the activity chip when the node reports one."""
    finalizer_chip = _finalizer_activity_chip(agent)
    if finalizer_chip is not None:
        return finalizer_chip
    if not agent.activity:
        return None
    chip = Text()
    chip.append(agent.activity, style=_ACTIVITY_CHIP_STYLE)
    return chip


def _finalizer_activity_chip(agent: Agent) -> Text | None:
    """Return the ⊛ finalizing override (plan §3.5)."""
    from sase.ace.tui.models.finalizer_row_state import finalizer_header_chip

    override = finalizer_header_chip(agent)
    if override is None:
        return None
    text, style = override
    chip = Text()
    chip.append(text, style=style)
    return chip


def _tool_runs_chip(
    agent: Agent,
    summary: DetailHeaderSummary | None,
) -> Text | None:
    """Return the selection-scoped ⚒ header chip (plan §3.7).

    Pure render of the ``tool-runs`` lane plus the in-memory glance
    overlay; never touches the store. Sits after the activity chip and
    shows whichever deck is open. Remote and clan rows never carry one.
    """

    snapshot = get_snapshot()
    runs = snapshot.runs if snapshot is not None else ()
    silent_after_s = snapshot.silent_after_s if snapshot is not None else 60
    node_summary = summary.tool_run_summary if summary is not None else None
    rendered = header_chip_for_node(
        agent,
        node_summary,
        snapshot_runs=runs,
        snapshot_silent_after_s=silent_after_s,
    )
    if rendered is None:
        return None
    text, style, _run_id = rendered
    chip = Text()
    chip.append(text, style=style)
    return chip


def fold_chip(level: FoldLevel, scale: FoldScale) -> Text:
    """Return the fold position chip for fold-aware documents."""
    position, size = fold_scale_position(level, scale)
    chip = Text()
    chip.append(f"{FOLD_CHARS[level]} {position}/{size}", style=FOLD_STYLES[level])
    return chip


def _fallback_context_line(agent: Agent) -> Text:
    """Return the quiet dim context line used when row 2 would be empty."""
    parts: list[str] = []
    project = agent.project_label or humanize_cl_name(agent.cl_name)
    if project:
        parts.append(project)
    workspace_num = agent.effective_workspace_num
    if workspace_num is not None and workspace_num > 0:
        parts.append(f"#{workspace_num}")
    first_stamp = _first_timestamp_summary(agent)
    if first_stamp is not None:
        parts.append(first_stamp)
    line = Text()
    line.append(" · ".join(parts), style=_FALLBACK_LINE_STYLE)
    return line


def _first_timestamp_summary(agent: Agent) -> str | None:
    """Summarize the first timestamp line as ``TAG HH:MM:SS``."""
    display = agent.timestamps_display
    if not display:
        return None
    first_line = display.splitlines()[0] if display.splitlines() else ""
    segments = [segment.strip() for segment in first_line.split("|")]
    if not segments or not segments[0]:
        return None
    tag = segments[0]
    if len(segments) < 2 or not segments[1]:
        return tag
    moment = segments[1].split()[-1]
    return f"{tag} {moment}"


def _shorten_cwd(cwd: str) -> str:
    """Collapse home and middle-truncate an overlong working directory."""
    home = str(Path.home())
    if cwd == home:
        return "~"
    if cwd.startswith(home + "/"):
        cwd = "~" + cwd[len(home) :]
    if len(cwd) <= _MAX_CWD_CELLS:
        return cwd
    keep = (_MAX_CWD_CELLS - 1) // 2
    return f"{cwd[:keep]}…{cwd[-keep:]}"


def build_agent_compact_lines(
    *,
    agent: Agent,
    summary: DetailHeaderSummary | None = None,
    wait_section: ResponsiveWaitSection | None = None,
    turn_section: ResponsiveTurnSection | None = None,
    fold_level: FoldLevel | None = None,
    fold_scale: FoldScale | None = None,
) -> Text:
    """Build the two-row compact identity for one agent document."""
    if agent.is_named_proc:
        return _build_named_proc_compact_lines(agent)
    first: list[Text] = [_name_chip(agent)]
    if agent.is_agent_session_container_row:
        first.append(_turn_count_chip(turn_section))
    else:
        model_value = model_value_text(
            agent.model,
            agent.llm_provider,
            agent.reasoning_effort,
            agent.model_alias,
        )
        if model_value is not None:
            first.append(model_value)
    auto_chip = _auto_approve_chip(agent)
    if auto_chip is not None:
        first.append(auto_chip)
    machine_chip = _machine_chip(agent)
    if machine_chip is not None:
        first.append(machine_chip)

    second: list[Text] = []
    second.extend(_macro_chips(summary))
    queue_chip = _queue_chip(agent)
    if queue_chip is not None:
        second.append(queue_chip)
    wait_chip = _wait_chip(wait_section)
    if wait_chip is not None:
        second.append(wait_chip)
    retry_chip = _retry_chip(agent)
    if retry_chip is not None:
        second.append(retry_chip)
    auto_restart_chip = _auto_restart_chip(agent)
    if auto_restart_chip is not None:
        second.append(auto_restart_chip)
    feed_error_chip = _feed_error_chip(agent)
    if feed_error_chip is not None:
        second.append(feed_error_chip)
    activity_chip = _activity_chip(agent)
    if activity_chip is not None:
        second.append(activity_chip)
    tool_runs_chip = _tool_runs_chip(agent, summary)
    if tool_runs_chip is not None:
        second.append(tool_runs_chip)
    if (
        agent.is_agent_session_container_row
        and fold_level is not None
        and fold_scale is not None
    ):
        second.append(fold_chip(fold_level, fold_scale))

    second_row = chips_row(second) if second else _fallback_context_line(agent)
    compact = compact_text(chips_row(first), second_row)
    retention_callout = _workspace_retention_header_callout(agent)
    if retention_callout is not None:
        compact.append("\n")
        compact.append_text(retention_callout)
    commit_callout = build_commit_expectation_header_callout(agent)
    if commit_callout is not None:
        compact.append("\n")
        compact.append_text(commit_callout)
    hijack_callout = build_hijack_header_callout(agent)
    if hijack_callout is not None:
        compact.append("\n")
        compact.append_text(hijack_callout)
    callout = _stranded_header_callout(agent)
    if callout is not None:
        compact.append("\n")
        compact.append_text(callout)
    return compact


def build_hijack_header_callout(agent: Agent) -> Text | None:
    """Show why a hijacked row still owns its workspace."""
    from ...models.agent_status import HIJACKED_COLOR, HIJACKED_STATUS

    if (
        agent.status != HIJACKED_STATUS
        and getattr(agent, "hijack_overlay", None) != "recovering"
    ):
        return None
    if agent.hijack_expired:
        return None
    label = (
        agent.display_status if agent.paused_for_reboot else "Workspace held: hijacked"
    )
    line = Text(label, style=f"bold {HIJACKED_COLOR}")
    if agent.workspace_num is not None:
        line.append(f" · ws #{agent.workspace_num}", style=f"bold {HIJACKED_COLOR}")
    detail = getattr(agent, "hijack_diff_summary", None)
    if isinstance(detail, str) and detail.strip():
        line.append(f" · {detail.strip()}", style=f"bold {HIJACKED_COLOR}")
    line.append(" · ⏎ recover", style=f"bold {HIJACKED_COLOR}")
    return line


def build_commit_expectation_header_callout(agent: Agent) -> Text | None:
    """Render the settled ``NO COMMIT (<kind>): <detail>`` line, if any.

    Reads only the warm record the loader attached; silent for ``met``,
    ``pending``, and unstamped rows.
    """
    from ...models.agent_commit_expectation import row_commit_expectation

    if agent.is_clan_container:
        return None
    view = row_commit_expectation(agent)
    if view is None:
        return None
    line = view.detail_line
    if not line:
        return None
    return Text(line, style=view.style)


def _workspace_retention_header_callout(agent: Agent) -> Text | None:
    """Render a compact terminal workspace hold marker in the agent header."""
    retention = getattr(agent, "workspace_retention", None)
    if retention is None:
        return None
    return Text("Workspace held: stranded work", style="bold #FFAF00")


def _stranded_header_callout(agent: Agent) -> Text | None:
    """Render a warm stranded verdict in the agent detail header."""
    from time import time

    from sase.ace.tui.models.agent_stranded import (
        agent_stranded_view,
        cached_stranded_report_for_agent,
    )
    from sase.bead.stranded_presentation import (
        STRANDED_BREADCRUMB_STYLE,
        STRANDED_GLYPH,
        STRANDED_LEAF_STYLE,
        blocked_sentence,
        stranded_age_label,
        stranded_cause_sentence,
    )

    verdict = agent_stranded_view(agent).verdict
    if verdict is None or verdict.state not in {"stranded", "blocked"}:
        return None
    report = cached_stranded_report_for_agent(agent)
    now = report.generated_at if report is not None else time()
    age = stranded_age_label(verdict.since, now)
    line = Text()
    style = (
        STRANDED_LEAF_STYLE
        if verdict.state == "stranded"
        else STRANDED_BREADCRUMB_STYLE
    )
    line.append(f"{STRANDED_GLYPH} ", style=style)
    if verdict.state == "stranded":
        line.append("STRANDED", style=STRANDED_LEAF_STYLE)
        if age:
            line.append(f" {age}", style=STRANDED_LEAF_STYLE)
        last_turn = (verdict.last_turn or "").rsplit("--", 1)[-1]
        if last_turn:
            line.append(f" · --{last_turn}", style=STRANDED_LEAF_STYLE)
        line.append(f" {stranded_cause_sentence(verdict)}", style=STRANDED_LEAF_STYLE)
    else:
        line.append("blocked", style=STRANDED_BREADCRUMB_STYLE)
        if age:
            line.append(f" {age}", style=STRANDED_BREADCRUMB_STYLE)
        sentence = blocked_sentence(verdict).removeprefix("blocked ").lstrip()
        if sentence:
            line.append(f" {sentence}", style=STRANDED_BREADCRUMB_STYLE)
    line.append(" · ⏎ resolve", style=style)
    return line


def _build_named_proc_compact_lines(agent: Agent) -> Text:
    """Build the two-row compact identity for one named-proc document."""
    first: list[Text] = [_name_chip(agent)]
    if agent.cl_name and agent.cl_name != "proc":
        project = Text()
        project.append(
            agent.project_display_name or humanize_cl_name(agent.cl_name),
            style="#00D7AF",
        )
        first.append(project)

    second: list[Text] = []
    if agent.monitor_cwd:
        cwd = Text()
        cwd.append(_shorten_cwd(agent.monitor_cwd), style="#D7D7FF")
        second.append(cwd)
    activity_chip = _activity_chip(agent)
    if activity_chip is not None:
        second.append(activity_chip)
    tool_runs_chip = _tool_runs_chip(agent, None)
    if tool_runs_chip is not None:
        second.append(tool_runs_chip)

    second_row = chips_row(second) if second else _fallback_context_line(agent)
    return compact_text(chips_row(first), second_row)


def build_tribe_compact_lines(
    *,
    snapshot: AgentTribeSummarySnapshot,
    fold_level: FoldLevel,
) -> Text:
    """Build the two-row compact identity for one tribe document."""
    first = Text()
    first.append(
        snapshot.label,
        style=tribe_identity_style(snapshot.panel_key, bold=True),
    )
    first.append(" ", style="")
    first.append(
        snapshot.status,
        style=_TRIBE_STATUS_STYLES.get(snapshot.status_bucket, "bold"),
    )
    count_chip = format_agent_count_chip(
        stopped=snapshot.counts.stopped,
        running=snapshot.counts.running,
        monitoring=snapshot.counts.monitoring,
        queued=snapshot.counts.queued,
        waiting=snapshot.counts.waiting,
        failed=snapshot.counts.failed,
        unread=snapshot.counts.unread,
        done=snapshot.counts.done,
    )
    if count_chip.cell_len:
        first.append(" ", style="")
        first.append_text(count_chip)

    composition: list[str] = []
    if snapshot.clan_count:
        composition.append(
            f"{snapshot.clan_count} clan{'s' if snapshot.clan_count != 1 else ''}"
        )
    if snapshot.session_count:
        composition.append(
            f"{snapshot.session_count} "
            f"session{'s' if snapshot.session_count != 1 else ''}"
        )
    composition.append(
        f"{snapshot.lane_count} lane{'s' if snapshot.lane_count != 1 else ''}"
    )
    if snapshot.nested_count:
        composition.append(f"{snapshot.nested_count} nested")
    second = Text()
    second.append(" · ".join(composition), style="")
    second.append(" · ", style=CHIP_SEPARATOR_STYLE)
    second.append(snapshot.runtime_span, style="bold #BCBCBC")
    second.append(" · ", style=CHIP_SEPARATOR_STYLE)
    second.append_text(fold_chip(fold_level, TRIBE_FOLD_SCALE))
    return compact_text(
        chips_row([first]),
        chips_row([second]),
    )


def build_workflow_compact_lines(*, agent: Agent) -> Text:
    """Build the two-row compact identity for one workflow document."""
    first: list[Text] = []
    name = Text()
    name.append(agent.workflow or "unknown", style="#AF87D7 bold")
    first.append(name)
    model_value = model_value_text(
        agent.model,
        agent.llm_provider,
        agent.reasoning_effort,
        agent.model_alias,
    )
    if model_value is not None:
        first.append(model_value)

    second: list[Text] = []
    status = Text()
    status.append(
        agent.display_status,
        style=WORKFLOW_STATUS_STYLES.get(agent.status, "#D7D7FF"),
    )
    second.append(status)
    activity_chip = _activity_chip(agent)
    if activity_chip is not None:
        second.append(activity_chip)

    second_row = chips_row(second) if second else _fallback_context_line(agent)
    return compact_text(chips_row(first), second_row)


__all__ = [
    "CHIP_SEPARATOR_STYLE",
    "build_agent_compact_lines",
    "build_hijack_header_callout",
    "build_tribe_compact_lines",
    "build_workflow_compact_lines",
    "chips_row",
    "compact_text",
    "fold_chip",
]
