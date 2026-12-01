"""Shared support for prompt-stack submit and cancel widget tests."""

from __future__ import annotations

from textual.app import App, ComposeResult
from textual.pilot import Pilot

from sase.ace.tui.prompt_submission_settings import PromptSubmissionSettings
from sase.ace.tui.widgets.prompt_input_bar import PromptInputBar


class CaptureApp(App[None]):
    """Host a prompt bar and record its submit, cancel, and stash messages."""

    ENABLE_COMMAND_PALETTE = False

    def __init__(
        self,
        initial_value: str = "",
        mode: str = "prompt",
        *,
        confirm_on_enter: bool = True,
        consume_submitted_pane: bool = True,
    ) -> None:
        super().__init__()
        self._initial_value = initial_value
        self._mode = mode
        self._consume_submitted_pane = consume_submitted_pane
        self._prompt_submission_settings = PromptSubmissionSettings(
            confirm_on_enter=confirm_on_enter
        )
        self.submitted: list[PromptInputBar.Submitted] = []
        self.cancelled: list[PromptInputBar.Cancelled] = []
        self.stashed: list[PromptInputBar.Stashed] = []
        self.save_as_macro_requested: list[PromptInputBar.SaveAsMacroRequested] = []
        self.write_macro_requested: list[PromptInputBar.WriteMacroRequested] = []
        self.editor_requested: list[PromptInputBar.EditorRequested] = []
        self.all_editor_requested: list[PromptInputBar.AllEditorRequested] = []
        self.history_requested: list[PromptInputBar.HistoryRequested] = []
        self.snippet_target_requested: list[PromptInputBar.SnippetTargetRequested] = []
        self.snippet_pane_save_requested: list[
            PromptInputBar.SnippetPaneSaveRequested
        ] = []
        self.mini_macro_target_requested: list[
            PromptInputBar.MiniMacroTargetRequested
        ] = []
        self.mini_macro_pane_save_requested: list[
            PromptInputBar.MiniMacroPaneSaveRequested
        ] = []

    def compose(self) -> ComposeResult:
        yield PromptInputBar(
            initial_value=self._initial_value,
            mode=self._mode,
            id="prompt-input-bar",
        )

    def on_prompt_input_bar_submitted(self, event: PromptInputBar.Submitted) -> None:
        self.submitted.append(event)
        origin = event.origin
        if (
            self._consume_submitted_pane
            and origin is not None
            and origin.consume_on_accept
        ):
            origin.bar.consume_submitted_pane(origin)

    def get_prompt_submission_settings(self) -> PromptSubmissionSettings:
        """Return prompt submission behavior for widget tests."""
        return self._prompt_submission_settings

    def on_prompt_input_bar_cancelled(self, event: PromptInputBar.Cancelled) -> None:
        self.cancelled.append(event)

    def on_prompt_input_bar_stashed(self, event: PromptInputBar.Stashed) -> None:
        self.stashed.append(event)

    def on_prompt_input_bar_save_as_macro_requested(
        self,
        event: PromptInputBar.SaveAsMacroRequested,
    ) -> None:
        self.save_as_macro_requested.append(event)

    def on_prompt_input_bar_write_macro_requested(
        self,
        event: PromptInputBar.WriteMacroRequested,
    ) -> None:
        self.write_macro_requested.append(event)

    def on_prompt_input_bar_editor_requested(
        self,
        event: PromptInputBar.EditorRequested,
    ) -> None:
        self.editor_requested.append(event)

    def on_prompt_input_bar_all_editor_requested(
        self,
        event: PromptInputBar.AllEditorRequested,
    ) -> None:
        self.all_editor_requested.append(event)

    def on_prompt_input_bar_history_requested(
        self,
        event: PromptInputBar.HistoryRequested,
    ) -> None:
        self.history_requested.append(event)

    def on_prompt_input_bar_snippet_target_requested(
        self,
        event: PromptInputBar.SnippetTargetRequested,
    ) -> None:
        self.snippet_target_requested.append(event)

    def on_prompt_input_bar_snippet_pane_save_requested(
        self,
        event: PromptInputBar.SnippetPaneSaveRequested,
    ) -> None:
        self.snippet_pane_save_requested.append(event)

    def on_prompt_input_bar_mini_macro_target_requested(
        self,
        event: PromptInputBar.MiniMacroTargetRequested,
    ) -> None:
        self.mini_macro_target_requested.append(event)

    def on_prompt_input_bar_mini_macro_pane_save_requested(
        self,
        event: PromptInputBar.MiniMacroPaneSaveRequested,
    ) -> None:
        self.mini_macro_pane_save_requested.append(event)


async def submit_current_pane(
    pilot: Pilot[None],
    bar: PromptInputBar,
    route: str,
) -> None:
    """Submit the selected pane through the direct or chooser route."""
    if route == "direct":
        if bar.active_text_area()._vim_mode == "insert":
            await pilot.press("escape")
        await pilot.press("g", "enter")
    else:
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("c")
    await pilot.pause()
    await pilot.pause()
