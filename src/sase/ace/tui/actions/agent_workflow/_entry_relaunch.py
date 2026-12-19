"""Agent edit/relaunch entry points."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from sase.ace.patch.project_spec_path import preferred_project_spec_path
from sase.core.paths import sase_projects_dir
from sase.plan_chain import agent_session_parallel_value, agent_session_value
from sase.project_display_names import humanize_cl_name, humanize_vcs_refs_in_text

from ._entry_name_prompts import (
    KillAndEditPromptError,
    prepare_kill_and_edit_prompt,
    prompt_facing_agent_name,
)
from ._types import (
    PromptContext,
    PromptOrigin,
    RelaunchOperation,
    begin_prompt_session,
)

if TYPE_CHECKING:
    from ...models import Agent

log = logging.getLogger(__name__)


def prepare_kill_edit_agent_prompt(
    agent: Agent,
    agents: Sequence[Agent],
) -> str | None:
    """Resolve and rewrite one exact agent relaunch prompt."""
    from ...models.artifact_files import get_restartable_prompt_content

    if not _agent_is_restartable(agent):
        return None
    raw_prompt = get_restartable_prompt_content(agent, agents)
    if raw_prompt is None:
        return None

    is_agent_session_root = bool(getattr(agent, "is_agent_session_root_entry", False))
    agent_session_name: str | None = None
    agent_session = agent_session_value(agent)
    role_suffix = getattr(agent, "role_suffix", None)
    serial_agent_session_member = bool(
        agent_session and not agent_session_parallel_value(agent) and role_suffix
    )
    if serial_agent_session_member or is_agent_session_root:
        agent_session_name = _kill_edit_agent_session_reference_name(
            agent, agent_session
        )
    return prepare_kill_and_edit_prompt(
        raw_prompt,
        agent.agent_name,
        agent_session_name=agent_session_name,
        role_suffix=role_suffix,
        phase_bead_id=getattr(agent, "phase_bead_id", None),
        is_agent_session_root=is_agent_session_root,
    )


def _kill_edit_agent_session_reference_name(
    agent: object,
    agent_session: str | None,
) -> str | None:
    presenter = getattr(agent, "presented_agent_session_reference_name", None)
    if callable(presenter):
        presented = presenter()
        if presented:
            return presented
    if agent_session:
        return prompt_facing_agent_name(agent_session)
    return None


def schedule_relaunch_prompt_resolution(
    owner: object,
    resolver: Callable[[], Any],
    on_complete: Callable[[Any], None],
    *,
    worker_name: str,
    failure_message: str,
    on_error: Callable[[], None] | None = None,
) -> None:
    """Resolve disk-backed relaunch prompts off the Textual event loop."""

    def notify_failure(exc: BaseException) -> None:
        log.exception("Failed to prepare relaunch prompt")
        owner.notify(  # type: ignore[attr-defined]
            _relaunch_prompt_failure_message(failure_message, exc),
            severity="error",
        )
        if on_error is not None:
            on_error()

    run_worker = getattr(owner, "run_worker", None)
    if not callable(run_worker):
        # Narrow mixin unit tests do not have Textual worker infrastructure.
        try:
            on_complete(resolver())
        except Exception as exc:
            notify_failure(exc)
        return

    async def prepare_prompt() -> None:
        try:
            result = await asyncio.to_thread(resolver)
        except Exception as exc:
            notify_failure(exc)
            return
        on_complete(result)

    worker_coro = prepare_prompt()
    try:
        run_worker(
            cast(Any, worker_coro),
            name=worker_name,
            group="agent-relaunch-prompt",
            exclusive=True,
        )
    except Exception as exc:
        worker_coro.close()
        notify_failure(exc)


def _relaunch_prompt_failure_message(failure_message: str, exc: BaseException) -> str:
    if isinstance(exc, KillAndEditPromptError):
        return str(exc)
    detail = str(exc).strip()
    if detail:
        return f"{failure_message}: {detail}"
    return failure_message


def resolve_agent_identity(owner: object, identity: object) -> Agent | None:
    """Re-resolve a captured row identity after asynchronous prompt loading."""
    agents = getattr(owner, "_agents_with_children", None)
    if agents is not None:
        return next(
            (
                agent
                for agent in agents
                if getattr(agent, "identity", agent) == identity
            ),
            None,
        )
    selected = owner._get_selected_agent()  # type: ignore[attr-defined]
    return (
        selected
        if selected is not None and getattr(selected, "identity", selected) == identity
        else None
    )


def _agent_is_restartable(agent: object) -> bool:
    return bool(getattr(agent, "restartable", True))


def _restart_block_message(agent: object) -> str:
    missing = getattr(agent, "missing_requirements", None) or ()
    if missing:
        return "This archive record is not restartable: missing " + ", ".join(
            str(item) for item in missing
        )
    return "This archive record is not restartable"


class EntryRelaunchMixin:
    """Mixin providing agent retry and edit/relaunch entry points."""

    _prompt_context: PromptContext | None

    if TYPE_CHECKING:

        def _rewrite_retry_prompt_name(
            self,
            raw_prompt: str,
            retry_name: str,
            *,
            current_agent_name: str | None = None,
        ) -> str: ...

    def _retry_edit_agent(self) -> None:
        """Show the selected agent's prompt in the prompt input bar for re-launch.

        Like :meth:`_kill_and_edit_agent` but without killing or dismissing
        the existing agent.  The user can press ``Ctrl+G`` to open their
        editor from the prompt input bar.
        """
        agent = self._get_selected_agent()  # type: ignore[attr-defined]
        if agent is None:
            self.notify("No agent selected", severity="warning")  # type: ignore[attr-defined]
            return
        if not _agent_is_restartable(agent):
            self.notify(_restart_block_message(agent), severity="warning")  # type: ignore[attr-defined]
            return

        raw_prompt = agent.get_raw_prompt_content()

        if raw_prompt is None:
            self.notify("No prompt found for this agent", severity="warning")  # type: ignore[attr-defined]
            return

        if agent.agent_name:
            try:
                from sase.agent.names import allocate_retry_name
                from sase.plan_chain import AGENT_SESSION_SEPARATOR, agent_session_base

                retry_source_name = prompt_facing_agent_name(agent.agent_name)
                if AGENT_SESSION_SEPARATOR in retry_source_name:
                    retry_source_name = (
                        agent_session_base(retry_source_name) or retry_source_name
                    )
                retry_name = prompt_facing_agent_name(
                    allocate_retry_name(retry_source_name)
                )
                raw_prompt = self._rewrite_retry_prompt_name(
                    raw_prompt,
                    retry_name,
                    current_agent_name=retry_source_name,
                )
            except Exception:
                self.notify(  # type: ignore[attr-defined]
                    "Could not allocate retry name; using original prompt",
                    severity="warning",
                )

        from sase.ace.tui.models.agent import is_generated_relaunch_source

        self._edit_and_relaunch_agent(
            raw_prompt,
            agent.project_file,
            agent.cl_name,
            agent.is_project_agent,
            prompt_origin=(
                "generated" if is_generated_relaunch_source(agent) else "typed"
            ),
        )

    def _kill_and_edit_agent(
        self,
        target: Agent | None = None,
        *,
        on_initiated: Callable[[bool], None] | None = None,
        relaunch_operation: RelaunchOperation | None = None,
    ) -> None:
        """Kill *target* (or the selected agent), then edit its prompt.

        Reads the agent's raw macro content, kills the agent (with
        confirmation if running), and shows the prompt in the prompt input
        bar for editing.  The user can press ``Ctrl+G`` to open their
        editor, or submit directly from the bar.

        Args:
            target: An explicit row to act on (the ``,X`` last-launch path),
                skipping row selection. ``None`` keeps the ``,x`` default of
                acting on the currently focused row.
        """
        if target is None:
            from ..agents._archive_actions import guard_archive_live_action

            if guard_archive_live_action(self, "kill_and_edit"):
                if on_initiated is not None:
                    on_initiated(False)
                return
        agent = target if target is not None else self._get_selected_agent()  # type: ignore[attr-defined]
        if agent is None:
            self.notify("No agent selected", severity="warning")  # type: ignore[attr-defined]
            if on_initiated is not None:
                on_initiated(False)
            return
        from ..agents._marking_kill import gate_decision_is_live

        if gate_decision_is_live(agent):
            self.notify(  # type: ignore[attr-defined]
                "Gate is waiting for a decision", severity="warning"
            )
            if on_initiated is not None:
                on_initiated(False)
            return
        if relaunch_operation is None:
            relaunch_operation = RelaunchOperation(
                f"kill-and-edit {agent.display_name}"
            )
        if getattr(agent, "is_clan_container", False):
            label = (
                getattr(agent, "presented_agent_name", None)
                or getattr(agent, "agent_clan", None)
                or "clan"
            )
            self.notify(  # type: ignore[attr-defined]
                f"'{label}' is a clan container; mark its members and use "
                ",x on the marked set instead.",
                severity="warning",
            )
            if on_initiated is not None:
                on_initiated(False)
            return
        if not _agent_is_restartable(agent):
            self.notify(_restart_block_message(agent), severity="warning")  # type: ignore[attr-defined]
            if on_initiated is not None:
                on_initiated(False)
            return

        identity = getattr(agent, "identity", agent)
        agents_snapshot = tuple(
            getattr(self, "_agents_with_children", None)
            or getattr(self, "_agents", None)
            or (agent,)
        )
        from sase.ace.tui.models.agent import is_generated_relaunch_source

        prompt_origin: PromptOrigin = (
            "generated" if is_generated_relaunch_source(agent) else "typed"
        )

        def on_prompt_resolved(raw_prompt: str | None) -> None:
            current = resolve_agent_identity(self, identity)
            if current is None:
                self.notify(  # type: ignore[attr-defined]
                    "Selected agent is no longer available; nothing killed",
                    severity="warning",
                )
                if on_initiated is not None:
                    on_initiated(False)
                return
            if gate_decision_is_live(current):
                self.notify(  # type: ignore[attr-defined]
                    "Gate is waiting for a decision", severity="warning"
                )
                if on_initiated is not None:
                    on_initiated(False)
                return
            if raw_prompt is None:
                self.notify(  # type: ignore[attr-defined]
                    "No prompt found for this agent",
                    severity="warning",
                )
                if on_initiated is not None:
                    on_initiated(False)
                return
            self._finish_kill_and_edit_agent(
                current,
                identity,
                raw_prompt,
                on_initiated=on_initiated,
                relaunch_operation=relaunch_operation,
                prompt_origin=prompt_origin,
            )

        schedule_relaunch_prompt_resolution(
            self,
            lambda: prepare_kill_edit_agent_prompt(agent, agents_snapshot),
            on_prompt_resolved,
            worker_name="agent-relaunch-prompt",
            failure_message="Unable to prepare agent relaunch prompt",
            on_error=(
                (lambda: on_initiated(False)) if on_initiated is not None else None
            ),
        )

    def _finish_kill_and_edit_agent(
        self,
        agent: Agent,
        identity: object,
        raw_prompt: str,
        *,
        on_initiated: Callable[[bool], None] | None = None,
        relaunch_operation: RelaunchOperation | None = None,
        prompt_origin: PromptOrigin = "typed",
    ) -> None:
        """Apply a resolved relaunch prompt to a still-current row.

        Mount the editor immediately after optimistic cleanup. Hold the
        pending launch until persistence settles so a late bundle write
        cannot resurrect the name a replacement agent is about to reuse.
        """
        from ._relaunch_barrier import (
            open_relaunch_cleanup_barrier,
            settle_relaunch_cleanup_barrier,
        )
        from ..agents._marking_kill import gate_decision_is_live

        if relaunch_operation is None:
            relaunch_operation = RelaunchOperation(
                f"kill-and-edit {agent.display_name}"
            )

        from sase.bead.relaunch_hold import (
            acquire_relaunch_bead_holds,
            release_relaunch_holds,
            relaunch_hold_target_for_agent,
        )

        from ..agents._core import DISMISSABLE_STATUSES

        from sase.core.agent_cleanup_wire import AgentCleanupPlanWire

        def focused_plan(row: Agent) -> AgentCleanupPlanWire | None:
            planner = getattr(self, "_plan_focused_agent_cleanup", None)
            if planner is None:
                return None
            result: AgentCleanupPlanWire | None = planner(row)
            if result is None:
                raise ValueError("missing cleanup plan")
            return result

        def abort(message: str) -> None:
            self.notify(message, severity="warning")  # type: ignore[attr-defined]
            if on_initiated is not None:
                on_initiated(False)

        def initiate(current: Agent, plan: AgentCleanupPlanWire | None) -> None:
            dismiss = (
                current.status in DISMISSABLE_STATUSES or current.pid is None
            ) and not (plan and plan.kill_items)
            if (
                plan is not None
                and not plan.kill_items
                and not (dismiss and plan.dismiss_items)
            ):
                abort("Cleanup targets changed. Select the agent again.")
                return
            barrier = open_relaunch_cleanup_barrier(
                self,
                f"kill-and-edit {current.display_name}",
                operation=relaunch_operation,
            )
            settle = lambda: settle_relaunch_cleanup_barrier(self, barrier)  # noqa: E731
            target = relaunch_hold_target_for_agent(current, raw_prompt)
            acquire_relaunch_bead_holds(
                relaunch_operation.operation_id,
                (target,) if target is not None else (),
            )
            try:
                if dismiss:
                    started = self._dismiss_done_agent(current, on_settled=settle)  # type: ignore[attr-defined]
                elif plan is None:
                    started = self._do_kill_agent(current, on_settled=settle)  # type: ignore[attr-defined]
                else:
                    started = self._do_kill_agent(current, plan, on_settled=settle)  # type: ignore[attr-defined]
            except Exception:
                release_relaunch_holds(relaunch_operation.operation_id)
                settle()
                raise
            if not started:
                release_relaunch_holds(relaunch_operation.operation_id)
                settle()
            if on_initiated is not None:
                on_initiated(bool(started))
            if started:
                self._edit_and_relaunch_agent(
                    raw_prompt,
                    current.project_file,
                    current.cl_name,
                    current.is_project_agent,
                    relaunch_operation=relaunch_operation,
                    prompt_origin=prompt_origin,
                )

        try:
            plan = focused_plan(agent)
        except Exception as exc:
            abort(f"Could not plan agent cleanup: {exc}")
            return
        if not (plan and plan.kill_items) and (
            agent.status in DISMISSABLE_STATUSES or agent.pid is None
        ):
            initiate(agent, plan)
            return

        # Build description for confirmation dialog.
        from ..agents._confirmation_sase_agents import (
            confirmation_sase_agent_entries,
            format_confirmation_entries,
        )

        loaded_agents = tuple(
            getattr(self, "_agents_with_children", None)
            or getattr(self, "_agents", None)
            or (agent,)
        )
        from ..agents._dismiss_cleanup import agent_identity_from_wire

        kills = (
            {agent_identity_from_wire(item.identity) for item in plan.kill_items}
            if plan
            else set()
        )
        targets = [
            agent,
            *(row for row in loaded_agents if kills and row.identity in kills),
        ]
        desc_parts = ["Sase agent:"]
        desc_parts.extend(
            format_confirmation_entries(
                confirmation_sase_agent_entries(
                    targets,
                    loaded_agents,
                    include_running_agent_session_members=True,
                )
            )
        )
        desc_parts.append(f"Type: {agent.agent_type.value}")
        if agent.workspace_num is not None:
            desc_parts.append(f"Workspace: #{agent.workspace_num}")
        if agent.pid is not None:
            desc_parts.append(f"PID: {agent.pid}")
        agent_description = "\n".join(desc_parts)

        from ...modals import ConfirmKillModal

        def on_dismiss(confirmed: bool | None) -> None:
            if not confirmed:
                # A cancelled kill leaves no barrier; nothing was opened yet.
                if on_initiated is not None:
                    on_initiated(False)
                return
            current = resolve_agent_identity(self, identity)
            if current is None:
                abort("Selected agent is no longer available. Nothing killed.")
                return
            if gate_decision_is_live(current):
                abort("Gate is waiting for a decision")
                return
            try:
                latest = focused_plan(current)
            except Exception as exc:
                abort(f"Could not plan agent cleanup: {exc}")
                return
            if plan is not None and (
                latest is None
                or not set(latest.kill_items).issubset(plan.kill_items)
                or not set(latest.side_effects.monitor_stop_requests).issubset(
                    plan.side_effects.monitor_stop_requests
                )
            ):
                abort(
                    "Cleanup targets changed. Confirm the new selection before killing."
                )
                return
            initiate(current, latest)

        self.push_screen(ConfirmKillModal(agent_description), on_dismiss)  # type: ignore[attr-defined]

    def _edit_and_relaunch_agent(
        self,
        raw_prompt: str,
        project_file: str,
        cl_name: str,
        is_project_agent: bool,
        *,
        relaunch_operation: RelaunchOperation | None = None,
        prompt_origin: PromptOrigin = "typed",
    ) -> None:
        """Show agent prompt in the prompt input bar for editing and relaunch.

        The prompt is loaded exactly as stored.  Long logical lines wrap
        visually in the input bar, while the user can edit inline and submit,
        or press ``Ctrl+G`` to open their editor.

        Args:
            raw_prompt: The agent's raw macro content.
            project_file: The agent's project file path.
            cl_name: The agent's Patch name.
            is_project_agent: Whether the agent was a project-level agent.
        """
        self._mount_edit_relaunch_prompt_bar(
            project_file,
            cl_name,
            is_project_agent,
            initial_value=raw_prompt,
            relaunch_operation=relaunch_operation,
            prompt_origin=prompt_origin,
        )

    def _edit_and_relaunch_agents_bulk(
        self,
        raw_prompts: list[str],
        project_file: str,
        cl_name: str,
        is_project_agent: bool,
        *,
        relaunch_operation: RelaunchOperation | None = None,
        prompt_origin: PromptOrigin = "typed",
    ) -> None:
        """Seed one editable prompt pane per killed agent (marked-set ``,x``).

        Like :meth:`_edit_and_relaunch_agent` but mounts a prompt stack from an
        explicit list of pane texts so each killed agent maps to exactly one
        pane, even when a raw prompt embeds ``---`` separators or YAML
        frontmatter.  *project_file*/*cl_name*/*is_project_agent* describe the
        first marked agent and only seed the home-mode selection/display, just
        as the single-agent path uses the one killed agent's metadata.

        Args:
            raw_prompts: The marked agents' raw prompts, in mark order.
            project_file: The first marked agent's project file path.
            cl_name: The first marked agent's Patch name.
            is_project_agent: Whether the first marked agent was project-level.
        """
        self._mount_edit_relaunch_prompt_bar(
            project_file,
            cl_name,
            is_project_agent,
            initial_panes=raw_prompts,
            relaunch_operation=relaunch_operation,
            prompt_origin=prompt_origin,
        )

    def _mount_edit_relaunch_prompt_bar(
        self,
        project_file: str,
        cl_name: str,
        is_project_agent: bool,
        *,
        initial_value: str | None = None,
        initial_panes: list[str] | None = None,
        relaunch_operation: RelaunchOperation | None = None,
        prompt_origin: PromptOrigin = "typed",
    ) -> None:
        """Set up home-mode prompt context and mount the prompt input bar.

        Shared by the single-agent (*initial_value*) and bulk (*initial_panes*)
        kill-and-edit paths.  Exactly one of *initial_value*/*initial_panes*
        should be provided; *initial_panes* loads verbatim panes without
        ``---`` splitting.
        """
        from sase.core.time import generate_timestamp

        from ...widgets import PromptInputBar
        from sase.project_display_names import project_display_name_for

        project_name = Path(project_file).parent.name
        display_name = (
            project_display_name_for(project_name)
            if is_project_agent
            else humanize_cl_name(cl_name)
        )
        timestamp = generate_timestamp()
        workflow_name = f"ace(run)-{timestamp}"

        # Remove any existing prompt bar before mounting a new one.
        self._unmount_prompt_bar()  # type: ignore[attr-defined]
        # Phase ``space-hot-spare``: a fresh relaunch mount never reuses it.
        try:
            self._discard_prompt_bar_spare()  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 - spare discard is best-effort.
            pass

        # Set up prompt context for home mode.
        begin_prompt_session(
            self,
            PromptContext(
                project_name="home",
                cl_name=None,
                project_file=preferred_project_spec_path(
                    str(sase_projects_dir() / "home"), "home"
                ),
                workspace_dir=str(Path.home()),
                workspace_num=0,
                workflow_name=workflow_name,
                timestamp=timestamp,
                history_sort_key=cl_name,
                display_name=display_name,
                update_target="",
                is_home_mode=True,
            ),
            relaunch_operation=relaunch_operation,
            prompt_origin=prompt_origin,
        )

        # Show prompt input bar with display-safe prompt text. Soft wrapping is
        # visual only; bulk panes are seeded without ``---`` splitting.
        if initial_panes is not None:
            bar = PromptInputBar(
                initial_panes=[
                    humanize_vcs_refs_in_text(pane) for pane in initial_panes
                ],
                capture_inherited_placeholder_labels=relaunch_operation is not None,
                id="prompt-input-bar",
            )
        else:
            bar = PromptInputBar(
                initial_value=humanize_vcs_refs_in_text(initial_value or ""),
                capture_inherited_placeholder_labels=relaunch_operation is not None,
                id="prompt-input-bar",
            )
        self.mount(bar)  # type: ignore[attr-defined]
