"""Option-list rebuild, group banners, and row visuals for the Updates tab.

Split of :mod:`sase.ace.tui.modals.plugins_browser_rendering`. This module
is private; :class:`PluginsBrowserRenderingOptionsMixin` is public so the
facade can compose it without importing ``_``-prefixed names.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from rich.console import RenderableType
from rich.text import Text
from textual.widgets import OptionList
from textual.widgets.option_list import Option

from sase.ace.tui.util.selection import (
    ProgrammaticSelectionGuard,
    restore_selection_by_identity,
)
from sase.ace.tui.widgets.update_accents import (
    AGENT_CLI_ACCENT,
    UPDATE_CAUTION_ACCENT,
    UPDATES_ACCENT,
)
from sase.plugins.catalog import PluginCatalogEntry
from sase.plugins.render_common import _COMMUNITY_STYLE

from .plugins_browser_constants import (
    _HEADER_PREFIX,
    _ROW_PREFIX,
)
from .plugins_browser_row_layout import (
    PluginsBrowserRowLayout,
    PluginsBrowserRowVisual,
    build_row_layout,
)
from .plugins_browser_rows import (
    UpdateRow,
    group_rows,
    select_rows,
)

_GROUP_LABELS = {
    "sase": "SASE",
    "plugins": "Plugins",
    "agent-clis": "Agent CLIs",
}
_GROUP_ACCENTS = {
    "sase": UPDATES_ACCENT,
    "plugins": "#AF87FF",
    "agent-clis": AGENT_CLI_ACCENT,
}
_GROUP_FAILURE_SOURCES = {
    "sase": "SASE",
    "plugins": "Plugins",
    "agent-clis": "Agent CLIs",
}
_GROUP_HEADER_IDS = {
    "sase": "__header__sase",
    "plugins": "__header__group-plugins",
    "agent-clis": "__header__agent-clis",
}


def _prompt_signature(prompt: object) -> tuple[object, ...]:
    signature = getattr(prompt, "signature", None)
    if signature is not None:
        return ("visual", signature)
    plain = getattr(prompt, "plain", None)
    if plain is None:
        plain = str(prompt)
    spans = getattr(prompt, "spans", ())
    style = getattr(prompt, "style", "")
    return (
        "rich",
        plain,
        str(style),
        tuple((span.start, span.end, str(span.style)) for span in spans),
    )


class PluginsBrowserRenderingOptionsMixin:
    """Build the Updates option list, group chrome, and row visuals."""

    if TYPE_CHECKING:
        _filter_text: str
        _grouped: list[tuple[str, str, list[UpdateRow]]]
        _restore_key: str | None
        _row_logical_row: dict[str, int]
        _row_option_index: dict[str, int]
        _rows: tuple[UpdateRow, ...]
        _rows_by_key: dict[str, UpdateRow]
        _session_state: Any
        _selection_guard: ProgrammaticSelectionGuard

        def _declared_preview_for_entry(self, entry: PluginCatalogEntry) -> Any: ...

        def _failed_source_lines(self) -> tuple[tuple[str, str], ...]: ...

        def _hints(self) -> str: ...

        def _option_list(self) -> OptionList | None: ...

        def _prune_marks(self) -> None: ...

        def _render_detail_now(self, *, force: bool = False) -> None: ...

        def _sync_header(self) -> None: ...

        def _sync_state_visibility(self) -> None: ...

        def _update_static(self, selector: str, content: RenderableType) -> None: ...

        def jump_hint_for(self, index: int) -> str | None: ...

        def reset_jump_state(self, *, repaint: bool = False) -> None: ...

    def _render_all(self) -> None:
        # A reload can add, drop, or reorder rows, so any painted hints and the
        # back stack's indices are dropped before the rows are rebuilt below.
        self.reset_jump_state()
        self._rebuild_groups()
        self._prune_marks()
        self._sync_header()
        self._update_static("#updates-hints", self._hints())
        self._rebuild_options()
        self._sync_state_visibility()
        self._render_detail_now(force=True)

    def _rebuild_groups(self) -> None:
        self._grouped = select_rows(
            self._rows,
            needle=self._filter_text.strip().casefold(),
        )

    def _rebuild_options(self, *, reuse_options: bool = False) -> None:
        option_list = self._option_list()
        if option_list is None:
            return
        preferred = self._restore_key or self._session_state.rows.identity
        self._restore_key = None
        rows = self._flat_rows()
        self._selection_guard.clear()
        reuse: dict[str, Option] = {}
        if reuse_options:
            reuse = {
                str(opt.id): opt for opt in option_list.options if opt.id is not None
            }
        options = self._create_options(reuse)
        option_list.set_options(options)
        self._rebuild_row_identity_maps(options, rows)
        selected_key: str | None = None
        if rows:
            if preferred is None and self._session_state.rows.row is None:
                row_index = next(
                    (i for i, row in enumerate(rows) if row.update_available), 0
                )
            else:
                row_index = restore_selection_by_identity(
                    rows,
                    prior_identity=preferred,
                    prior_visual_row=self._session_state.rows.row,
                    identity_fn=lambda row: row.key,
                )
            selected_key = rows[row_index].key
            option_index = self._row_option_index.get(selected_key)
            if option_index is not None:
                self._selection_guard.prepare(selected_key, row_index)
                option_list.highlighted = option_index
        else:
            option_list.highlighted = None
        self._record_bookmark(selected_key)
        self._update_static("#updates-hints", self._hints())

    def _flat_rows(self) -> list[UpdateRow]:
        return [row for _, _, rows in self._grouped for row in rows]

    def _rebuild_row_identity_maps(
        self, options: list[Option], rows: list[UpdateRow]
    ) -> None:
        """(Re)build the key-keyed lookup maps for the just-rebuilt rows."""
        self._row_option_index = {
            str(opt.id).removeprefix(_ROW_PREFIX): index
            for index, opt in enumerate(options)
            if opt.id and not str(opt.id).startswith(_HEADER_PREFIX)
        }
        self._row_logical_row = {row.key: index for index, row in enumerate(rows)}

    def _record_bookmark(self, key: str | None) -> None:
        if key is None:
            if self._rows and not self._filter_text.strip():
                self._session_state.rows.record(None, None)
            return
        self._session_state.rows.record(key, self._row_logical_row.get(key))

    def _create_options(self, reuse: dict[str, Option] | None = None) -> list[Option]:
        """Build disabled group chrome and inventory rows for the OptionList.

        *reuse* maps option ids from the live list. Filter changes keep
        those Option objects (and their cached visuals) so typing does not
        re-visualize every surviving row.
        """
        by_id = reuse or {}
        options: list[Option] = []
        row_index = 0
        groups = group_rows(self._grouped)
        failed_sources = {source for source, _message in self._failed_source_lines()}

        def append_chrome(option_id: str, prompt: str | Text) -> None:
            existing = by_id.get(option_id)
            if existing is None or _prompt_signature(
                existing.prompt
            ) != _prompt_signature(prompt):
                existing = Option(prompt, id=option_id, disabled=True)
            options.append(existing)

        def append_rows(rows: list[UpdateRow]) -> None:
            nonlocal row_index
            for row in rows:
                option_id = f"{_ROW_PREFIX}{row.key}"
                existing = by_id.get(option_id)
                prompt = self._row_label(row_index, row)
                if (
                    existing is None
                    or getattr(existing.prompt, "signature", None) != prompt.signature
                ):
                    existing = Option(prompt, id=option_id)
                options.append(existing)
                row_index += 1

        for group_index, (group, sections) in enumerate(groups):
            group_rows_visible = [
                row for _header, _style, rows in sections for row in rows
            ]
            update_count = sum(row.update_available for row in group_rows_visible)
            banner = self._group_banner(
                group,
                row_count=len(group_rows_visible),
                update_count=update_count,
                source_failed=_GROUP_FAILURE_SOURCES[group] in failed_sources,
            )
            append_chrome(_GROUP_HEADER_IDS[group], banner)

            if group == "plugins":
                visible_sections = {
                    rows[0].section for _header, _style, rows in sections
                }
                show_builtin_label = (
                    "plugins-builtin" in visible_sections
                    and "plugins-community" in visible_sections
                )
                for _header, _style, rows in sections:
                    section = rows[0].section
                    if section == "plugins-builtin" and show_builtin_label:
                        append_chrome(
                            "__header__plugins-builtin", Text("Built-in", style="dim")
                        )
                    elif section == "plugins-community":
                        append_chrome(
                            "__header__plugins-community",
                            Text("Community", style=f"bold {_COMMUNITY_STYLE}"),
                        )
                    append_rows(rows)
            else:
                for _header, _style, rows in sections:
                    append_rows(rows)

            if group_index < len(groups) - 1:
                append_chrome(f"__header__gap-{group}", " ")
        return options

    @staticmethod
    def _group_banner(
        group: str,
        *,
        row_count: int,
        update_count: int,
        source_failed: bool,
    ) -> Text:
        """Render the one-line identity and state for an Updates group."""
        accent = _GROUP_ACCENTS[group]
        text = Text()
        text.append("▍", style=f"bold {accent}")
        text.append(" ")
        text.append(_GROUP_LABELS[group], style=f"bold {accent}")
        text.append(" · ", style="dim")
        text.append(str(row_count), style="dim")
        if update_count:
            text.append(" · ", style="dim")
            text.append(f"↑ {update_count}", style="bold cyan")
        elif source_failed:
            text.append(" · ", style="dim")
            text.append("check failed", style=UPDATE_CAUTION_ACCENT)
        return text

    def _row_layout(
        self, row_index: int, row: UpdateRow, *, include_hint: bool = True
    ) -> PluginsBrowserRowLayout:
        """Capture all row presentation inputs, including its live jump hint.

        *row_index* is the entry's position in the flat item list, which is
        the logical index space the shared jump mixin allocates hints over.
        """
        entry = row.payload
        preview_lookup = getattr(self, "_declared_preview_for_entry", None)
        preview = (
            preview_lookup(entry)
            if isinstance(entry, PluginCatalogEntry) and callable(preview_lookup)
            else None
        )
        return build_row_layout(
            row,
            marked=row.key in getattr(self, "_marked", set()),
            verbose=getattr(self, "_verbose", False),
            cli_not_on_path=(
                self._cli_install_not_on_path(row.key)
                if row.kind == "agent-cli"
                else False
            ),
            declared_preview=preview,
            jump_hint=(
                self.jump_hint_for(row_index)
                if include_hint and callable(getattr(self, "jump_hint_for", None))
                else None
            ),
        )

    def _row_label(self, row_index: int, row: UpdateRow) -> PluginsBrowserRowVisual:
        """The width-aware OptionList visual for a row and its current hint."""
        return PluginsBrowserRowVisual(self._row_layout(row_index, row))

    def _cli_install_not_on_path(self, key: str) -> bool:
        """Whether *key*'s last session install succeeded off ``PATH``.

        Pure in-memory lookup over the session's install results: true only
        when the last result for the CLI is a successful install whose
        install directory is known not to be on ``PATH``.
        """
        from sase.agent_clis.models import AgentCliOperation, UpdateResultStatus

        results = getattr(self, "_agent_cli_results", None) or {}
        result = results.get(key.removeprefix("cli:"))
        return (
            result is not None
            and result.operation is AgentCliOperation.INSTALL
            and result.status is UpdateResultStatus.UPDATED
            and result.install_dir_on_path is False
        )

    def _row_text(self, row: UpdateRow) -> Text:
        """The unabridged styled row, retained for existing callers."""
        return self._row_layout(0, row, include_hint=False).full_text

    def _refresh_row(self, key: str) -> bool:
        """Patch one visible inventory row in place after its mark bit changes."""
        option_list = self._option_list()
        row = self._rows_by_key.get(key)
        option_index = self._row_option_index.get(key)
        logical_index = self._row_logical_row.get(key)
        if (
            option_list is None
            or row is None
            or option_index is None
            or logical_index is None
        ):
            return False
        option_list.replace_option_prompt_at_index(
            option_index, self._row_label(logical_index, row)
        )
        return True


__all__ = ["PluginsBrowserRenderingOptionsMixin"]
