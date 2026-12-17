"""Placeholder highlighting and per-document scan caches for the prompt."""

from __future__ import annotations

import dataclasses
import time
from typing import TYPE_CHECKING, Any

from rich.style import Style
from textual.widgets._text_area import TextAreaTheme

from sase.ace.tui.widgets._jinja_highlight import (
    _JINJA_THEME_NAME,
    _MAX_OVERLAY_BYTES,
    _MAX_OVERLAY_LINES,
)
from sase.ace.tui.widgets.placeholder_completion import (
    PlaceholderCompletionResult,
    build_indexed_placeholder_completion_result,
    build_placeholder_completion_result,
    editor_range_to_offsets,
)
from sase.history.prompt_placeholders import CommonPlaceholderIndex
from sase.macro.highlight_theme import placeholder_highlight_styles
from sase.macro.placeholder_completion import PlaceholderSpan, placeholder_spans

if TYPE_CHECKING:
    from textual.widgets import TextArea as _MixinBase
else:
    _MixinBase = object


class PlaceholderHighlightMixin(_MixinBase):
    """Overlay placeholders and memoize Rust scans for one document edit."""

    if TYPE_CHECKING:

        def _absolute_offset(self, location: tuple[int, int]) -> int: ...
        def _append_highlight_span(
            self,
            start: int,
            end: int,
            style_name: str,
        ) -> None: ...

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._placeholder_cache_text: str | None = None
        self._placeholder_cached_spans: tuple[PlaceholderSpan, ...] | None = None
        # One memo slot per empty-prefix rule.  A single shared slot would
        # thrash: the auto-open path and the structured-precedence check ask
        # for different rules on the same keystroke and would evict each other
        # every time.
        self._placeholder_cached_completion_keys: dict[
            bool,
            tuple[int, int, int],
        ] = {}
        self._placeholder_cached_completions: dict[
            bool,
            PlaceholderCompletionResult | None,
        ] = {}
        super().__init__(*args, **kwargs)

    def _prompt_mount_hook(self) -> None:
        """Register placeholder styles after the shared overlay theme exists."""
        super_hook = getattr(super(), "_prompt_mount_hook", None)
        if callable(super_hook):
            super_hook()
        self._register_placeholder_text_area_theme()

    def _app_theme_changed(self) -> None:
        super_changed = getattr(super(), "_app_theme_changed", None)
        if callable(super_changed):
            super_changed()
        self._register_placeholder_text_area_theme()

    def _register_jinja_text_area_theme(self) -> None:
        register_jinja = getattr(super(), "_register_jinja_text_area_theme", None)
        if callable(register_jinja):
            register_jinja()
        self._register_placeholder_text_area_theme(_JINJA_THEME_NAME, apply=False)

    def _build_highlight_map(self) -> None:
        super()._build_highlight_map()
        text = self.text
        if "<" not in text or ">" not in text:
            return
        if len(text.encode("utf-8")) > _MAX_OVERLAY_BYTES:
            return
        if text.count("\n") > _MAX_OVERLAY_LINES:
            return

        for span in self._placeholder_spans_for_document():
            if not span.raw:
                continue
            full_range = editor_range_to_offsets(text, span.range)
            inner_range = editor_range_to_offsets(text, span.inner_range)
            if full_range is None or inner_range is None:
                continue
            full_start, full_end = full_range
            inner_start, inner_end = inner_range
            if text[inner_start:inner_end] in getattr(
                self, "_inherited_placeholder_labels", frozenset()
            ):
                continue
            self._append_highlight_span(
                full_start,
                inner_start,
                "placeholder.delimiter",
            )
            self._append_highlight_span(
                inner_start,
                inner_end,
                "placeholder.inner",
            )
            self._append_highlight_span(
                inner_end,
                full_end,
                "placeholder.delimiter",
            )

    def _placeholder_completion_at_cursor(
        self,
        *,
        include_common_when_prefix_empty: bool = False,
    ) -> PlaceholderCompletionResult | None:
        """Return a completion payload cached for the current text and cursor.

        The memo key must cover every input the payload depends on, not just
        the document position: the saved-placeholder cache generation belongs
        in it too, so a menu opened against a cold cache recomputes once the
        saved group lands.  A missing member here is the most likely way to end
        up staring at a stale menu.  The empty-prefix rule selects the slot
        rather than joining the key, so the two rules coexist instead of
        evicting each other.

        Ranking depends on the prompt text and the warm index.  The slot map
        is already cleared on every text change, and the generation covers a
        rebuilt index, so the context-dependent result does not need extra
        key members.  ``now`` is captured per miss and passed explicitly so
        tests can pin recency.
        """
        text = self.text
        self._invalidate_placeholder_cache_for(text)
        cursor_offset = self._absolute_offset(self.cursor_location)
        slot = include_common_when_prefix_empty
        key = (cursor_offset, len(text), self._common_placeholders_generation())
        if self._placeholder_cached_completion_keys.get(slot) != key:
            self._placeholder_cached_completions[slot] = (
                self._build_placeholder_completion_result(
                    text,
                    cursor_offset,
                    include_common_when_prefix_empty=include_common_when_prefix_empty,
                )
            )
            self._placeholder_cached_completion_keys[slot] = key
        return self._placeholder_cached_completions[slot]

    def _build_placeholder_completion_result(
        self,
        text: str,
        cursor_offset: int,
        *,
        include_common_when_prefix_empty: bool,
    ) -> PlaceholderCompletionResult | None:
        if self._common_placeholder_index_available():
            index = self._common_placeholder_index()
            if index is None:
                return build_placeholder_completion_result(
                    text,
                    cursor_offset,
                    (),
                    include_common_when_prefix_empty=include_common_when_prefix_empty,
                )
            return build_indexed_placeholder_completion_result(
                text,
                cursor_offset,
                index,
                now=time.time(),
                smart=self._placeholder_ranking_is_smart(),
                include_common_when_prefix_empty=include_common_when_prefix_empty,
            )
        return build_placeholder_completion_result(
            text,
            cursor_offset,
            self._common_placeholders(),
            include_common_when_prefix_empty=include_common_when_prefix_empty,
        )

    def _common_placeholder_index_available(self) -> bool:
        """Return whether the app exposes a warm placeholder-index provider."""
        return callable(getattr(self.app, "common_placeholder_index", None))

    def _common_placeholder_index(self) -> CommonPlaceholderIndex | None:
        """Return the app's warm placeholder index without touching disk."""
        provider = getattr(self.app, "common_placeholder_index", None)
        if not callable(provider):
            return None
        try:
            index = provider()
        except Exception:
            return None
        return index if isinstance(index, CommonPlaceholderIndex) else None

    def _placeholder_ranking_is_smart(self) -> bool:
        """Return whether saved placeholders use smart ranking."""
        settings_fn = getattr(self, "_prompt_completion_settings", None)
        if not callable(settings_fn):
            return True
        try:
            return settings_fn().placeholder_ranking != "recent"
        except Exception:
            return True

    def _common_placeholders(self) -> list[str]:
        """Return the app's warm saved-placeholder list without touching disk."""
        provider = getattr(self.app, "common_placeholders", None)
        if not callable(provider):
            return []
        try:
            placeholders = provider()
        except Exception:
            return []
        return placeholders if isinstance(placeholders, list) else []

    def _common_placeholders_generation(self) -> int:
        """Return the app cache generation folded into the memo key."""
        provider = getattr(self.app, "common_placeholders_generation", None)
        if not callable(provider):
            return 0
        try:
            generation = provider()
        except Exception:
            return 0
        return generation if isinstance(generation, int) else 0

    def _placeholder_spans_for_document(self) -> tuple[PlaceholderSpan, ...]:
        """Return spans cached for the current prompt text."""
        text = self.text
        self._invalidate_placeholder_cache_for(text)
        if self._placeholder_cached_spans is None:
            self._placeholder_cached_spans = placeholder_spans(text)
        return self._placeholder_cached_spans

    def _invalidate_placeholder_cache_for(self, text: str) -> None:
        if self._placeholder_cache_text == text:
            return
        self._placeholder_cache_text = text
        self._placeholder_cached_spans = None
        self._placeholder_cached_completion_keys.clear()
        self._placeholder_cached_completions.clear()

    def _register_placeholder_text_area_theme(
        self,
        theme_name: str | None = None,
        *,
        apply: bool = True,
    ) -> None:
        active_name = theme_name or str(getattr(self, "theme", "css") or "css")
        base = self._resolve_placeholder_base_theme(active_name)
        syntax_styles = dict(base.syntax_styles)
        app_theme = self.app.current_theme
        styles = placeholder_highlight_styles(
            accent=app_theme.accent,
            secondary=app_theme.secondary,
        )
        syntax_styles.update(
            {
                "placeholder.delimiter": Style(
                    color=styles.delimiter.color,
                    dim=styles.delimiter.dim,
                ),
                "placeholder.inner": Style(
                    color=styles.inner.color,
                    bold=styles.inner.bold,
                ),
            }
        )
        theme = dataclasses.replace(
            base,
            name=active_name,
            syntax_styles=syntax_styles,
        )
        self.register_theme(theme)
        if apply:
            self._set_theme(theme.name)

    def _resolve_placeholder_base_theme(self, theme_name: str) -> TextAreaTheme:
        try:
            theme: TextAreaTheme | None = self._themes[theme_name]
        except KeyError:
            theme = TextAreaTheme.get_builtin_theme(theme_name)
        if theme is None:
            fallback = TextAreaTheme.get_builtin_theme("css")
            assert fallback is not None
            return fallback
        return theme
