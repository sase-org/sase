"""Raw-placeholder write-back for live prompt-composer panes."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sase.agent.prompt_placeholder_inputs import apply_raw_placeholder_values
from sase.macro.loader_parsing import parse_yaml_front_matter
from sase.macro.raw_placeholders import raw_placeholder_fields

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from textual.widgets import Static as _MixinBase

    from sase.ace.tui.widgets.prompt_stack import PromptStackItem, PromptStackState
    from sase.ace.tui.widgets.prompt_text_area import PromptTextArea
else:
    _MixinBase = object


@dataclass(frozen=True, slots=True)
class PlaceholderApplyOutcome:
    """What happened when collected values were applied to composer panes."""

    stale: bool = False
    changed_pane_count: int = 0
    applied_name_count: int = 0
    remaining_count: int = 0
    missing_item_ids: tuple[str, ...] = ()


class PromptInputBarPlaceholderApplyMixin(_MixinBase):
    """Apply raw-tag values to the agent panes that opened the input panel."""

    if TYPE_CHECKING:
        _mode: str
        _stack: PromptStackState
        is_mounted: bool

        def _pane_id(self, item: PromptStackItem) -> str: ...
        def _sync_state_from_widgets(self) -> None: ...

    def can_apply_placeholder_values(self, stack: PromptStackState) -> bool:
        """Return whether *stack* is still owned by a live prompt-mode bar."""
        return self.is_mounted and self._mode == "prompt" and self._stack is stack

    def apply_placeholder_values(
        self,
        stack: PromptStackState,
        item_ids: tuple[str, ...],
        values: Mapping[str, str],
    ) -> PlaceholderApplyOutcome:
        """Rewrite surviving target panes in place, one undo step each."""
        unique_ids = tuple(dict.fromkeys(item_ids))
        if not self.can_apply_placeholder_values(stack):
            return PlaceholderApplyOutcome(stale=True, missing_item_ids=unique_ids)

        self._sync_state_from_widgets()
        selected_id = self._stack.selected_item.item_id
        inherited_labels = stack.inherited_placeholder_labels
        live_values = {
            name: value
            for name, value in values.items()
            if name not in inherited_labels
        }
        agent_items = {item.item_id: item for item in self._stack.agent_items}
        missing = [item_id for item_id in unique_ids if item_id not in agent_items]
        targets = [
            agent_items[item_id] for item_id in unique_ids if item_id in agent_items
        ]
        from sase.ace.tui.widgets.prompt_text_area import PromptTextArea

        text_areas = {area.id: area for area in self.query(PromptTextArea)}

        changed_pane_count = 0
        applied_names: set[str] = set()
        for item in targets:
            before = item.text
            body = parse_yaml_front_matter(before)[1]
            names_before = {
                field.text
                for field in raw_placeholder_fields(body)
                if field.text not in inherited_labels
            }
            after = apply_raw_placeholder_values(before, live_values)
            if after == before:
                continue

            pane_id = self._pane_id(item)
            text_area = text_areas.get(pane_id)
            if text_area is None or not text_area.apply_prompt_text(after):
                missing.append(item.item_id)
                continue

            changed_pane_count += 1
            applied_names.update(
                name
                for name in names_before.intersection(values)
                if after != before and values[name] != f"<{name}>"
            )

        self._sync_state_from_widgets()
        surviving_ids = {item.item_id for item in self._stack.agent_items}
        remaining_names = {
            field.text
            for item_id in unique_ids
            if item_id in surviving_ids
            for item in (agent_items.get(item_id),)
            if item is not None
            for field in raw_placeholder_fields(parse_yaml_front_matter(item.text)[1])
            if field.text not in inherited_labels
        }

        # Applying does not rebuild the stack, but explicitly restore the pane
        # that owned focus when the submit path opened the modal.
        selected_item = next(
            (item for item in self._stack.items if item.item_id == selected_id),
            None,
        )
        if selected_item is not None:
            selected_area = text_areas.get(self._pane_id(selected_item))
            if selected_area is not None:
                selected_area.focus()

        return PlaceholderApplyOutcome(
            changed_pane_count=changed_pane_count,
            applied_name_count=len(applied_names),
            remaining_count=len(remaining_names),
            missing_item_ids=tuple(dict.fromkeys(missing)),
        )


def placeholder_apply_recovery_message(
    values: Mapping[str, str],
    *,
    reason: str = "The composer is no longer available",
) -> str:
    """Return a warning that keeps typed values visible for manual recovery."""
    pairs = "\n".join(f"<{name}> → {value}" for name, value in values.items())
    if not pairs:
        return f"{reason}; no values were applied."
    return f"{reason}; no values were applied. Recover them here:\n{pairs}"


def _placeholder_apply_toast(
    outcome: PlaceholderApplyOutcome,
    item_ids: tuple[str, ...],
) -> str:
    """Format the shared completion message for submit and fill entry points."""
    if not outcome.changed_pane_count or not outcome.applied_name_count:
        message = "No placeholders changed"
    else:
        noun = "placeholder" if outcome.applied_name_count == 1 else "placeholders"
        message = (
            f"Applied {outcome.applied_name_count} {noun} "
            f"({outcome.remaining_count} remaining)"
        )

    total = len(tuple(dict.fromkeys(item_ids)))
    missing = len(set(outcome.missing_item_ids))
    if missing and total:
        message += f"; applied to {total - missing} of {total} panes"
    return message


def apply_placeholder_values_and_notify(
    bar: Any,
    stack: Any,
    item_ids: tuple[str, ...],
    values: Mapping[str, str],
    notify: Callable[..., Any],
) -> None:
    """Apply collected values and toast the shared submit/fill outcome."""
    try:
        outcome = bar.apply_placeholder_values(stack, item_ids, values)
    except Exception:
        log.warning("Could not apply values to the prompt composer", exc_info=True)
        notify(
            placeholder_apply_recovery_message(
                values,
                reason="The prompt composer could not be updated",
            ),
            severity="warning",
        )
        return
    if not isinstance(outcome, PlaceholderApplyOutcome):
        notify(
            placeholder_apply_recovery_message(
                values,
                reason="The prompt composer is no longer available",
            ),
            severity="warning",
        )
        return
    target_ids = tuple(dict.fromkeys(item_ids))
    surviving_target_count = len(set(target_ids) - set(outcome.missing_item_ids))
    if outcome.stale or not surviving_target_count:
        notify(
            placeholder_apply_recovery_message(
                values,
                reason="The prompt composer is no longer available",
            ),
            severity="warning",
        )
        return
    notify(
        _placeholder_apply_toast(outcome, target_ids),
        severity="warning" if outcome.missing_item_ids else None,
    )


__all__ = [
    "PlaceholderApplyOutcome",
    "PromptInputBarPlaceholderApplyMixin",
    "apply_placeholder_values_and_notify",
    "placeholder_apply_recovery_message",
]
