"""Prompt input collection before ACE agent launch submission."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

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

    if TYPE_CHECKING:

        def _accept_resolved_launch(
            self,
            prompt: str,
            *,
            keep_bar: bool = False,
            extra_payload: dict[str, object] | None = None,
            owner_session_id: PromptSessionId | None = None,
        ) -> PendingLaunch | None: ...

        def _preflight_dispatch_pending_launch(self, launch_id: str) -> None: ...

    def _finish_agent_launch(
        self,
        prompt: str,
        *,
        keep_bar: bool = False,
        prompt_origin: PromptOrigin | None = None,
        submission_origin: PromptSubmissionOrigin | None = None,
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

        plan = build_prompt_input_plan(prompt)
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
    ) -> None:
        """Show the Prompt Inputs panel, then launch with substituted values.

        On confirm, the *pre-substitution* body is recorded in the common
        placeholder store so the tags the user wrote keep feeding the ``<``
        completion menu even though prompt history stores what actually ran.

        Cancelling the panel leaves the prompt bar mounted and launches nothing.
        """
        from sase.agent.multi_prompt import parse_multi_prompt
        from sase.agent.prompt_inputs import PromptInputError
        from sase.agent.prompt_placeholder_inputs import (
            PromptInputsResult,
            PromptInputValues,
            apply_prompt_input_values,
        )
        from sase.ace.tui.widgets._prompt_input_bar_placeholder_apply import (
            PlaceholderApplyOutcome,
            placeholder_apply_recovery_message,
            placeholder_apply_toast,
        )
        from sase.ace.tui.modals import InputCollectionModal
        from sase.history.prompt_placeholders import record_prompt_placeholders
        from sase.macro.loader_parsing import parse_yaml_front_matter

        agent_count = max(1, len(parse_multi_prompt(prompt).segments))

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

                try:
                    outcome = submission_origin.bar.apply_placeholder_values(
                        submission_origin.stack,
                        submission_origin.item_ids,
                        apply_values.placeholders,
                    )
                except Exception:
                    log.warning(
                        "Could not apply values to the prompt composer", exc_info=True
                    )
                    self.notify(  # type: ignore[attr-defined]
                        placeholder_apply_recovery_message(
                            apply_values.placeholders,
                            reason="The prompt composer could not be updated",
                        ),
                        severity="warning",
                    )
                    return

                if not isinstance(outcome, PlaceholderApplyOutcome):
                    self.notify(  # type: ignore[attr-defined]
                        placeholder_apply_recovery_message(
                            apply_values.placeholders,
                            reason="The prompt composer is no longer available",
                        ),
                        severity="warning",
                    )
                    return
                target_ids = tuple(dict.fromkeys(submission_origin.item_ids))
                surviving_target_count = len(
                    set(target_ids) - set(outcome.missing_item_ids)
                )
                if outcome.stale or not surviving_target_count:
                    self.notify(  # type: ignore[attr-defined]
                        placeholder_apply_recovery_message(
                            apply_values.placeholders,
                            reason="The prompt composer is no longer available",
                        ),
                        severity="warning",
                    )
                    return
                self.notify(  # type: ignore[attr-defined]
                    placeholder_apply_toast(outcome, target_ids),
                    severity="warning" if outcome.missing_item_ids else None,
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
            record_prompt_placeholders(parse_yaml_front_matter(prompt)[1])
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
                agent_count=agent_count,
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

        prompt = self._apply_launch_view_tab(prompt)

        if not self._preflight_project_tags(prompt):
            return

        launch = self._accept_resolved_launch(
            prompt,
            keep_bar=keep_bar,
            owner_session_id=owner_session_id,
        )
        if launch is not None:
            if submission_origin is not None and submission_origin.consume_on_accept:
                submission_origin.bar.consume_submitted_pane(submission_origin)
            self._note_submitted_prompt_for_prediction(prompt)
            self._preflight_dispatch_pending_launch(launch.launch_id)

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
        """Reject D3 project-tag errors before the bar unmounts, if possible.

        Validates against the warm tag catalog snapshot so the prompt stays
        in the editor on error (an error toast names the problem). When the
        catalog is cold, validation is skipped here and ``launch_query``
        still enforces D3 before any unit spawns.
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
        except ProjectTagError as exc:
            self.notify(str(exc), severity="error")  # type: ignore[attr-defined]
            return False
        except Exception:  # noqa: BLE001 - launch_query still validates.
            return True
        return True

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
