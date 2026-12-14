"""Completion panel state management for PromptInputBar.

Row rendering, provider classification, and border labels live in the focused
``_prompt_input_bar_completion_panel_*`` modules; this module owns the panel
widget's lifecycle, its reserved height, and the prompt bar subtitle.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from rich.cells import cell_len
from rich.text import Text
from textual.css.query import NoMatches
from textual.widgets import Static

from sase.ace.tui.widgets._completion_accept_hints import (
    NO_ACCEPT_HINTS,
    CompletionAcceptHints,
    completion_add_key_label,
)
from sase.ace.tui.widgets._prompt_cursor_readout import (
    cursor_readout_cell_width,
    cursor_readout_position,
    format_cursor_readout,
)
from sase.ace.tui.widgets._prompt_search_readout import format_search_readout
from sase.ace.tui.widgets._prompt_input_bar_completion_panel_content import (
    build_completion_panel_content,
)
from sase.ace.tui.widgets._prompt_input_bar_completion_panel_kinds import (
    CompletionPanelKinds,
    at_reference_group_rule_needed,
)
from sase.ace.tui.widgets._prompt_input_bar_completion_panel_labels import (
    agent_completion_subtitle,
    artifact_ref_completion_subtitle,
    completion_delete_subtitle,
    completion_panel_title,
    finalizer_completion_subtitle,
    history_word_completion_subtitle,
    jinja_completion_subtitle,
    model_completion_subtitle,
    placeholder_completion_subtitle,
    prompt_word_completion_subtitle,
    macro_arg_name_completion_subtitle,
)
from sase.ace.tui.widgets._prompt_input_bar_completion_rows_simple import (
    jinja_row_styles,
)
from sase.ace.tui.widgets.artifact_ref_completion import (
    ARTIFACT_REF_COMPLETION_KIND,
)
from sase.ace.tui.widgets.file_completion import (
    COMPLETION_PANEL_BORDER_ROWS,
    COMPLETION_PANEL_MAX_HEIGHT,
    CompletionCandidate,
    completion_visible_rows,
)
from sase.ace.tui.widgets.model_alias_completion import (
    MODEL_ALIAS_MODE_SUBTITLE,
)
from sase.ace.tui.widgets.model_explicit_completion import (
    MODEL_EXPLICIT_MODE_SUBTITLE,
)
from sase.ace.tui.widgets.prompt_completion import PromptSoftCompletion
from sase.ace.tui.widgets.macro_arg_assist import (
    ActiveMacroArgHint,
    append_input_hints,
)

if TYPE_CHECKING:
    from textual.widgets import Static as _MixinBase

    from sase.ace.tui.widgets.prompt_text_area import PromptTextArea
else:
    _MixinBase = object

# Mirror styles.tcss for #prompt-completion. The panel reserves a border-box
# height capped by max-height, plus its one-row bottom margin. The border and
# max-height mirrors live in file_completion so the row budget and the height
# reservation cannot drift apart. CSS keeps text-wrap: nowrap with ellipsis
# overflow so wrapped descriptions cannot allocate extra visual rows that
# _content_line_count and _reserved_panel_rows would miss.
_PANEL_MARGIN_ROWS = 1
_JINJA_PANEL_MAX_HEIGHT = 5

# Border corners + label padding that ``render_border_label`` reserves before
# truncating the subtitle; pinned empirically by the narrow-width widget test.
_SUBTITLE_BORDER_RESERVED_CELLS = 6
_CURSOR_READOUT_DIVIDER = "  ·  "

_MODEL_SHORTCUT_SUBTITLES = frozenset(
    {MODEL_ALIAS_MODE_SUBTITLE, MODEL_EXPLICIT_MODE_SUBTITLE}
)


def _is_model_shortcut_subtitle(base: str | Text) -> bool:
    """Whether *base* is a model-completion shortcut subtitle.

    ``base`` may be a styled peek ``Text``, which is unhashable, so only
    plain strings are looked up in the set.
    """
    return isinstance(base, str) and base in _MODEL_SHORTCUT_SUBTITLES


def _reserved_panel_rows(
    line_count: int,
    max_height: int = COMPLETION_PANEL_MAX_HEIGHT,
) -> int:
    """Rows occupied by the completion panel, clamped to its CSS max-height."""
    border_box = min(line_count + COMPLETION_PANEL_BORDER_ROWS, max_height)
    return border_box + _PANEL_MARGIN_ROWS


class PromptCompletionPanel(Static):
    """The menu above the prompt. It owns the ``prompt_completion`` keymap scope.

    The focused editor handles the keys, since the menu never takes focus.
    """

    FOOTPRINT_SCOPE = "prompt_completion"


class PromptInputBarCompletionMixin(_MixinBase):
    """Completion panel, soft-completion subtitle, and argument hint rendering."""

    if TYPE_CHECKING:
        _completion_line_count: int
        _completion_panel_kind: str | None
        _completion_visible: bool
        _mode_subtitle: str
        _search_command_visible: bool
        _soft_completion_visible: bool
        _subtitle_base: str | Text

        def _launch_count_texts(self) -> tuple[Text, ...]: ...
        def _update_height(self) -> None: ...
        def _maybe_show_active_jinja_diagnostics(self) -> None: ...
        def active_text_area(self) -> PromptTextArea: ...

    def _completion_panel(self) -> Static | None:
        """Return the completion panel when it is still attached."""
        try:
            return self.query_one("#prompt-completion", Static)
        except NoMatches:
            return None

    def show_file_completions(
        self,
        token: str,
        rows: list[CompletionCandidate],
        selected_index: int,
        scroll_offset: int = 0,
        completion_kind: str = "file",
        group_rule: bool = False,
        group_directory: str = "",
        artifact_ref_payload_count: int = 0,
        artifact_ref_payload_total: int = 0,
        artifact_ref_truncated_payloads: int = 0,
        artifact_ref_files_suppressed: bool = False,
        accept_hints: CompletionAcceptHints = NO_ACCEPT_HINTS,
        word_ranking_signals: bool = True,
        placeholder_ranking_signals: bool = True,
    ) -> None:
        """Show the shared manual-completion panel with Rich styling.

        Args:
            token: Current token being completed.
            rows: Completion entries.
            selected_index: Highlighted row index.
            scroll_offset: First visible entry index for scrolling.
            completion_kind: Named provider kind used to render rows and title.
            group_rule: True when a group rule line is drawn between groups,
                which claims one of the panel's content lines.
            group_directory: Resolved directory named by an ``@`` group rule.
            accept_hints: Rows a project or model menu marks as already picked,
                and the accept keys its border names.
            word_ranking_signals: Whether smart-ranked history-word rows show
                their score meter, reason chip, and legend.
            placeholder_ranking_signals: Whether smart-ranked saved
                placeholder rows show their score meter, reason chip, and
                legend.
        """
        panel = self._completion_panel()
        if panel is None:
            return
        total = len(rows)
        if completion_kind == ARTIFACT_REF_COMPLETION_KIND:
            group_rule = group_rule and at_reference_group_rule_needed(rows)
        row_budget = completion_visible_rows(total, group_rule=group_rule)
        visible = rows[scroll_offset : scroll_offset + row_budget]
        kinds = CompletionPanelKinds.classify(completion_kind, rows)

        # A hidden panel has no measured width on its first open. The prompt
        # bar is already laid out; subtract the panel's two border and two
        # padding columns to recover the content size used after layout.
        panel_width = panel.size.width or max(0, self.size.width - 4)
        panel_inner_width = max(0, panel_width - 2)
        _clear_panel_state_classes(panel)
        try:
            app_theme = self.app.current_theme
        except Exception:
            app_theme = None
        content = build_completion_panel_content(
            kinds,
            visible,
            token=token,
            total=total,
            selected_index=selected_index,
            scroll_offset=scroll_offset,
            group_rule=group_rule,
            group_directory=group_directory,
            inner_width=panel_inner_width,
            accept_hints=accept_hints,
            word_ranking_signals=word_ranking_signals,
            placeholder_ranking_signals=placeholder_ranking_signals,
            jinja_styles=jinja_row_styles(app_theme),
        )

        panel.border_title = completion_panel_title(
            kinds,
            token,
            rows,
            group_directory,
        )

        accept_keys = (
            accept_hints.keys_label(completion_add_key_label(self.app))
            if accept_hints
            else ""
        )
        panel.set_class(bool(accept_keys), "accept-keys")
        delete_subtitle = completion_delete_subtitle(completion_kind, visible)
        if kinds.history_word and word_ranking_signals:
            panel.border_subtitle = history_word_completion_subtitle(
                visible,
                panel_inner_width,
            )
        elif kinds.prompt_word and word_ranking_signals:
            panel.border_subtitle = prompt_word_completion_subtitle(
                visible,
                panel_inner_width,
            )
        elif kinds.placeholder and placeholder_ranking_signals:
            panel.border_subtitle = placeholder_completion_subtitle(
                visible,
                panel_inner_width,
            )
        elif delete_subtitle:
            panel.border_subtitle = delete_subtitle
        elif kinds.artifact_ref:
            panel.border_subtitle = artifact_ref_completion_subtitle(
                visible,
                artifact_ref_payload_count,
                artifact_ref_payload_total,
                artifact_ref_truncated_payloads,
                panel_inner_width,
                artifact_ref_files_suppressed,
            )
        elif kinds.model:
            panel.border_subtitle = model_completion_subtitle(
                rows,
                selected_index,
                max(0, panel.size.width - 2),
                alias_shortcut=kinds.model_alias,
                explicit_shortcut=kinds.model_explicit,
                accept_keys=accept_keys,
            )
        elif kinds.vcs_project:
            panel.border_subtitle = Text(accept_keys)
        elif kinds.finalizer:
            panel.border_subtitle = finalizer_completion_subtitle(
                rows,
                selected_index,
                max(0, panel.size.width - 2),
            )
        elif kinds.directive_arg_agent or kinds.macro_arg_agent:
            panel.border_subtitle = agent_completion_subtitle(
                rows,
                selected_index,
                max(0, panel.size.width - 2),
            )
        elif kinds.macro_arg_name:
            panel.border_subtitle = macro_arg_name_completion_subtitle(
                rows,
                selected_index,
                max(0, panel.size.width - 2),
            )
        elif kinds.jinja:
            panel.border_subtitle = jinja_completion_subtitle(
                rows,
                selected_index,
                max(0, panel.size.width - 2),
            )
        else:
            panel.border_subtitle = ""

        panel.update(content)
        panel.remove_class("hidden")
        self._completion_visible = True
        self._completion_panel_kind = "completion"
        self._completion_line_count = _reserved_panel_rows(_content_line_count(content))
        shortcut_subtitle = ""
        if kinds.model_alias and kinds.model:
            shortcut_subtitle = MODEL_ALIAS_MODE_SUBTITLE
        elif kinds.model_explicit and kinds.model:
            shortcut_subtitle = MODEL_EXPLICIT_MODE_SUBTITLE
        if shortcut_subtitle:
            self._subtitle_base = shortcut_subtitle
            self.border_subtitle = self._render_subtitle(shortcut_subtitle)
        elif _is_model_shortcut_subtitle(self._subtitle_base):
            self._subtitle_base = self._mode_subtitle
            self.border_subtitle = self._render_subtitle(self._mode_subtitle)
        self._update_height()

    def hide_file_completions(self) -> None:
        """Hide the shared manual-completion panel."""
        panel = self._completion_panel()
        if panel is None:
            return
        was_jinja = self._completion_panel_kind == "jinja"
        panel.update("")
        panel.border_title = ""
        panel.border_subtitle = ""
        _clear_panel_state_classes(panel)
        panel.add_class("hidden")
        self._completion_visible = False
        self._completion_panel_kind = None
        self._completion_line_count = 0
        if _is_model_shortcut_subtitle(self._subtitle_base):
            self._subtitle_base = self._mode_subtitle
            self.border_subtitle = self._render_subtitle(self._mode_subtitle)
        self._update_height()
        if not was_jinja:
            self._maybe_show_active_jinja_diagnostics()

    def set_prompt_mode_subtitle(self, subtitle: str) -> None:
        """Set the prompt mode subtitle, preserving any visible soft suggestion."""
        self._mode_subtitle = subtitle
        if getattr(self, "_next_word_hint_visible", False):
            return
        if not self._soft_completion_visible:
            self._subtitle_base = subtitle
            self.border_subtitle = self._render_subtitle(subtitle)

    def show_next_word_hint(self, text: str | Text) -> None:
        """Render a next-word ghost, peek, or transient hint in the subtitle.

        Ghosts and transient hints pass ``str``; the mid-sentence peek
        passes a styled ``Text`` so the violet glyph and word spans
        survive subtitle composition.
        """
        if self._completion_panel_kind == "jinja":
            return
        self._next_word_hint_visible = True
        self._next_word_hint_text = text
        self._subtitle_base = text
        self.border_subtitle = self._render_subtitle(text)

    def hide_next_word_hint(self) -> None:
        """Restore the mode subtitle when no next-word hint is visible."""
        if not getattr(self, "_next_word_hint_visible", False):
            return
        self._next_word_hint_visible = False
        self._next_word_hint_text = ""
        if self._soft_completion_visible:
            return
        self._subtitle_base = self._mode_subtitle
        self.border_subtitle = self._render_subtitle(self._mode_subtitle)

    def show_soft_completion(self, suggestion: PromptSoftCompletion) -> None:
        """Render a soft completion in the prompt bar subtitle."""
        if self._completion_panel_kind == "jinja":
            return
        if getattr(self, "_next_word_hint_visible", False):
            self._soft_completion_visible = True
            return
        display = suggestion.display.replace("\n", " ").strip()
        if len(display) > 48:
            display = f"{display[:45]}..."
        self._soft_completion_visible = True
        base = f"[^L] accept {display}"
        self._subtitle_base = base
        self.border_subtitle = self._render_subtitle(base)

    def hide_soft_completion(self) -> None:
        """Restore the mode subtitle when no soft completion is visible."""
        if not self._soft_completion_visible:
            return
        self._soft_completion_visible = False
        if getattr(self, "_next_word_hint_visible", False):
            return
        self._subtitle_base = self._mode_subtitle
        self.border_subtitle = self._render_subtitle(self._mode_subtitle)

    def _render_subtitle(self, base: str | Text, *, width: int | None = None) -> Text:
        """Compose *base*, search pill, agent count, and cursor readout.

        The agent count joins the readout and shares its priority, shortened
        to the total alone unless every other part fits in full.
        The readout wins over both prompt hints and the search pill: when all
        three cannot fit the bar's usable border-label width, ``base`` is
        truncated first, then dropped, then the pill degrades to count-only,
        and finally the subtitle falls back to the readout alone. Every hint in
        ``base`` is reachable from the ``?`` help modal and ``g``-prefix hint
        panel; the readout has no other home.
        Builds a ``rich.text.Text`` rather than a markup string so literal
        ``[`` characters in *base* (e.g. ``"[Enter] send"``) are never parsed
        as markup. A peek ``Text`` is never truncated mid-word: when it no
        longer fits beside the readout (e.g. after a resize), it is dropped
        so the readout keeps priority.
        """
        if isinstance(base, Text):
            return self._render_peek_subtitle(base)
        try:
            text_area = self.active_text_area()
        except Exception:
            return Text(base, no_wrap=True)
        line, column = cursor_readout_position(text_area)
        readout = format_cursor_readout(line, column, vim_mode=text_area._vim_mode)
        divider_width = cell_len(_CURSOR_READOUT_DIVIDER)
        subtitle_width = self.size.width if width is None else width
        usable = max(0, subtitle_width - _SUBTITLE_BORDER_RESERVED_CELLS)
        search_pill = self._search_readout_pill(text_area)
        hints_width = cell_len(base) + divider_width
        if search_pill is not None:
            hints_width += cell_len(search_pill.plain) + divider_width
        readout = self._with_launch_count(readout, hints_width, usable)
        readout_width = cell_len(readout.plain)

        if search_pill is not None:
            pill_width = cell_len(search_pill.plain)
            full_width = (
                cell_len(base)
                + divider_width
                + pill_width
                + divider_width
                + readout_width
            )
            if full_width <= usable:
                result = Text(base, no_wrap=True)
                result.append(_CURSOR_READOUT_DIVIDER, style="dim")
                result.append_text(search_pill)
                result.append(_CURSOR_READOUT_DIVIDER, style="dim")
                result.append_text(readout)
                return result

            remaining = usable - pill_width - readout_width - (2 * divider_width)
            if remaining > 0:
                base_text = Text(base, no_wrap=True, overflow="ellipsis")
                base_text.truncate(remaining, overflow="ellipsis")
                result = Text(no_wrap=True)
                result.append_text(base_text)
                result.append(_CURSOR_READOUT_DIVIDER, style="dim")
                result.append_text(search_pill)
                result.append(_CURSOR_READOUT_DIVIDER, style="dim")
                result.append_text(readout)
                return result

            if pill_width + divider_width + readout_width <= usable:
                result = Text(no_wrap=True)
                result.append_text(search_pill)
                result.append(_CURSOR_READOUT_DIVIDER, style="dim")
                result.append_text(readout)
                return result

            count_pill = self._search_readout_pill(text_area, include_query=False)
            if count_pill is not None:
                count_width = cell_len(count_pill.plain)
                if count_width + divider_width + readout_width <= usable:
                    result = Text(no_wrap=True)
                    result.append_text(count_pill)
                    result.append(_CURSOR_READOUT_DIVIDER, style="dim")
                    result.append_text(readout)
                    return result

        if cell_len(base) + divider_width + readout_width <= usable:
            result = Text(base, no_wrap=True)
            result.append(_CURSOR_READOUT_DIVIDER, style="dim")
            result.append_text(readout)
            return result

        remaining = usable - divider_width - readout_width
        if remaining > 0:
            base_text = Text(base, no_wrap=True, overflow="ellipsis")
            base_text.truncate(remaining, overflow="ellipsis")
            result = Text(no_wrap=True)
            result.append_text(base_text)
            result.append(_CURSOR_READOUT_DIVIDER, style="dim")
            result.append_text(readout)
            return result

        result = Text(no_wrap=True, overflow="ellipsis")
        result.append_text(readout)
        result.truncate(usable, overflow="ellipsis")
        return result

    def _with_launch_count(self, readout: Text, hints_width: int, usable: int) -> Text:
        """Put the agent count before *readout*, as long as it fits.

        The total alone may push hints out, since it is what Enter will do.
        """
        texts = self._launch_count_texts()
        for text in texts:
            joined = Text(no_wrap=True).append_text(text)
            joined.append(_CURSOR_READOUT_DIVIDER, style="dim")
            joined.append_text(readout)
            needed = 0 if text is texts[-1] else hints_width
            if needed + cell_len(joined.plain) <= usable:
                return joined
        return readout

    def _render_peek_subtitle(self, peek: Text) -> Text:
        """Compose a styled peek with the search pill and cursor readout.

        The peek builder already degraded the peek to fit the live width,
        so this only composes: when a resize has made it stale, the peek
        is dropped (never cut) and the pill/readout contract below holds.
        """
        try:
            text_area = self.active_text_area()
        except Exception:
            return Text(peek.plain, no_wrap=True)
        line, column = cursor_readout_position(text_area)
        readout = format_cursor_readout(line, column, vim_mode=text_area._vim_mode)
        readout_width = cursor_readout_cell_width(line, column)
        divider_width = cell_len(_CURSOR_READOUT_DIVIDER)
        usable = max(0, self.size.width - _SUBTITLE_BORDER_RESERVED_CELLS)
        search_pill = self._search_readout_pill(text_area)
        peek_width = cell_len(peek.plain)

        if search_pill is not None:
            pill_width = cell_len(search_pill.plain)
            if (
                peek_width + divider_width + pill_width + divider_width + readout_width
                <= usable
            ):
                result = Text(no_wrap=True)
                result.append_text(peek.copy())
                result.append(_CURSOR_READOUT_DIVIDER, style="dim")
                result.append_text(search_pill)
                result.append(_CURSOR_READOUT_DIVIDER, style="dim")
                result.append_text(readout)
                return result
            if pill_width + divider_width + readout_width <= usable:
                result = Text(no_wrap=True)
                result.append_text(search_pill)
                result.append(_CURSOR_READOUT_DIVIDER, style="dim")
                result.append_text(readout)
                return result
            count_pill = self._search_readout_pill(text_area, include_query=False)
            if count_pill is not None:
                count_width = cell_len(count_pill.plain)
                if count_width + divider_width + readout_width <= usable:
                    result = Text(no_wrap=True)
                    result.append_text(count_pill)
                    result.append(_CURSOR_READOUT_DIVIDER, style="dim")
                    result.append_text(readout)
                    return result
        elif peek_width + divider_width + readout_width <= usable:
            result = Text(no_wrap=True)
            result.append_text(peek.copy())
            result.append(_CURSOR_READOUT_DIVIDER, style="dim")
            result.append_text(readout)
            return result

        result = Text(no_wrap=True, overflow="ellipsis")
        result.append_text(readout)
        result.truncate(usable, overflow="ellipsis")
        return result

    def _search_readout_pill(
        self,
        text_area: PromptTextArea,
        *,
        include_query: bool = True,
    ) -> Text | None:
        readout = getattr(text_area, "_search_readout", None)
        if readout is None or readout.ordinal is None or self._search_command_visible:
            return None
        return format_search_readout(
            readout,
            variables=self.app.theme_variables,
            include_query=include_query,
        )

    def show_macro_arg_hint(self, hint: ActiveMacroArgHint) -> None:
        """Show the post-accept macro argument hint panel."""
        panel = self._completion_panel()
        if panel is None:
            return
        content = Text()
        content.append(hint.reference_text, style="bold green")
        content.append(" arguments", style="dim")
        append_input_hints(
            content,
            hint.entry.inputs,
            active_index=hint.active_input_index,
            include_descriptions=True,
        )

        panel.border_title = "macro args"
        panel.border_subtitle = "[:] colon  [(] named args"
        panel.update(content)
        _clear_panel_state_classes(panel)
        panel.remove_class("hidden")
        self._completion_visible = True
        self._completion_panel_kind = "macro_arg_hint"
        self._completion_line_count = _reserved_panel_rows(_content_line_count(content))
        self._update_height()

    def show_jinja_diagnostics(self, diagnostics: object) -> None:
        """Show Jinja2 diagnostics if no higher-priority panel is active."""
        if self._completion_visible and self._completion_panel_kind != "jinja":
            return
        panel = self._completion_panel()
        if panel is None:
            return
        self.hide_soft_completion()
        content = Text()
        unknown = tuple(getattr(diagnostics, "unknown_variables", ()) or ())
        unavailable = tuple(getattr(diagnostics, "unavailable_variables", ()) or ())
        ok = bool(getattr(diagnostics, "ok", True))
        if not ok:
            line = getattr(diagnostics, "lineno", None) or 1
            message = getattr(diagnostics, "message", None) or "invalid template"
            content.append(f"L{line} ", style="bold red")
            content.append(str(message), style="red")
            panel.add_class("jinja-error")
            panel.remove_class("jinja-warning")
        elif unknown or unavailable:
            if unknown:
                label = "variable" if len(unknown) == 1 else "variables"
                content.append(f"unknown {label}: ", style="bold yellow")
                content.append(", ".join(unknown), style="yellow")
            for index, item in enumerate(unavailable):
                name = getattr(item, "name", "?")
                reason = getattr(item, "reason", "")
                if unknown or index > 0:
                    content.append("; ", style="yellow")
                content.append(f"{name}", style="bold yellow")
                if reason:
                    content.append(f": {reason}", style="yellow")
            panel.add_class("jinja-warning")
            panel.remove_class("jinja-error")
        else:
            self.hide_jinja_diagnostics()
            return

        panel.border_title = "jinja diagnostics"
        panel.border_subtitle = ""
        panel.update(content)
        panel.add_class("jinja-diagnostics")
        panel.remove_class("hidden")
        self._completion_visible = True
        self._completion_panel_kind = "jinja"
        self._completion_line_count = _reserved_panel_rows(
            _content_line_count(content),
            _JINJA_PANEL_MAX_HEIGHT,
        )
        self._update_height()

    def hide_jinja_diagnostics(self) -> None:
        """Hide the diagnostics panel when it is showing Jinja2 content."""
        if self._completion_panel_kind != "jinja":
            return
        self.hide_file_completions()


def _clear_panel_state_classes(panel: Static) -> None:
    panel.remove_class("jinja-diagnostics")
    panel.remove_class("jinja-error")
    panel.remove_class("jinja-warning")
    panel.remove_class("accept-keys")


def _content_line_count(content: Text) -> int:
    """Count explicit newline-delimited rows in *content*.

    The ``#prompt-completion`` CSS must keep wrapping disabled; a wrapped
    visual row would make this count under-reserve the prompt bar.
    """
    return len(content.plain.splitlines()) if content.plain else 0
