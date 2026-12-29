"""Prompt input collection before ACE agent launch submission."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

from ...util.pump_tasks import spawn_pump_free_task
from ._launch_hold_guard import LaunchHoldGuardMixin
from ._launch_provider_guard import LaunchProviderGuardMixin
from ._types import (
    PromptContext,
    PromptOrigin,
    PromptSessionId,
    current_prompt_session,
    prompt_session_is_live,
)

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from sase.ace.tui.widgets._prompt_input_bar_messages import PromptSubmissionOrigin
    from sase.agent.prompt_placeholder_inputs import PromptInputPlan
    from ._pending_launch import PendingLaunch


class LaunchPromptInputMixin(LaunchProviderGuardMixin, LaunchHoldGuardMixin):
    """Mixin resolving prompt placeholders before launch submission."""

    _prompt_context: PromptContext | None
    _project_tag_recheck: object | None = None

    if TYPE_CHECKING:

        def _accept_resolved_launch(
            self,
            prompt: str,
            *,
            keep_bar: bool = False,
            extra_payload: dict[str, object] | None = None,
            owner_session_id: PromptSessionId | None = None,
            counted_prompt: str | None = None,
        ) -> PendingLaunch | None: ...

        def _preflight_dispatch_pending_launch(self, launch_id: str) -> None: ...

    def _finish_agent_launch(
        self,
        prompt: str,
        *,
        keep_bar: bool = False,
        prompt_origin: PromptOrigin | None = None,
        submission_origin: PromptSubmissionOrigin | None = None,
        inherited_placeholder_labels: frozenset[str] | None = None,
    ) -> None:
        """Complete agent launch with the given prompt.

        Anything the prompt needs collected is gathered on one page first: every
        unique raw ``<placeholder>`` written in the body (backticked and fenced
        ones stay literal) plus any ``input:`` arguments the frontmatter
        declares. Required declared inputs and placeholders open the Prompt
        Inputs panel; optional declared inputs fall back to their declared
        defaults. Values are substituted before the normal launch proceeds (see
        :func:`sase.agent.prompt_placeholder_inputs.apply_prompt_input_values`).
        Prompts with nothing to collect launch immediately.

        Args:
            prompt: The user's prompt for the agent.
            keep_bar: Leave the prompt bar mounted and the base context intact
                (single-pane submit with panes remaining) instead of unmounting.
            prompt_origin: Override for bar-less launches (wait relaunch,
                mentor apply). ``None`` keeps the live session's origin.
            submission_origin: Prompt-mode composer origin posted with the
                bar's ``Submitted`` message. Selected-pane origins keep the
                pane mounted until launch acceptance consumes it. Bar-less
                callers pass nothing.
            inherited_placeholder_labels: Literal raw labels captured when a
                recovered draft was loaded. The composer origin takes
                precedence; this explicit value serves the solo editor submit.
        """
        session = current_prompt_session(self)
        if session is None:
            self.notify("No prompt context - cannot launch", severity="error")  # type: ignore[attr-defined]
            return
        if prompt_origin is not None:
            session.prompt_origin = prompt_origin
        owner_id = session.session_id

        from sase.agent.prompt_inputs import (
            PromptInputError,
            render_prompt_with_inputs,
        )
        from sase.agent.prompt_placeholder_inputs import build_prompt_input_plan
        from sase.ace.tui.widgets._prompt_placeholder_filter import (
            filter_inherited_placeholder_fields,
        )

        if submission_origin is not None:
            inherited_labels = submission_origin.stack.inherited_placeholder_labels
        else:
            inherited_labels = inherited_placeholder_labels or frozenset()
        plan = filter_inherited_placeholder_fields(
            build_prompt_input_plan(prompt),
            inherited_labels,
        )
        if plan.needs_collection:
            # Collect on the UI thread, then launch from the modal callback. The
            # prompt bar stays mounted so a cancel returns the user to their
            # prompt.
            self._collect_prompt_inputs_then_launch(
                prompt,
                plan,
                keep_bar,
                owner_session_id=owner_id,
                submission_origin=submission_origin,
                inherited_placeholder_labels=inherited_labels,
            )
            return
        if plan.declared is not None:
            # Only optional inputs: substitute their declared defaults so any
            # ``{{ name }}`` placeholders resolve, then launch (no modal).
            try:
                prompt = render_prompt_with_inputs(prompt, {})
            except PromptInputError as exc:
                self.notify(f"Input error: {exc}", severity="error")  # type: ignore[attr-defined]
                self._release_prompt_context_if_no_bar_mounted()
                return

        self._launch_resolved_prompt(
            prompt,
            keep_bar=keep_bar,
            owner_session_id=owner_id,
            submission_origin=submission_origin,
        )

    def _collect_prompt_inputs_then_launch(
        self,
        prompt: str,
        plan: PromptInputPlan,
        keep_bar: bool,
        *,
        owner_session_id: PromptSessionId | None,
        submission_origin: PromptSubmissionOrigin | None = None,
        inherited_placeholder_labels: frozenset[str] = frozenset(),
    ) -> None:
        """Show the Prompt Inputs panel, then launch with substituted values.

        On confirm, the *pre-substitution* body is recorded in the common
        placeholder store so the tags the user wrote keep feeding the ``<``
        completion menu even though prompt history stores what actually ran.

        Cancelling the panel leaves the prompt bar mounted and launches nothing.
        """
        from sase.agent.prompt_inputs import PromptInputError
        from sase.agent.prompt_placeholder_inputs import (
            PromptInputsResult,
            PromptInputValues,
            apply_prompt_input_values,
        )
        from sase.ace.tui.widgets._prompt_input_bar_placeholder_apply import (
            apply_placeholder_values_and_notify,
            placeholder_apply_recovery_message,
        )
        from sase.ace.tui.modals import InputCollectionModal
        from sase.history.prompt_placeholders import record_prompt_placeholders
        from sase.macro.loader_parsing import parse_yaml_front_matter
        from sase.macro.raw_placeholders import substitute_raw_placeholders

        def _after(result: object) -> None:
            if isinstance(result, PromptInputsResult) and result.action == "apply":
                apply_values = result.values
                if not prompt_session_is_live(self, owner_session_id):
                    self.notify(  # type: ignore[attr-defined]
                        placeholder_apply_recovery_message(
                            apply_values.placeholders,
                            reason="The prompt session ended before Apply",
                        ),
                        severity="warning",
                    )
                    return
                if submission_origin is None:
                    self.notify(  # type: ignore[attr-defined]
                        placeholder_apply_recovery_message(
                            apply_values.placeholders,
                            reason="This launch has no live composer origin",
                        ),
                        severity="warning",
                    )
                    return

                apply_placeholder_values_and_notify(
                    submission_origin.bar,
                    submission_origin.stack,
                    submission_origin.item_ids,
                    apply_values.placeholders,
                    self.notify,  # type: ignore[attr-defined]
                )
                return

            if not prompt_session_is_live(self, owner_session_id):
                self.notify(  # type: ignore[attr-defined]
                    "Launch cancelled; the prompt composer was closed while collecting inputs.",
                    severity="warning",
                )
                return
            if result is None:
                self.notify("Input collection cancelled")  # type: ignore[attr-defined]
                self._release_prompt_context_if_no_bar_mounted()
                return
            values: PromptInputValues
            if isinstance(result, PromptInputsResult):
                if result.action != "launch":
                    log.debug("Ignoring Prompt Inputs apply result in launch path")
                    return
                values = result.values
            elif isinstance(result, PromptInputValues):
                values = result
            else:
                log.warning("Unexpected Prompt Inputs result type: %r", type(result))
                return
            recording_body = parse_yaml_front_matter(prompt)[1]
            if inherited_placeholder_labels:
                recording_body = substitute_raw_placeholders(
                    recording_body,
                    dict.fromkeys(inherited_placeholder_labels, ""),
                )
            record_prompt_placeholders(recording_body)
            try:
                resolved = apply_prompt_input_values(prompt, values)
            except PromptInputError as exc:
                self.notify(f"Input error: {exc}", severity="error")  # type: ignore[attr-defined]
                self._release_prompt_context_if_no_bar_mounted()
                return
            self._launch_resolved_prompt(
                resolved,
                keep_bar=keep_bar,
                owner_session_id=owner_session_id,
                submission_origin=submission_origin,
            )

        self.push_screen(  # type: ignore[attr-defined]
            InputCollectionModal(
                plan,
                launch_prompt=prompt,
                patches=tuple(getattr(self, "_bulk_patches", None) or ()),
                allow_apply=_submission_origin_is_live(submission_origin),
            ),
            _after,
        )

    def _launch_resolved_prompt(
        self,
        prompt: str,
        *,
        keep_bar: bool = False,
        owner_session_id: PromptSessionId | None = None,
        submission_origin: PromptSubmissionOrigin | None = None,
    ) -> None:
        """Launch *prompt* (inputs already resolved) via durable ``sase run``.

        Acceptance snapshots and unmounts the bar immediately after the
        instant project-tag check. The hold and hard-disable-provider guards
        then run from that pending-launch snapshot, so their workers cannot
        keep the UI focused on a submitted draft. The empty-disable path is
        synchronous and then submits argv-only ``sase run`` to the durable
        supervisor so the Textual event loop stays responsive to keystrokes
        (notably ``j``/``k``) during the out-of-process launch.

        ``keep_bar`` is set for a Phase 4 single-pane submit from a multi-pane
        stack: the bar stays mounted so the remaining panes can be submitted
        next. The mounted bar's ``_prompt_context`` is the immutable base for
        the stack, so this clones it (with a freshly reserved timestamp /
        workflow name) and puts that identity on the submitted payload. That
        keeps the base intact for later submits and makes each launch's context
        independent of subsequent edits, avoiding cross-submit races on the
        shared ``self._prompt_context``.

        Args:
            prompt: The user's prompt for the agent (inputs already substituted).
            keep_bar: Leave the prompt bar mounted and the base context intact
                (single-pane submit with panes remaining) instead of unmounting.
            submission_origin: Composer origin to consume after acceptance when
                ``consume_on_accept`` is set. Bar-less callers pass nothing.
        """
        if not prompt_session_is_live(self, owner_session_id):
            self.notify("No prompt context - cannot launch", severity="error")  # type: ignore[attr-defined]
            return

        counted_prompt = prompt
        prompt = self._apply_launch_view_tab(prompt)

        def accept() -> None:
            launch = self._accept_resolved_launch(
                prompt,
                keep_bar=keep_bar,
                owner_session_id=owner_session_id,
                counted_prompt=counted_prompt,
            )
            if launch is not None:
                if (
                    submission_origin is not None
                    and submission_origin.consume_on_accept
                ):
                    submission_origin.bar.consume_submitted_pane(submission_origin)
                self._note_submitted_prompt_for_prediction(prompt)
                self._preflight_dispatch_pending_launch(launch.launch_id)

        # Any newer submit replaces one that is still being rechecked.
        self._project_tag_recheck = None
        if self._preflight_project_tags(prompt):
            accept()
        else:
            self._recheck_project_tags(prompt, submission_origin, accept)

    def _apply_launch_view_tab(self, prompt: str) -> str:
        """Insert the view-inherited ``%tab`` for R1 launches.

        Applies only while Agents shows a named tab and
        ``ace.agent_tabs.launch_from_view`` is on; every other view is a
        no-op. Skip rules (existing ``%tab`` including ``%tab:main``,
        session attach, per-swarm-segment) live in
        :func:`apply_inherited_agent_tab`.
        """
        from sase.ace.tui.agent_tabs_launch_view import view_inherited_tab_name
        from sase.macro.directive_edit import apply_inherited_agent_tab

        try:
            tab = view_inherited_tab_name(self)
        except Exception:  # noqa: BLE001 - launch proceeds without inheritance.
            return prompt
        if not tab:
            return prompt
        try:
            return apply_inherited_agent_tab(prompt, tab)
        except Exception:  # noqa: BLE001 - launch proceeds without inheritance.
            return prompt

    def _preflight_project_tags(self, prompt: str) -> bool:
        """Return whether *prompt*'s project tags pass the warm catalog (D3).

        Reads memory only. The snapshot can be older than the user's last
        config edit, so ``False`` calls for :meth:`_recheck_project_tags`, not
        for an error. When the catalog is cold, validation is skipped here and
        ``launch_query`` still enforces D3 before any unit spawns.
        """
        if "+" not in prompt:
            return True
        from sase.project_tags import (
            ProjectTagError,
            peek_project_tag_catalog,
            validate_project_tags_with_catalog,
        )

        catalog = peek_project_tag_catalog()
        if catalog is None:
            return True
        try:
            validate_project_tags_with_catalog(prompt, catalog)
        except ProjectTagError:
            return False
        except Exception:  # noqa: BLE001 - launch_query still validates.
            return True
        return True

    def _recheck_project_tags(
        self,
        prompt: str,
        submission_origin: PromptSubmissionOrigin | None,
        accept: Callable[[], None],
    ) -> None:
        """Check *prompt* against the files on disk, then *accept* or reject it.

        The bar stays mounted meanwhile, so an error toast leaves the prompt in
        the editor. A prompt edited or closed during the check is not launched.
        """
        session = current_prompt_session(self)
        session_id = session.session_id if session is not None else None
        draft = _composer_text(submission_origin)
        self._project_tag_recheck = recheck = object()

        def settle(problem: str | None) -> None:
            if self._project_tag_recheck is not recheck or not prompt_session_is_live(
                self, session_id
            ):
                return
            self._project_tag_recheck = None
            if problem is not None:
                self.notify(problem, severity="error")  # type: ignore[attr-defined]
            elif _composer_text(submission_origin) != draft:
                self.notify(  # type: ignore[attr-defined]
                    "The prompt changed while its project tags were checked. "
                    "Submit it again to launch.",
                    severity="warning",
                )
            else:
                accept()

        async def check_off_thread() -> None:
            settle(await asyncio.to_thread(_project_tag_problem, prompt))

        task = spawn_pump_free_task(
            self,
            check_off_thread(),
            name="launch-project-tag-recheck",
            registry_attr="_launch_tag_recheck_tasks",
        )
        if task is None:
            # No running event loop means no UI to keep responsive.
            settle(_project_tag_problem(prompt))

    def _note_submitted_prompt_for_prediction(self, prompt: str) -> None:
        """Feed an accepted launch prompt to the session prediction source.

        Decoupled through ``getattr`` so lightweight harnesses without the
        prediction cache keep launching. Never raises.
        """
        note = getattr(self, "note_submitted_prompt_texts", None)
        if not callable(note):
            return
        try:
            note([prompt])
        except Exception:
            log.debug("Failed to note submitted prompt for prediction", exc_info=True)

    def _release_prompt_context_if_no_bar_mounted(self) -> None:
        """Clear bar-less prompt state without destroying a mounted draft.

        Prompt-input collection can be reached after opening a prompt directly
        in an external editor, where no ``PromptInputBar`` exists to cancel.
        If a bar is mounted, leave its context alone so the user's draft
        survives modal cancel and input-error paths.
        """
        mounted = getattr(self, "_mounted_prompt_bar", None)
        if callable(mounted):
            bar = mounted()
        else:
            # Host without the stash-store mixin: route through the same
            # shared accessor rather than a second inline DOM query.
            if getattr(self, "query", None) is None:
                return
            from ._prompt_bar_stash_store import mounted_prompt_bar

            bar = mounted_prompt_bar(self)
        if bar is not None:
            return
        self._prompt_context = None


def _project_tag_problem(prompt: str) -> str | None:
    """Return why *prompt*'s tags cannot launch, from a freshly checked catalog."""
    from sase.project_tags import ProjectTagError, check_submitted_project_tags

    try:
        check_submitted_project_tags(prompt)
    except ProjectTagError as exc:
        return str(exc)
    return None


def _composer_text(submission_origin: PromptSubmissionOrigin | None) -> str | None:
    """Return the text now in the composer that submitted, or ``None``."""
    read = getattr(getattr(submission_origin, "bar", None), "current_prompt_text", None)
    return read() if callable(read) else None


def _submission_origin_is_live(
    submission_origin: PromptSubmissionOrigin | None,
) -> bool:
    """Whether a submit-origin still names its mounted prompt composer stack."""
    if submission_origin is None:
        return False
    is_live = getattr(submission_origin.bar, "can_apply_placeholder_values", None)
    if not callable(is_live):
        return False
    try:
        return bool(is_live(submission_origin.stack))
    except Exception:
        log.debug("Could not validate composer origin for Apply", exc_info=True)
        return False


__all__ = ["LaunchPromptInputMixin"]
