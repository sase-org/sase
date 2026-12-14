"""Prompt-history entry points for agent launch."""

from __future__ import annotations

from pathlib import Path

from sase.ace.patch.project_spec_path import preferred_project_spec_path
from sase.core.paths import sase_projects_dir

from ._prompt_bar_mount import strip_editor_review_markers
from ._types import PromptContext, begin_prompt_session, invalidate_prompt_session


class EntryPromptHistoryMixin:
    """Mixin providing prompt-history launch entry points."""

    _prompt_context: PromptContext | None

    def _start_prompt_history_from_last_selection(
        self, *, show_cancelled: bool = False, edit_first: bool = False
    ) -> None:
        """Show prompt history modal for the last launched VCS macro (bound to ,.).

        Documented as "same as Space": both read the VCS macro MRU head.
        """
        from sase.core.time import generate_timestamp
        from sase.history.vcs_macro_mru import (
            load_launchable_vcs_macro_mru_pairs,
            mru_prefix_project_name,
        )

        from ...modals import PromptHistoryAction, PromptHistoryResult
        from ...modals.prompts_modal import PromptsOrigin

        # Load the MRU head (same as Space): the snapshot when ready, else
        # the synchronous loader without ever writing the MRU file. `,.`
        # opens a modal anyway, so a cold snapshot may pay for one load.
        from ._space_prefill import peek_ready_mru_pairs

        pairs = peek_ready_mru_pairs(self)
        if pairs is None:
            pairs = list(load_launchable_vcs_macro_mru_pairs(prune=False))
        if not pairs:
            self.notify("No previously launched VCS macro", severity="warning")  # type: ignore[attr-defined]
            return
        canonical_prefix, display_prefix = pairs[0]

        # The substituted prefix and bar label show the configured project
        # name; the history grouping key stays the canonical directory key.
        vcs_prefix = display_prefix
        name = mru_prefix_project_name(display_prefix) or display_prefix
        history_key = mru_prefix_project_name(canonical_prefix) or name

        # Set up prompt context (same as _show_prompt_input_bar_for_home)
        timestamp = generate_timestamp()
        workflow_name = f"ace(run)-{timestamp}"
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
                history_sort_key=history_key,
                display_name=name,
                update_target="",
                is_home_mode=True,
            ),
        )

        def _build_prompt(prompt_text: str) -> str:
            if vcs_prefix:
                from sase.macro import replace_vcs_workflow_tags

                return replace_vcs_workflow_tags(
                    prompt_text, vcs_prefix, load_tag_catalog=False
                )
            return prompt_text

        def _edit_prompt(prompt_text: str) -> None:
            prompt_for_editor = _build_prompt(prompt_text)
            edited_prompt = self._open_editor_for_agent_prompt(prompt_for_editor)  # type: ignore[attr-defined]
            if edited_prompt:
                marked, cleaned = strip_editor_review_markers(edited_prompt)
                if marked:
                    # A ` @` review marker requests review instead of launch:
                    # mount the prompt bar with this selection's context and
                    # editor-file semantics so a multi-agent markdown buffer
                    # re-stacks into panes with its frontmatter rather than
                    # launching directly.
                    self._show_prompt_input_bar_for_home(  # type: ignore[attr-defined]
                        initial_text=cleaned,
                        display_name=name,
                        history_sort_key=history_key,
                        as_macro_markdown=True,
                    )
                else:
                    self._finish_agent_launch(edited_prompt)  # type: ignore[attr-defined]
            else:
                self.notify("No prompt from editor - cancelled", severity="warning")  # type: ignore[attr-defined]
                invalidate_prompt_session(self)

        if edit_first:
            prompt_text = self._first_prompt_history_entry_for_editor()
            if prompt_text is None:
                self.notify("No prompt history entry to edit", severity="warning")  # type: ignore[attr-defined]
                invalidate_prompt_session(self)
                return
            _edit_prompt(prompt_text)
            return

        def on_history_select(result: PromptHistoryResult | None) -> None:
            if result is None:
                invalidate_prompt_session(self)
                return

            if result.action == PromptHistoryAction.SUBMIT:
                self._finish_agent_launch(_build_prompt(result.prompt_text))  # type: ignore[attr-defined]
            elif result.action == PromptHistoryAction.LOAD:
                # Mount prompt bar and load text into it
                self._show_prompt_input_bar_for_home(  # type: ignore[attr-defined]
                    initial_text=_build_prompt(result.prompt_text),
                    display_name=name,
                    history_sort_key=history_key,
                )
            else:
                _edit_prompt(result.prompt_text)

        def on_history_cancel() -> None:
            invalidate_prompt_session(self)

        # Route through the complete overlay on the History tab with a
        # home/MRU origin: submit/edit callbacks stay this entry point's own
        # so a tab switch can never silently apply the live-bar action.
        # Stash restores land in the home bar; Trash restores stay in Stash.
        self._spawn_prompt_stash_task(  # type: ignore[attr-defined]
            self._open_prompts_overlay_async(  # type: ignore[attr-defined]
                initial_tab="history",
                origin=PromptsOrigin(
                    kind="home_mru",
                    show_cancelled=show_cancelled,
                ),
                history_handler=on_history_select,
                cancel_handler=on_history_cancel,
            )
        )

    def _first_prompt_history_entry_for_editor(self) -> str | None:
        """Return the default prompt-history entry highlighted by the modal."""
        from sase.history.prompt import list_prompt_records

        records = list_prompt_records(limit=1)
        if records:
            return records[0].text
        return None
