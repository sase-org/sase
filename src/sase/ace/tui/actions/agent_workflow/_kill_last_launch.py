"""``,X`` — kill and edit the most recently launched agent this session."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

from ._entry_relaunch import (
    prepare_kill_edit_agent_prompt,
    resolve_agent_identity,
    schedule_relaunch_prompt_resolution,
)
from ._kill_last_launch_deferred import (
    apply_deferred_launch_kill_on_completion,
    register_pending_launch_kill as _register_pending_launch_kill,
)
from ._kill_last_launch_targets import (
    ResolvedLaunchTargets as _ResolvedLaunchTargets,
    agent_for_launch_result as _agent_for_launch_result,
    is_gate_dismissable as _is_gate_dismissable,
    launch_result_key as _launch_result_key,
    mark_all_record_results_handled as _mark_all_record_results_handled,
    matched_agents_for_record as _matched_agents_for_record,
    notify_unresolved_launch_targets as _notify_unresolved_launch_targets,
    resolve_agents_for_record as _resolve_agents_for_record_impl,
)
from ._launch_records import (
    LaunchRecord,
    LaunchRecordState,
    begin_resolved_launch_action,
    consume_launch_record,
    discard_launch_record,
    latest_live_launch_record,
    release_resolved_launch_action,
)
from ._pending_launch import (
    cancel_pending_launch,
    call_pending_launch_from_worker,
    pending_launch_for_record,
    restore_pending_launch_prompt,
)
from ._types import RelaunchOperation, current_prompt_session
from ..navigation._agent_reveal import (
    AgentIdentity,
    prepare_agent_navigation_target,
    reveal_agent_navigation_target,
)

if TYPE_CHECKING:
    from ...models import Agent

log = logging.getLogger(__name__)


def _resolve_agents_for_record(
    app: object,
    record: LaunchRecord,
    agents: Sequence[Agent],
) -> _ResolvedLaunchTargets:
    return _resolve_agents_for_record_impl(
        app,
        record,
        agents,
        match_record_agents=_matched_agents_for_record,
    )


class KillAndEditLastLaunchMixin:
    """``,X`` entry point: kill and edit this session's last accepted launch."""

    # Declared to match AceApp so reveal assignments do not invent a None-only type.
    _current_group_key: tuple[str, ...] | None
    current_idx: int
    current_attempt_number: int | None

    def _kill_and_edit_last_launch(self) -> None:
        """Kill and edit the newest launch record this session can still target.

        Marks are ignored by design: ``,X`` always targets the most recently
        accepted launch, never the focused or marked row(s). A record whose
        rows were already killed/dismissed by hand is skipped in favor of the
        next live record. A launch still preparing (accepted but not yet
        submitted) is cancelled and its prompt restored. An in-flight launch
        restores the prompt immediately and kills the concrete results from
        the launch-completion callback.
        """
        record = latest_live_launch_record(self)
        while record is not None:
            if record.state is LaunchRecordState.PREPARING:
                if self._cancel_preparing_launch(record):
                    return
                record = latest_live_launch_record(self)
                continue
            if record.state is LaunchRecordState.KILL_PREPARING:
                self.notify(  # type: ignore[attr-defined]
                    f'Preparing relaunch for "{record.display_name}"'
                )
                return
            if record.state is LaunchRecordState.KILL_PENDING:
                self._refocus_kill_pending_launch_prompt(record)
                return
            if record.state is LaunchRecordState.RESOLVED_ACTION_PENDING:
                self._refocus_resolved_launch_action(record)
                return
            if record.state is LaunchRecordState.IN_FLIGHT:
                self._begin_inflight_deferred_kill(record)
                return
            if record.state is not LaunchRecordState.RESOLVED:
                self.notify(  # type: ignore[attr-defined]
                    f'"{record.display_name}" is still launching; '
                    "press ,X again when it appears"
                )
                return

            agents = tuple(
                getattr(self, "_agents_with_children", None)
                or getattr(self, "_agents", None)
                or ()
            )
            resolved = _resolve_agents_for_record(self, record, agents)
            if resolved.unresolved_count:
                _notify_unresolved_launch_targets(
                    self,
                    record,
                    resolved.unresolved_count,
                )
                return
            matched = list(resolved.agents)
            from ..agents._marking_kill import (
                live_decision_gate_skip_line,
                partition_live_decision_gates,
            )

            matched, live_gates = partition_live_decision_gates(matched)
            if live_gates:
                self.notify(  # type: ignore[attr-defined]
                    live_decision_gate_skip_line(len(live_gates)),
                    severity="warning",
                )
            if not matched and live_gates:
                return
            if not matched:
                if resolved.handled_count:
                    consume_launch_record(record)
                    record = latest_live_launch_record(self)
                    continue
                _notify_unresolved_launch_targets(self, record, 1)
                return

            operation = RelaunchOperation(
                f"kill-and-edit last launch {record.display_name}"
            )
            record.relaunch_operation = operation
            self._reveal_last_launch_target(matched[0].identity)
            begin_resolved_launch_action(record)

            def make_finish(target_record: LaunchRecord) -> Callable[[bool], None]:
                def callback(initiated: bool) -> None:
                    self._finish_resolved_launch_action(
                        target_record,
                        initiated=initiated,
                    )

                return callback

            finish = make_finish(record)

            if len(matched) == 1:
                self._kill_and_edit_agent(  # type: ignore[attr-defined]
                    target=matched[0],
                    on_initiated=finish,
                    relaunch_operation=operation,
                )
            else:
                self._kill_and_edit_last_launch_set(
                    matched,
                    skipped_gates=live_gates,
                    on_initiated=finish,
                    relaunch_operation=operation,
                )
            return

        self.notify(  # type: ignore[attr-defined]
            "No recent launch to kill and edit", severity="warning"
        )

    def _cancel_preparing_launch(self, record: LaunchRecord) -> bool:
        """Undo a launch that was accepted but never submitted: nothing to kill.

        Cancels the pending launch (dropping any parked barrier waiter and its
        proc row) and restores the prompt into a bar, exactly like the
        in-flight ``,X`` path but without a deferred kill. Returns ``False``
        when the record's pending launch is already gone, so the caller can
        move on to the next record.
        """
        launch = pending_launch_for_record(self, record)
        if launch is None:
            discard_launch_record(self, record)
            return False
        cancel_pending_launch(self, launch, preserve_relaunch_hold=True)
        restore_pending_launch_prompt(
            self,
            launch,
            reason=f'Cancelled launch of "{record.display_name}"',
            explicit=True,
        )
        return True

    def _begin_inflight_deferred_kill(self, record: LaunchRecord) -> None:
        """Restore the prompt now; prepare holds off-thread before scheduling kill."""
        operation = record.relaunch_operation
        if operation is None:
            operation = RelaunchOperation(
                f"kill-and-edit pending launch {record.display_name}"
            )
        record.relaunch_operation = operation
        prior_session = current_prompt_session(self)
        if prior_session is not None and prior_session.relaunch_operation is operation:
            # Retire any prior bar sharing this operation *before* restoring
            # the record's holds to ``editing``; otherwise mounting the new
            # bar later would unmount the old one and release the restored
            # holds too.
            unmount = getattr(self, "_unmount_prompt_bar", None)
            if callable(unmount):
                unmount()
        record.state = LaunchRecordState.KILL_PREPARING
        cancel_event = threading.Event()
        cancel_events = getattr(self, "_relaunch_hold_prepare_cancel_events", None)
        if not isinstance(cancel_events, dict):
            cancel_events = {}
            self._relaunch_hold_prepare_cancel_events = cancel_events  # type: ignore[attr-defined]
        cancel_events[operation.operation_id] = cancel_event

        def prepare_holds() -> None:
            from sase.bead.relaunch_hold import (
                acquire_relaunch_bead_holds,
                relaunch_hold_targets_for_prompts,
                restore_relaunch_holds_to_editing,
            )

            try:
                restore_relaunch_holds_to_editing(
                    operation.operation_id,
                    proc_ids=record.proc_ids,
                )
                hold_prompts = tuple(record.submitted_prompts.values()) or (
                    record.prompt,
                )
                if not cancel_event.is_set():
                    hold_targets = relaunch_hold_targets_for_prompts(
                        record.context.project_file,
                        hold_prompts,
                    )
                    acquire_relaunch_bead_holds(
                        operation.operation_id,
                        hold_targets,
                    )
                if cancel_event.is_set():
                    from sase.bead.relaunch_hold import release_relaunch_holds

                    release_relaunch_holds(
                        operation.operation_id,
                        phase_filter=("editing",),
                        settle_ttl_seconds=None,
                    )
            except Exception:  # noqa: BLE001 - the hold is best-effort.
                log.debug("Unable to prepare in-flight relaunch hold", exc_info=True)
            finally:
                call_pending_launch_from_worker(
                    self,
                    self._finish_inflight_hold_preparation,
                    record,
                    operation,
                    cancel_event,
                )

        run_worker = getattr(self, "run_worker", None)
        if not callable(run_worker):
            # Narrow mixin unit tests do not have Textual worker infrastructure.
            prepare_holds()
        else:
            try:
                run_worker(
                    prepare_holds,
                    name=f"inflight-relaunch-hold:{operation.operation_id}",
                    thread=True,
                    exclusive=False,
                    group=f"inflight-relaunch-hold:{operation.operation_id}",
                )
            except Exception:
                prepare_holds()
        self.notify(  # type: ignore[attr-defined]
            f'Will kill "{record.display_name}" when its launch finishes'
        )

    def _finish_inflight_hold_preparation(
        self,
        record: LaunchRecord,
        operation: RelaunchOperation,
        cancel_event: threading.Event,
    ) -> None:
        """Register the deferred kill after its hold file is ready."""
        cancel_events = getattr(self, "_relaunch_hold_prepare_cancel_events", None)
        if isinstance(cancel_events, dict):
            if cancel_events.get(operation.operation_id) is cancel_event:
                cancel_events.pop(operation.operation_id, None)
        if record.state is not LaunchRecordState.KILL_PREPARING:
            return
        if cancel_event.is_set():
            record.state = LaunchRecordState.IN_FLIGHT
            return
        self._mount_inflight_launch_prompt(record, relaunch_operation=operation)
        _register_pending_launch_kill(self, record, operation=operation)

    def _refocus_kill_pending_launch_prompt(self, record: LaunchRecord) -> None:
        """Re-focus the restored prompt; never advance to an older record."""
        session = current_prompt_session(self)
        operation = record.relaunch_operation
        mounted = getattr(self, "_mounted_prompt_bar", None)
        bar = mounted() if callable(mounted) else None
        if (
            bar is not None
            and session is not None
            and session.relaunch_operation is operation
        ):
            focus = getattr(bar, "focus", None)
            if callable(focus):
                focus()
            return
        if operation is None:
            operation = RelaunchOperation(
                f"kill-and-edit pending launch {record.display_name}"
            )
            record.relaunch_operation = operation
        self._mount_inflight_launch_prompt(record, relaunch_operation=operation)

    def _refocus_resolved_launch_action(self, _record: LaunchRecord) -> None:
        """Keep a pending resolved action pinned to its launch record."""
        screen = getattr(self, "screen", None)
        focus = getattr(screen, "focus", None)
        if callable(focus):
            focus()

    def _finish_resolved_launch_action(
        self, record: LaunchRecord, *, initiated: bool
    ) -> None:
        """Consume only resolved records whose kill/dismiss action started."""
        if record.state is not LaunchRecordState.RESOLVED_ACTION_PENDING:
            return
        if initiated:
            _mark_all_record_results_handled(record)
            consume_launch_record(record)
            return
        release_resolved_launch_action(record)

    def _mount_inflight_launch_prompt(
        self,
        record: LaunchRecord,
        *,
        relaunch_operation: RelaunchOperation,
    ) -> None:
        """Seed the edit/relaunch prompt from the in-flight record's snapshot."""
        ctx = record.context
        if len(record.proc_ids) > 1:
            prompts = [
                record.submitted_prompts.get(proc_id, record.prompt)
                for proc_id in record.proc_ids
            ]
            self._edit_and_relaunch_agents_bulk(  # type: ignore[attr-defined]
                prompts,
                ctx.project_file,
                ctx.cl_name,
                ctx.is_project_agent,
                relaunch_operation=relaunch_operation,
            )
            return
        self._edit_and_relaunch_agent(  # type: ignore[attr-defined]
            record.prompt,
            ctx.project_file,
            ctx.cl_name,
            ctx.is_project_agent,
            relaunch_operation=relaunch_operation,
        )

    def _reveal_last_launch_target(self, target_identity: AgentIdentity) -> None:
        """Best-effort reveal of the first kill-and-edit target row.

        A missed reveal (ambiguous/filtered/gone target, or any error from
        the navigation machinery) only means the row does not scroll into
        view before the kill/dismiss + prompt-bar flow runs; it is not fatal
        to the action itself, so failures are swallowed rather than raised.
        A tab already switched before the error must still be restored, so
        the previous tab is tracked outside the try body.
        """
        from ..agents._agent_tab_jump import (
            ensure_agent_tab_for_identity,
            restore_agent_tab,
        )

        previous_tab = None
        try:
            plan, _failure = prepare_agent_navigation_target(
                self, target_identity, require_current=False
            )
            if plan is None:
                return
            previous_tab = ensure_agent_tab_for_identity(self, target_identity)
            outcome = reveal_agent_navigation_target(self, plan)
            reveal = outcome.result
            if reveal is None:
                restore_agent_tab(self, previous_tab)
                return
            panel_group = getattr(self, "_panel_group", None)
            if panel_group is not None:
                panel_group.focused_idx = reveal.panel_idx
            self._current_group_key = None
            self.current_idx = reveal.target_idx
            if hasattr(self, "current_attempt_number"):
                self.current_attempt_number = None
            refresh = getattr(self, "_refresh_agents_display", None)
            if callable(refresh):
                refresh()
        except Exception:
            log.debug("Failed to reveal ,X last-launch target", exc_info=True)
            if previous_tab is not None:
                restore_agent_tab(self, previous_tab)

    def _kill_and_edit_last_launch_set(
        self,
        agents: list[Agent],
        *,
        skipped_gates: Sequence[Agent] = (),
        on_initiated: Callable[[bool], None] | None = None,
        relaunch_operation: RelaunchOperation | None = None,
    ) -> None:
        """Kill/dismiss a resolved record's rows after one confirmation, then edit.

        Mirrors :meth:`AgentMarkedKillMixin._bulk_kill_marked_agents_and_edit`
        (same prompt resolution, confirmation rule, and relaunch-barrier
        machinery) but sources its agent set from a launch record's joined
        rows instead of the marked set.
        """
        if relaunch_operation is None:
            relaunch_operation = RelaunchOperation(
                f"kill-and-edit last launch ({len(agents)} agent(s))"
            )
        identities = tuple(agent.identity for agent in agents)
        agents_snapshot = tuple(
            getattr(self, "_agents_with_children", None)
            or getattr(self, "_agents", None)
            or ()
        )
        finished = False

        def finish(initiated: bool) -> None:
            nonlocal finished
            if finished:
                return
            finished = True
            if on_initiated is not None:
                on_initiated(initiated)

        def resolve_prompts() -> list[str | None]:
            return [
                prepare_kill_edit_agent_prompt(agent, agents_snapshot)
                for agent in agents
            ]

        def on_prompts_resolved(resolved: list[str | None]) -> None:
            current_candidates = [
                resolve_agent_identity(self, identity) for identity in identities
            ]
            if any(agent is None for agent in current_candidates):
                self.notify(  # type: ignore[attr-defined]
                    "A launched agent is no longer available; nothing killed",
                    severity="warning",
                )
                finish(False)
                return
            resolved_agents = [
                agent for agent in current_candidates if agent is not None
            ]
            from ..agents._marking_kill import (
                filter_live_decision_gate_pairs,
                live_decision_gate_skip_line,
            )

            present_agents, resolved_values, became_live = (
                filter_live_decision_gate_pairs(resolved_agents, resolved)
            )
            if became_live:
                self.notify(  # type: ignore[attr-defined]
                    live_decision_gate_skip_line(len(became_live)),
                    severity="warning",
                )
            if not present_agents:
                finish(False)
                return
            identities_now = tuple(agent.identity for agent in present_agents)
            missing = sum(prompt is None for prompt in resolved_values)
            if missing:
                suffix = "s" if missing != 1 else ""
                self.notify(  # type: ignore[attr-defined]
                    f"{missing} launched agent{suffix} missing a prompt; "
                    "nothing killed",
                    severity="warning",
                )
                finish(False)
                return

            prompts = [prompt for prompt in resolved_values if prompt is not None]

            def on_confirm(
                _killable: list[Agent],
                _dismissable: list[Agent],
                _proc_stops: list[Agent] | None = None,
                _gate_cancels: list[Agent] | None = None,
            ) -> None:
                confirmed_candidates = [
                    resolve_agent_identity(self, identity)
                    for identity in identities_now
                ]
                if any(agent is None for agent in confirmed_candidates):
                    self.notify(  # type: ignore[attr-defined]
                        "A launched agent is no longer available; nothing killed",
                        severity="warning",
                    )
                    finish(False)
                    return
                present_confirmed = [
                    agent for agent in confirmed_candidates if agent is not None
                ]
                from ..agents._core import DISMISSABLE_STATUSES
                from ..agents._marking_kill import (
                    filter_live_decision_gate_pairs,
                    gate_is_waiting,
                    live_decision_gate_skip_line,
                )
                from sase.procs import ACTIVE_PROC_STATUSES

                exact_agents, confirmed_prompts, newly_live = (
                    filter_live_decision_gate_pairs(present_confirmed, prompts)
                )
                if newly_live:
                    self.notify(  # type: ignore[attr-defined]
                        live_decision_gate_skip_line(len(newly_live)),
                        severity="warning",
                    )
                if not exact_agents:
                    finish(False)
                    return
                exact_prompts = [
                    prompt for prompt in confirmed_prompts if isinstance(prompt, str)
                ]
                if len(exact_prompts) != len(exact_agents):
                    self.notify(  # type: ignore[attr-defined]
                        "A launched agent is missing a prompt; nothing killed",
                        severity="warning",
                    )
                    finish(False)
                    return
                exact_first = exact_agents[0]
                proc_stops = [
                    agent
                    for agent in exact_agents
                    if getattr(agent, "is_named_proc", False)
                    and agent.proc_status in ACTIVE_PROC_STATUSES
                ]
                gate_cancels = [
                    agent for agent in exact_agents if gate_is_waiting(agent)
                ]
                member_ids = {agent.identity for agent in [*proc_stops, *gate_cancels]}
                killable = [
                    agent
                    for agent in exact_agents
                    if agent.identity not in member_ids
                    and not getattr(agent, "is_gate", False)
                    and agent.pid is not None
                    and agent.status not in DISMISSABLE_STATUSES
                ]
                dismissable = [
                    agent
                    for agent in exact_agents
                    if agent.identity not in member_ids
                    and (
                        agent.status in DISMISSABLE_STATUSES
                        or (agent.pid is None and not getattr(agent, "is_gate", False))
                        or _is_gate_dismissable(agent)
                    )
                ]

                def mount_prompt_stack() -> None:
                    self._edit_and_relaunch_agents_bulk(  # type: ignore[attr-defined]
                        exact_prompts,
                        exact_first.project_file,
                        exact_first.cl_name,
                        exact_first.is_project_agent,
                        relaunch_operation=relaunch_operation,
                    )

                from ._relaunch_barrier import (
                    open_relaunch_cleanup_barrier,
                    settle_relaunch_cleanup_barrier,
                )

                barrier = open_relaunch_cleanup_barrier(
                    self,
                    f"kill-and-edit last launch ({len(exact_agents)} agent(s))",
                    operation=relaunch_operation,
                )
                settle: Callable[[], None] = lambda: settle_relaunch_cleanup_barrier(  # noqa: E731
                    self, barrier
                )
                from sase.bead.relaunch_hold import (
                    acquire_relaunch_bead_holds,
                    release_relaunch_holds,
                    relaunch_hold_target_for_agent,
                )

                targets = [
                    target
                    for agent, prompt in zip(exact_agents, exact_prompts, strict=True)
                    if (target := relaunch_hold_target_for_agent(agent, prompt))
                    is not None
                ]
                acquire_relaunch_bead_holds(relaunch_operation.operation_id, targets)
                if proc_stops or gate_cancels:
                    killed = self._do_bulk_kill_agents(  # type: ignore[attr-defined]
                        killable,
                        dismissable,
                        proc_stops,
                        gate_cancels,
                        on_settled=settle,
                    )
                else:
                    killed = self._do_bulk_kill_agents(  # type: ignore[attr-defined]
                        killable, dismissable, on_settled=settle
                    )
                if not killed:
                    release_relaunch_holds(relaunch_operation.operation_id)
                    settle()
                    finish(False)
                    return
                finish(True)
                mount_prompt_stack()

            self._present_bulk_kill_modal(  # type: ignore[attr-defined]
                [*present_agents, *skipped_gates, *became_live],
                on_confirm=on_confirm,
                on_cancel=lambda: finish(False),
            )

        schedule_relaunch_prompt_resolution(
            self,
            resolve_prompts,
            on_prompts_resolved,
            worker_name="last-launch-relaunch-prompts",
            failure_message="Unable to prepare last-launch relaunch prompts",
            on_error=lambda: finish(False),
        )


__all__ = [
    "KillAndEditLastLaunchMixin",
    "apply_deferred_launch_kill_on_completion",
]
