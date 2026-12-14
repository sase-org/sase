"""PromptTextArea key dispatch.

Composes the prompt pane's key-handling mixin chain and adds its top layer: the
``_on_key`` interceptor, submit / cancel / history chords, mode routing, and
INSERT-mode completion navigation. The lower layers live in
:mod:`~sase.ace.tui.widgets._prompt_text_area_key_g_prefix` (the prompt-local
``Ctrl+G`` prefix) and
:mod:`~sase.ace.tui.widgets._prompt_text_area_key_pairing` (Jinja / bracket
auto-pairs and planned text edits).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from textual.events import Key

from sase.ace.tui._app_watchers_footprint import note_scoped_key
from sase.ace.tui.keymaps import (
    mac_option_key,
    pressed_key,
    split_key_alternatives,
)
from sase.ace.tui.prompt_submission_settings import (
    DEFAULT_PROMPT_SUBMISSION_SETTINGS,
    PromptSubmissionSettings,
)
from sase.ace.tui.widgets._completion_accept_hints import completion_add_binding
from sase.ace.tui.widgets._model_effort_spacer import find_model_effort_spacer
from sase.ace.tui.widgets._prompt_bullet_editing import plan_prompt_bullet_shift
from sase.ace.tui.widgets._prompt_ordered_shift_editing import (
    plan_prompt_ordered_shift,
)
from sase.ace.tui.widgets._prompt_text_area_bar import prompt_bar_class
from sase.ace.tui.widgets._prompt_text_area_key_g_prefix import (
    PromptTextAreaKeyGPrefixMixin,
)
from sase.ace.tui.widgets._prompt_text_area_key_pairing import (
    PromptTextAreaKeyPairingMixin,
    plan_macro_spacer_pair_conversion,
)
from sase.ace.tui.widgets.history_word_completion import (
    HISTORY_WORD_COMPLETION_KIND,
    HistoryWordCompletionPlaceholder,
)
from sase.ace.tui.widgets.next_word_menu import NEXT_WORD_COMPLETION_KIND
from sase.ace.tui.widgets.prompt_word_completion import PROMPT_WORD_COMPLETION_KIND
from sase.ace.tui.widgets.vim_text_area import INSERT_NORMAL_MODE_KEYS

# Completion kinds where a second Ctrl+T on the open menu accepts the
# highlighted row instead of re-dispatching.
WORD_MENU_CTRL_T_ACCEPT_KINDS = frozenset(
    {
        PROMPT_WORD_COMPLETION_KIND,
        HISTORY_WORD_COMPLETION_KIND,
        NEXT_WORD_COMPLETION_KIND,
    }
)

if TYPE_CHECKING:
    from sase.ace.tui.widgets._vcs_mru_cycling import VcsMruCycleKey
    from sase.ace.tui.widgets.file_completion import CompletionCandidate
    from sase.ace.tui.widgets.prompt_completion import PromptCompletionSettings
    from sase.ace.tui.widgets.prompt_text_area import PromptTextArea
    from sase.ace.tui.widgets.macro_arg_assist import (
        ActiveMacroArgHint,
        PendingMacroCompletionSpacer,
    )


def _is_auto_macro_menu_character(character: str | None) -> bool:
    """Return True for printable non-whitespace inserted characters."""
    return (
        character is not None
        and len(character) == 1
        and character.isprintable()
        and not character.isspace()
    )


class PromptTextAreaKeyHandlingMixin(
    PromptTextAreaKeyGPrefixMixin,
    PromptTextAreaKeyPairingMixin,
):
    """PromptTextArea key handling kept separate from widget construction."""

    if TYPE_CHECKING:
        _active_macro_arg_hint: ActiveMacroArgHint | None
        _pending_macro_completion_spacer: PendingMacroCompletionSpacer | None
        _completion_kind: str
        _file_completion_active: bool
        _file_completion_candidates: list[CompletionCandidate]
        _file_completion_index: int
        _pending_keys: str
        _vcs_mru_index: int | None
        _vcs_mru_ring: tuple[str, ...] | None
        _vcs_mru_ring_generation: int | None
        _vim_mode: str

        def _absolute_offset(self, location: tuple[int, int]) -> int: ...
        def _artifact_ref_sync_trigger(self) -> str | None: ...
        def _start_artifact_ref_sync(self, kind: str) -> None: ...
        def _accept_file_completion(self) -> bool: ...
        def _accept_or_build_soft_completion(self) -> bool: ...
        def _apply_macro_colon_arg_hint(self) -> bool: ...
        def _apply_macro_named_arg_hint(self) -> bool: ...
        def _can_apply_macro_arg_action(self) -> bool: ...
        def _clear_insert_g_prefix(self) -> None: ...
        def _clear_normal_g_prefix(self) -> None: ...
        def _clear_file_completion(
            self,
            *,
            clear_macro_arg_hint: bool = True,
        ) -> None: ...
        def _clear_soft_completion(
            self,
            *,
            cancel_timer: bool = False,
        ) -> None: ...
        def _clear_macro_arg_hint(self) -> None: ...
        def _consume_macro_completion_spacer(
            self,
            pending: PendingMacroCompletionSpacer,
            character: str | None,
        ) -> bool: ...
        def _consume_macro_completion_spacer_for_tabstop(
            self,
            pending: PendingMacroCompletionSpacer,
            *,
            retreat: bool,
        ) -> bool: ...
        def _add_file_completion(self) -> bool: ...
        def _completion_supports_add(self) -> bool: ...
        def _delete_selected_file_completion(self) -> bool: ...
        def _completion_supports_delete(self) -> bool: ...
        def _enter_normal_mode(self) -> None: ...
        def _find_prompt_bar(self) -> Any: ...
        def _handle_normal_mode_key(self, event: Key) -> bool: ...
        def _handle_prompt_search_key(self, event: Key) -> bool: ...
        def _reset_vcs_mru_cycle_state(self) -> None: ...
        def _handle_vcs_mru_cycle_key(self, key: VcsMruCycleKey) -> bool: ...
        def _handle_visual_mode_key(self, event: Key) -> bool: ...
        def _is_prompt_search_active(self) -> bool: ...
        def _move_file_completion(self, delta: int) -> bool: ...
        def _on_prompt_completion_context_changed(self) -> None: ...
        def _prompt_completion_settings(self) -> PromptCompletionSettings: ...
        def _next_word_ghost_visible(self) -> bool: ...
        def _next_word_ghost_at_eol(self) -> bool: ...
        def _next_word_peek_visible(self) -> bool: ...
        def _accept_next_word_one(self) -> bool: ...
        def _accept_next_word_all(self) -> bool: ...
        def _explicit_next_word_ctrl_t(self) -> bool: ...
        def _maybe_auto_next_word_ghost(self, character: str | None) -> bool: ...
        def _clear_next_word_chain(self) -> None: ...
        def _validate_next_word_ghost(self) -> None: ...
        def _open_recursive_file_finder(self) -> None: ...
        def _open_submit_choice_panel(self) -> None: ...
        def _refresh_file_completion_from_cursor(self) -> None: ...
        def _refresh_macro_arg_hint_from_cursor(self) -> None: ...
        def _try_advance_tabstop(self) -> bool: ...
        def _try_retreat_tabstop(self) -> bool: ...
        def _try_auto_placeholder_completion(self) -> bool: ...
        def _try_auto_jinja_completion(self) -> bool: ...
        def _try_expand_snippet(self) -> bool: ...
        def _try_auto_prompt_reference_completion(self) -> bool: ...
        def _try_file_completion_tab(self) -> bool: ...
        def _try_macro_arg_name_completion_cycle(
            self,
            *,
            last: bool = False,
        ) -> bool: ...
        def _try_vcs_project_completion(self) -> bool: ...
        def _absolute_offset(self, location: tuple[int, int]) -> int: ...
        def _replace_absolute_range(
            self,
            start_offset: int,
            end_offset: int,
            replacement: str,
        ) -> None: ...
        def action_open_prompt_history(self) -> None: ...
        def action_submit_prompt(self) -> None: ...

    def _prompt_submission_settings(self) -> PromptSubmissionSettings:
        """Return cached prompt-submission settings from the app."""
        getter = getattr(self.app, "get_prompt_submission_settings", None)
        if callable(getter):
            value = getter()
            if isinstance(value, PromptSubmissionSettings):
                return value
        return DEFAULT_PROMPT_SUBMISSION_SETTINGS

    def _plain_enter_opens_submit_choice(self, bar: Any | None) -> bool:
        """Return whether plain Enter should open the launch chooser."""
        if bar is None or bar._mode != "prompt":
            return False
        if not self._prompt_submission_settings().confirm_on_enter:
            return False
        if bar._stack.selected_item.is_auxiliary_pane:
            return False
        return any(text.strip() for text in bar.all_prompt_texts())

    def _try_model_effort_spacer_rewrite(self) -> bool:
        """Replace the space after ``%m:<model> `` with ``@`` for effort completion."""
        if not self.selection.is_empty:
            return False
        row, col = self.cursor_location
        space_col = find_model_effort_spacer(self.document.get_line(row), col)
        if space_col is None:
            return False
        start = self._absolute_offset((row, space_col))
        self._replace_absolute_range(start, start + 1, "@")
        return True

    def _open_auto_reference_completion_after_change(
        self,
        character: str | None,
    ) -> None:
        settings = self._prompt_completion_settings()
        if (
            self._vim_mode == "insert"
            and not self._file_completion_active
            and _is_auto_macro_menu_character(character)
            and self._try_auto_jinja_completion()
        ):
            self._refresh_macro_arg_hint_from_cursor()
            self._on_prompt_completion_context_changed()
            return
        if (
            self._vim_mode == "insert"
            and not self._file_completion_active
            and settings.auto != "off"
            and self._try_auto_placeholder_completion()
        ):
            self._refresh_macro_arg_hint_from_cursor()
            self._on_prompt_completion_context_changed()
            return
        if (
            self._vim_mode == "insert"
            and not self._file_completion_active
            and (
                settings.auto_macro_menu
                or settings.auto_directive_menu
                or settings.auto_artifact_menu
            )
            and _is_auto_macro_menu_character(character)
        ):
            self._try_auto_prompt_reference_completion()
        self._refresh_macro_arg_hint_from_cursor()
        self._on_prompt_completion_context_changed()

    async def _on_key(self, event: Key) -> None:
        """Intercept keys before TextArea's default handler inserts characters."""
        # A just-accepted no-required-input macro left a trailing spacer
        # (``#name ``). An immediate comma replaces it for both no-input and
        # optional-only entries; an immediate colon does so only for
        # optional-only entries, and an immediate opening parenthesis consumes
        # the spacer alongside pairing for optional-only entries. An immediate
        # Tab / Shift+Tab that jumps to another snippet tabstop deletes the
        # spacer instead of rewriting it, and is handled in the ``tab`` branch
        # below rather than here because tabstop jumps are INSERT-mode only.
        # The spacer is a one-shot convenience: any other key or invalidated
        # text/cursor drops the pending state.
        pending_spacer = self._pending_macro_completion_spacer
        if pending_spacer is not None:
            self._pending_macro_completion_spacer = None
            if self._consume_macro_completion_spacer(
                pending_spacer,
                event.character,
            ):
                self._refresh_file_completion_from_cursor()
                self._open_auto_reference_completion_after_change(event.character)
                event.stop()
                event.prevent_default()
                return
            if event.character == "(" and pending_spacer.has_optional_inputs:
                start, end = self.selection
                if self._vim_mode == "insert" and start == end:
                    text = self.text
                    offset = self._absolute_offset(self.cursor_location)
                    plan = plan_macro_spacer_pair_conversion(
                        text,
                        offset,
                        self.cursor_location,
                        pending_spacer,
                    )
                    if plan is not None:
                        self._apply_planned_text_edit(plan, remap_dot_capture=True)
                        self._open_auto_reference_completion_after_change(
                            event.character
                        )
                        event.stop()
                        event.prevent_default()
                        return

        if self._is_prompt_search_active():
            self._clear_insert_g_prefix()
            self._clear_normal_g_prefix()
            if self._handle_prompt_search_key(event):
                event.stop()
                event.prevent_default()
                return

        if self._handle_insert_g_prefix_key(event):
            event.stop()
            event.prevent_default()
            return

        if self._handle_normal_g_prefix_key(event):
            event.stop()
            event.prevent_default()
            return

        if event.key == "enter":
            if self._vim_mode == "normal" and self._pending_keys == "g":
                if self._handle_normal_mode_key(event):
                    event.stop()
                    event.prevent_default()
                    return
            event.stop()
            event.prevent_default()
            bar = self._find_prompt_bar()
            if self._plain_enter_opens_submit_choice(bar):
                self._open_submit_choice_panel()
            else:
                self._clear_macro_arg_hint()
                self.action_submit_prompt()
            return

        # Active-pane stash. ``^S`` is prompt-local in every vim mode.
        if event.key == "ctrl+s":
            event.stop()
            event.prevent_default()
            bar = self._find_prompt_bar()
            if bar is not None:
                bar.stash_active_pane()
            return

        if event.key == "ctrl+c":
            event.stop()
            event.prevent_default()
            self._clear_file_completion()
            self._clear_soft_completion(cancel_timer=True)
            self._clear_macro_arg_hint()
            self._clear_next_word_chain()
            bar = self._find_prompt_bar()
            if bar:
                bar.action_cancel()
            return

        if event.key == "ctrl+k":
            event.stop()
            event.prevent_default()
            self.action_open_prompt_history()
            return

        # Stack pane focus/reorder, add-pane, and frontmatter toggle live on
        # the prompt ``g`` prefix (see PromptTextAreaKeyGPrefixMixin). Bare
        # ``J`` / ``K`` stay with vim; Up/Down fall through to TextArea
        # cursor movement.

        if self._vim_mode in {"visual", "visual_line"}:
            if self._handle_visual_mode_key(event):
                event.stop()
                event.prevent_default()
            elif event.key == "ctrl+g":
                event.stop()
                event.prevent_default()
            return

        if self._vim_mode == "normal":
            # Bare and continuation ``Ctrl+G`` are already consumed above by
            # ``_handle_normal_g_prefix_key`` (the prompt-local ``^G`` prefix), so
            # this branch only handles the remaining vim normal-mode keys.
            if self._handle_normal_mode_key(event):
                event.stop()
                event.prevent_default()
            return

        # INSERT mode: Escape / Ctrl+] dismiss any active completion UI and
        # enter NORMAL mode. ``_enter_normal_mode`` already clears manual
        # completion, soft completion, and macro arg hints, so an open
        # completion menu and the no-completion path both land in NORMAL mode
        # through the same transition helper.
        if event.key in INSERT_NORMAL_MODE_KEYS:
            event.stop()
            event.prevent_default()
            self._enter_normal_mode()
            return

        # Ctrl+R: open the recursive fuzzy file finder. Works whether or not
        # the Ctrl+T completion panel is open; when it is, Case A derives the
        # recursive root from the currently-selected entry.
        if event.key == "ctrl+r":
            event.stop()
            event.prevent_default()
            self._open_recursive_file_finder()
            return

        if self._active_macro_arg_hint is not None and event.character in (":", "("):
            if self._can_apply_macro_arg_action():
                event.stop()
                event.prevent_default()
                if event.character == ":":
                    self._apply_macro_colon_arg_hint()
                else:
                    self._apply_macro_named_arg_hint()
                return
            self._clear_macro_arg_hint()

        # Active manual completion navigation / acceptance.
        if self._file_completion_active:
            if event.key in ("ctrl+n", "down"):
                event.stop()
                event.prevent_default()
                self._move_file_completion(1)
                return
            if event.key in ("ctrl+p", "up"):
                event.stop()
                event.prevent_default()
                self._move_file_completion(-1)
                return
            # ``Ctrl+F`` accepts only while a menu is open; otherwise its
            # readline forward-motion binding still fires. ``Ctrl+E`` always
            # falls through to readline end-of-line, and ``Ctrl+L`` remains
            # the compatibility alias for an open manual menu.
            if event.key in ("ctrl+f", "ctrl+l"):
                event.stop()
                event.prevent_default()
                self._accept_file_completion()
                return
            # The project and model menus have a second, configurable accept
            # that keeps the current picks. Everywhere else the same key keeps
            # its usual job, such as ``Alt+F`` word motion.
            # A Mac types a symbol such as ``ƒ`` for an Option key by default.
            # No project or model name has one, so the symbol counts here too.
            if self._completion_supports_add():
                add_keys = split_key_alternatives(completion_add_binding(self.app))
                if (
                    pressed_key(event) in add_keys
                    or mac_option_key(event.character) in add_keys
                ):
                    event.stop()
                    event.prevent_default()
                    self._add_file_completion()
                    bar = self._find_prompt_bar()
                    if bar is not None:
                        note_scoped_key(bar._completion_panel(), "add")
                    return
            if event.key == "ctrl+d" and self._completion_supports_delete():
                event.stop()
                event.prevent_default()
                self._delete_selected_file_completion()
                return
            # A second Ctrl+T on an open prompt-word or history-word menu
            # accepts the highlighted row. The loading placeholder still
            # falls through to the Ctrl+T dispatch below, which refreshes
            # once the cache is warm.
            if (
                event.key == "ctrl+t"
                and self._completion_kind in WORD_MENU_CTRL_T_ACCEPT_KINDS
                and 0
                <= self._file_completion_index
                < len(self._file_completion_candidates)
            ):
                selected = self._file_completion_candidates[self._file_completion_index]
                if not isinstance(selected.metadata, HistoryWordCompletionPlaceholder):
                    event.stop()
                    event.prevent_default()
                    self._accept_file_completion()
                    return

        # Ghost/peek accept-all on ``ctrl+l`` before soft completion. Pane
        # focus moved to the normal-mode ``K`` / ``J`` keys, so an
        # unconsumed ``ctrl+l`` still falls through to ``dismiss_toasts``.
        if event.key == "ctrl+l" and (
            self._next_word_ghost_visible() or self._next_word_peek_visible()
        ):
            event.stop()
            event.prevent_default()
            self._accept_next_word_all()
            return
        # Fish parity only at the true end of line: ``Alt+F`` takes one
        # ghost word there, and stays word motion before a closing tail.
        if pressed_key(event) == "alt+f" and self._next_word_ghost_at_eol():
            event.stop()
            event.prevent_default()
            self._accept_next_word_one()
            return
        # Insert-mode ``ctrl+l`` accepts a soft completion when one is pending;
        # pane focus moved to the normal-mode ``K`` / ``J`` keys, so there is no
        # longer a focus fallback here -- an unconsumed ``ctrl+l`` falls through
        # to the app-level ``dismiss_toasts`` binding as before.
        if event.key == "ctrl+l" and self._accept_or_build_soft_completion():
            event.stop()
            event.prevent_default()
            return

        if event.key == "ctrl+n":
            event.stop()
            event.prevent_default()
            if self._try_macro_arg_name_completion_cycle():
                return
            self._handle_vcs_mru_cycle_key("ctrl+n")
            return

        if event.key == "ctrl+p":
            event.stop()
            event.prevent_default()
            if self._try_macro_arg_name_completion_cycle(last=True):
                return
            self._handle_vcs_mru_cycle_key("ctrl+p")
            return

        # Ctrl+T ladder rows 2-3 before the manual dispatcher (row 4).
        # Row 2 takes the visible ghost's or revealed peek's first word;
        # row 3 handles chains armed by a commit, an accept, or an
        # explicit press, plus pending peeks. An ``auto``-typed chain with
        # nothing to reveal falls through to the manual dispatcher (row 4).
        if event.key == "ctrl+t" and (
            self._next_word_ghost_visible() or self._next_word_peek_visible()
        ):
            event.stop()
            event.prevent_default()
            self._clear_soft_completion(cancel_timer=True)
            self._accept_next_word_one()
            return
        if event.key == "ctrl+t" and self._explicit_next_word_ctrl_t():
            event.stop()
            event.prevent_default()
            self._clear_soft_completion(cancel_timer=True)
            return
        # Ctrl+T in INSERT mode: dispatch manual prompt completion.
        if event.key == "ctrl+t":
            event.stop()
            event.prevent_default()
            self._clear_soft_completion(cancel_timer=True)
            self._try_file_completion_tab()
            return

        # Tab / Shift+Tab in INSERT mode do useful snippet work first. Only
        # when expansion or tabstop movement reports no action do the keys fall
        # back to shifting the supported list item on the current logical line.
        if event.key in {"tab", "shift+tab"}:
            event.stop()
            event.prevent_default()
            self._clear_soft_completion(cancel_timer=True)
            if pending_spacer is not None and (
                self._consume_macro_completion_spacer_for_tabstop(
                    pending_spacer,
                    retreat=event.key == "shift+tab",
                )
            ):
                return
            if event.key == "shift+tab":
                if self._try_retreat_tabstop():
                    return
            elif self._try_expand_snippet() or self._try_advance_tabstop():
                return

            start, end = self.selection
            if start == end:
                offset = self._absolute_offset(self.cursor_location)
                dedent = event.key == "shift+tab"
                plan = plan_prompt_ordered_shift(
                    self.text,
                    offset,
                    dedent=dedent,
                ) or plan_prompt_bullet_shift(
                    self.text,
                    offset,
                    dedent=dedent,
                )
                if plan is not None:
                    self._apply_planned_text_edit(
                        plan,
                        remap_dot_capture=True,
                    )
                    return
            return

        if self._try_jinja_auto_pair(event):
            event.stop()
            event.prevent_default()
            return

        if self._try_prompt_text_pair_edit(event):
            event.stop()
            event.prevent_default()
            return

        # Detect the '@<kind>::' ref-sync gesture before the second ':' is
        # inserted: consumed entirely by `_artifact_ref_sync_trigger`'s guards.
        if event.character == ":":
            sync_kind = self._artifact_ref_sync_trigger()
            if sync_kind is not None:
                event.stop()
                event.prevent_default()
                self._start_artifact_ref_sync(sync_kind)
                return

        # Detect '#@' trigger before the '@' is inserted (skip in feedback mode).
        if event.character == "@":
            bar = self._find_prompt_bar()
            if (
                bar
                and bar._mode == "prompt"
                and self._try_model_effort_spacer_rewrite()
            ):
                event.stop()
                event.prevent_default()
                self._refresh_file_completion_from_cursor()
                self._open_auto_reference_completion_after_change("@")
                return
            if bar and bar._mode != "feedback":
                row, col = self.cursor_location
                if col > 0:
                    line = self.document.get_line(row)
                    if line[col - 1] == "#":
                        PromptInputBar = prompt_bar_class()
                        # Capture the exact origin so the selector targets this
                        # pane even if focus or the active pane changes while the
                        # modal is open. The trigger range covers the literal
                        # '#' (the '@' was prevented), so insertion can replace
                        # only the suffix after it.
                        bar.post_message(
                            PromptInputBar.SnippetRequested(
                                origin_bar=bar,
                                origin_text_area=cast("PromptTextArea", self),
                                origin_pane_id=self.id or "",
                                trigger_range=((row, col - 1), (row, col)),
                            )
                        )
                        event.stop()
                        event.prevent_default()
                        return
        await super()._on_key(event)

        # Reset VCS MRU cycling on any non-cycling keypress.
        if self._vcs_mru_index is not None:
            self._reset_vcs_mru_cycle_state()

        self._refresh_file_completion_from_cursor()
        # Auto-open the ``+`` project completion menu when ``+`` completes
        # a valid trigger token. The refresh above already narrows an open menu,
        # so only try to open when one is not already active.
        if (
            event.character == "+"
            and self._vim_mode == "insert"
            and not self._file_completion_active
        ):
            self._try_vcs_project_completion()
        self._open_auto_reference_completion_after_change(event.character)
        # Automatic ghost in auto mode: a typed non-word character after
        # a word predicts the next words, while a typed word character
        # requests a mid-word completion instead. Both reuse the
        # ghost-chain acceptance and clearing contract.
        self._maybe_auto_next_word_ghost(event.character)
