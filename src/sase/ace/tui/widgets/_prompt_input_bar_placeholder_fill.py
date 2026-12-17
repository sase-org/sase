"""Composer ``g<`` opener that fills raw placeholders without launching."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from textual.widgets import Static as _MixinBase

    from sase.agent.prompt_placeholder_inputs import PromptInputPlan
    from sase.ace.tui.widgets.prompt_stack import PromptStackState
    from sase.ace.tui.widgets.prompt_text_area import PromptTextArea
else:
    _MixinBase = object


class PromptInputBarPlaceholderFillMixin(_MixinBase):
    """Open Prompt Inputs in fill mode from the composer ``g<`` chord."""

    if TYPE_CHECKING:
        _mode: str
        _stack: PromptStackState

        def _clear_active_completion_state(self) -> None: ...
        def _pane_id(self, item: object) -> str: ...
        def _raw_placeholder_fill_plan(self) -> PromptInputPlan: ...
        def _sync_state_from_widgets(self) -> None: ...
        def active_text_area(self) -> PromptTextArea: ...
        def hide_g_prefix_hints(self) -> None: ...

    def open_placeholder_fill(self) -> None:
        """Open the Prompt Inputs panel in fill mode over every agent pane."""
        if self._mode != "prompt":
            return

        self._sync_state_from_widgets()
        stack = self._stack
        agent_items = tuple(stack.agent_items)
        item_ids = tuple(item.item_id for item in agent_items)
        origin_item_id = stack.selected_item.item_id
        from sase.agent.prompt_placeholder_inputs import PromptInputsResult

        plan = self._raw_placeholder_fill_plan()
        if not plan.placeholders:
            self.app.notify("No live placeholders to fill")
            return

        self._clear_active_completion_state()
        hide_hints = getattr(self, "hide_g_prefix_hints", None)
        if callable(hide_hints):
            hide_hints()

        def _after(result: object) -> None:
            if isinstance(result, PromptInputsResult) and result.action == "apply":
                from sase.ace.tui.widgets._prompt_input_bar_placeholder_apply import (
                    apply_placeholder_values_and_notify,
                )

                apply_placeholder_values_and_notify(
                    self,
                    stack,
                    item_ids,
                    result.values.placeholders,
                    self.app.notify,
                )
                return
            self._refocus_placeholder_fill_origin(origin_item_id)

        from sase.ace.tui.modals import InputCollectionModal

        self.app.push_screen(InputCollectionModal(plan, mode="fill"), _after)

    def _refocus_placeholder_fill_origin(self, item_id: str) -> None:
        """Return focus to the pane that opened fill mode."""
        item = next(
            (
                candidate
                for candidate in self._stack.items
                if candidate.item_id == item_id
            ),
            None,
        )
        if item is None:
            return
        from sase.ace.tui.widgets.prompt_text_area import PromptTextArea

        try:
            text_area = self.query_one(f"#{self._pane_id(item)}", PromptTextArea)
        except Exception:
            return
        text_area.focus()
