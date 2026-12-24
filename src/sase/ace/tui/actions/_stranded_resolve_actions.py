"""Continue, Escalate, or Close a stranded bead from Agents Enter or Beads ``w``."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING, Any

from sase.ace.tui.models.agent_stranded import (
    cached_stranded_report,
    force_stranded_refresh,
)
from sase.ace.tui.models.stranded_resolve import (
    StrandedResolveResult,
    StrandedResolveView,
    build_stranded_resolve_view,
    stranded_continue_prompt,
)
from sase.ace.tui.util.pump_tasks import spawn_pump_free_task
from sase.agent.strand_escalation_launch import already_escalated_reason
from sase.core.stranded_work_facade import StrandedWorkVerdict

if TYPE_CHECKING:
    from sase.ace.tui.modals.bead_close_modal import BeadCloseResult
    from sase.bead.model import Issue


def open_stranded_resolve_modal(app: Any, project: str, bead_id: str) -> None:
    """Mount the resolve modal from the warm cache. No disk I/O."""
    view = build_stranded_resolve_view(project, bead_id)
    if view is None:
        notify = getattr(app, "notify", None)
        if callable(notify):
            notify("Stranded work is still loading", severity="warning")
        return
    view = _apply_warm_escalate_hints(app, view)
    from sase.ace.tui.modals.stranded_resolve_modal import StrandedResolveModal

    def dismissed(result: StrandedResolveResult | None) -> None:
        if result is None:
            return
        if result.choice == "continue":
            _continue_stranded_leaf(app, result.project, result.leaf_id)
            return
        if result.choice == "escalate":
            _escalate_stranded_leaf(app, result.project, result.leaf_id)
            return
        _close_stranded_leaf(app, result.project, result.leaf_id)

    modal = StrandedResolveModal(view)
    app.push_screen(modal, dismissed)
    _schedule_escalate_enrich(app, modal, view)


def schedule_stranded_resolve_refresh(app: Any, project: str) -> None:
    """Expire the TTL and schedule Agents plus Beads stranded warmups."""
    force_stranded_refresh(project)
    schedule = getattr(app, "_schedule_bead_confirmation_warmup", None)
    if callable(schedule):
        schedule(source="stranded_resolve", stranded_project=project)
    pane_getter = getattr(app, "_beads_pane", None)
    pane = pane_getter() if callable(pane_getter) else None
    if pane is None:
        return
    refresh = getattr(pane, "_schedule_stranded_refresh", None)
    if callable(refresh):
        refresh(force=True)


def _apply_warm_escalate_hints(
    app: Any, view: StrandedResolveView
) -> StrandedResolveView:
    """Copy already-escalated lineage from loaded agents. No disk I/O."""
    leaves = []
    for leaf in view.leaves:
        rung = leaf.already_escalated_rung
        disabled = leaf.escalate_disabled_reason
        if leaf.last_turn:
            agent = _find_loaded_agent(app, leaf.last_turn)
            lineage = getattr(agent, "escalation_lineage", None) if agent else None
            if isinstance(lineage, Mapping):
                trigger = lineage.get("trigger")
                value = lineage.get("to_rung")
                if (
                    isinstance(trigger, str)
                    and trigger.strip() == "strand"
                    and isinstance(value, str)
                    and value.strip()
                ):
                    rung = value.strip()
                    disabled = disabled or already_escalated_reason(rung)
        leaves.append(
            replace(
                leaf,
                already_escalated_rung=rung,
                escalate_disabled_reason=disabled,
            )
        )
    return replace(view, leaves=tuple(leaves))


def _enrich_escalate_view(view: StrandedResolveView) -> StrandedResolveView:
    """Fill disable reasons from the ledger and last-turn rank. Disk I/O."""
    from sase.agent.strand_escalation_manual import plan_manual_strand_escalation

    snapshot = cached_stranded_report(view.project)
    by_id: dict[str, StrandedWorkVerdict] = {}
    if snapshot is not None:
        by_id = {item.bead_id: item for item in snapshot.report.verdicts}
    floor = view.strand_floor
    leaves = []
    for leaf in view.leaves:
        verdict = by_id.get(leaf.bead_id)
        if verdict is None:
            leaves.append(leaf)
            continue
        plan = plan_manual_strand_escalation(view.project, verdict)
        if plan.strand_floor:
            floor = plan.strand_floor
        leaves.append(
            replace(
                leaf,
                escalate_disabled_reason=plan.disabled_reason,
                already_escalated_rung=plan.already_escalated_rung,
            )
        )
    return replace(view, leaves=tuple(leaves), strand_floor=floor)


def _schedule_escalate_enrich(
    app: Any,
    modal: Any,
    view: StrandedResolveView,
) -> None:
    """Refresh Escalate disable reasons off the message pump."""

    async def _run() -> None:
        enriched = await asyncio.to_thread(_enrich_escalate_view, view)
        replace_view = getattr(modal, "replace_view", None)
        if callable(replace_view):
            replace_view(enriched)

    spawn_pump_free_task(
        app,
        _run(),
        name="sase-stranded-escalate-enrich",
        registry_attr="_stranded_resolve_async_tasks",
    )


def _verdict_for_leaf(project: str, leaf_id: str) -> StrandedWorkVerdict | None:
    snapshot = cached_stranded_report(project)
    if snapshot is None:
        return None
    for item in snapshot.report.verdicts:
        if item.bead_id == leaf_id:
            return item
    return None


def _escalate_stranded_leaf(app: Any, project: str, leaf_id: str) -> None:
    async def _run() -> None:
        outcome = await asyncio.to_thread(_escalate_compute, project, leaf_id)
        _finish_escalate(app, project, outcome)

    task = spawn_pump_free_task(
        app,
        _run(),
        name="sase-stranded-escalate",
        registry_attr="_stranded_resolve_async_tasks",
    )
    if task is None:
        _finish_escalate(app, project, _escalate_compute(project, leaf_id))


def _escalate_compute(project: str, leaf_id: str) -> tuple[str, str, bool]:
    from sase.agent.strand_escalation_manual import (
        ManualStrandEscalateDisabled,
        execute_manual_strand_escalation,
    )
    from sase.config import get_escalation_config

    verdict = _verdict_for_leaf(project, leaf_id)
    if verdict is None:
        return "Stranded work is no longer flagged", "warning", False
    try:
        execute_manual_strand_escalation(project, verdict)
    except ManualStrandEscalateDisabled as exc:
        return str(exc), "warning", False
    except Exception as exc:
        return f"Couldn't escalate {leaf_id}: {exc}", "warning", False
    floor = get_escalation_config().floors.strand or "the strand floor"
    return f"Escalated {leaf_id} to {floor}", "information", True


def _finish_escalate(app: Any, project: str, outcome: tuple[str, str, bool]) -> None:
    message, severity, refresh = outcome
    notify = getattr(app, "notify", None)
    if callable(notify):
        notify(message, severity=severity)
    if refresh:
        schedule_stranded_resolve_refresh(app, project)


def _continue_stranded_leaf(app: Any, project: str, leaf_id: str) -> None:
    view = build_stranded_resolve_view(project, leaf_id)
    notify = getattr(app, "notify", None)
    if view is None:
        if callable(notify):
            notify("Stranded work is no longer flagged", severity="warning")
        return
    leaf = next(
        (item for item in view.leaves if item.bead_id == leaf_id),
        view.selected_leaf,
    )
    if leaf.continue_disabled_reason or not leaf.last_turn:
        if callable(notify):
            notify(
                leaf.continue_disabled_reason or "No last turn to fork",
                severity="warning",
            )
        return
    last_turn = leaf.last_turn
    cause = leaf.cause
    session_name = None
    if leaf.session:
        from sase.core.agent_identity_facade import foreign_agent_owner_root

        if foreign_agent_owner_root(leaf.session) is None:
            session_name = leaf.session
    agent = _find_loaded_agent(app, last_turn)
    tab_name: str | None = None
    if agent is not None and session_name is None:
        candidate = getattr(agent, "agent_tab", None)
        if isinstance(candidate, str) and candidate:
            tab_name = candidate
    prepare = getattr(app, "_run_prompt_vcs_preparation", None)
    if agent is not None and callable(prepare):
        from .agents._fork_scope import (
            agent_prompt_target_scope,
            resolve_prompt_target_scope_vcs_tag,
        )

        scope = agent_prompt_target_scope(agent, last_turn, history_fallback="fork")
        agents_snapshot = tuple(getattr(app, "_agents", ()) or ())

        def on_complete(vcs_tag: str | None) -> None:
            _open_continue_prompt(
                app,
                leaf_id=leaf_id,
                last_turn=last_turn,
                cause=cause,
                vcs_tag=vcs_tag,
                tab_name=tab_name,
                session_name=session_name,
                fork_target="turn" if session_name else None,
            )

        prepare(
            lambda: resolve_prompt_target_scope_vcs_tag(scope, agents_snapshot),
            on_complete,
            worker_name="agent-stranded-continue",
            failure_message="Unable to prepare continue prompt",
        )
        schedule_stranded_resolve_refresh(app, project)
        return
    _open_continue_prompt(
        app,
        leaf_id=leaf_id,
        last_turn=last_turn,
        cause=cause,
        vcs_tag=None,
        tab_name=tab_name,
        session_name=session_name,
        fork_target="turn" if session_name else None,
    )
    schedule_stranded_resolve_refresh(app, project)


def _open_continue_prompt(
    app: Any,
    *,
    leaf_id: str,
    last_turn: str,
    cause: str,
    vcs_tag: str | None,
    tab_name: str | None,
    session_name: str | None = None,
    fork_target: str | None = None,
) -> None:
    show = getattr(app, "_show_prompt_input_bar_for_home", None)
    if not callable(show):
        notify = getattr(app, "notify", None)
        if callable(notify):
            notify("The prompt composer is unavailable", severity="warning")
        return
    show(
        initial_text=stranded_continue_prompt(
            leaf_id=leaf_id,
            last_turn=last_turn,
            cause=cause,
            vcs_tag=vcs_tag,
            tab_name=tab_name,
            session_name=session_name,
            fork_target=fork_target,
        ),
        display_name=f"continue({leaf_id})",
        history_sort_key=last_turn,
    )


def _close_stranded_leaf(app: Any, project: str, leaf_id: str) -> None:
    async def _load() -> None:
        try:
            payload = await asyncio.to_thread(
                _load_bead_close_context, project, leaf_id
            )
        except Exception as exc:
            notify = getattr(app, "notify", None)
            if callable(notify):
                notify(f"Couldn't load {leaf_id}: {exc}", severity="warning")
            return
        _finish_close_load(app, project, leaf_id, payload)

    task = spawn_pump_free_task(
        app,
        _load(),
        name="sase-stranded-close-load",
        registry_attr="_stranded_resolve_async_tasks",
    )
    if task is not None:
        return
    try:
        payload = _load_bead_close_context(project, leaf_id)
    except Exception as exc:
        notify = getattr(app, "notify", None)
        if callable(notify):
            notify(f"Couldn't load {leaf_id}: {exc}", severity="warning")
        return
    _finish_close_load(app, project, leaf_id, payload)


def _finish_close_load(
    app: Any,
    project: str,
    leaf_id: str,
    payload: tuple[Issue, tuple[str, ...], str] | None,
) -> None:
    notify = getattr(app, "notify", None)
    if payload is None:
        if callable(notify):
            notify(f"Couldn't load {leaf_id}", severity="warning")
        return
    issue, descendants, workspace = payload
    from sase.ace.tui.modals.bead_close_modal import BeadCloseModal

    from ._artifacts_beads_mutations import find_agents_to_stop

    def dismissed(result: BeadCloseResult | None) -> None:
        if result is None:
            return
        submit = getattr(app, "_submit_bead_close", None)
        if not callable(submit):
            if callable(notify):
                notify("Close is unavailable", severity="warning")
            return
        pane_getter = getattr(app, "_beads_pane", None)
        pane = pane_getter() if callable(pane_getter) else None
        submit(issue, project, workspace, result, pane=pane)

    app.push_screen(
        BeadCloseModal(
            issue,
            unclosed_descendants=descendants,
            find_agents=partial(find_agents_to_stop, project, issue.id),
        ),
        dismissed,
    )


def _load_bead_close_context(
    project: str, bead_id: str
) -> tuple[Issue, tuple[str, ...], str] | None:
    from sase.bead.model import Status
    from sase.bead.project import BeadProject
    from sase.bead.store_locator import canonical_beads_dir_for_project

    beads_dir = canonical_beads_dir_for_project(project)
    if beads_dir is None:
        return None
    workspace = str(beads_dir.parent)
    with BeadProject(beads_dir.parent, beads_dirname=beads_dir.name) as project_store:
        issue = project_store.show(bead_id)
        issues = project_store.list_issues()
    children: dict[str, list[Issue]] = {}
    for item in issues:
        if item.parent_id:
            children.setdefault(item.parent_id, []).append(item)
    descendants: list[str] = []
    pending = list(children.get(issue.id, ()))
    while pending:
        child = pending.pop(0)
        if child.status is not Status.CLOSED:
            descendants.append(child.id)
        pending.extend(children.get(child.id, ()))
    return issue, tuple(descendants), workspace


def _find_loaded_agent(app: Any, name: str) -> Any | None:
    for bucket in (
        getattr(app, "_agents_with_children", None),
        getattr(app, "_agents", None),
    ):
        if not bucket:
            continue
        for agent in bucket:
            if getattr(agent, "agent_name", None) == name:
                return agent
    return None


__all__ = [
    "open_stranded_resolve_modal",
    "schedule_stranded_resolve_refresh",
]
