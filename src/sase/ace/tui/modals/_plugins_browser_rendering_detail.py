"""Detail panel, highlight, and mark helpers for the Updates tab.

Split of :mod:`sase.ace.tui.modals.plugins_browser_rendering`. This module
is private; :class:`PluginsBrowserRenderingDetailMixin` is public so the
facade can compose it without importing ``_``-prefixed names.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from textual.widgets import OptionList, Static

from sase.ace.tui.util.debounce import DetailPanelDebouncer
from sase.ace.tui.util.selection import ProgrammaticSelectionGuard
from sase.agent_clis.models import AgentCliStatus
from sase.plugins.catalog import PluginCatalogEntry
from sase.plugins.render import build_community_warning_panel, build_detail_panel
from sase.plugins.render_common import (
    _UPDATE_GLYPH,
    build_incoming_commits_renderable,
)
from sase.updates.incoming_commits import IncomingCommits
from sase.uv_tool.detect import NotUvToolInstall
from sase.uv_tool.versions import CorePackageVersion

from .plugins_browser_constants import (
    _DETAIL_PLACEHOLDER,
    _HEADER_PREFIX,
    _ROW_PREFIX,
)
from .plugins_browser_rows import (
    UpdateRow,
    dev_state_label,
)

#: Mark-advance groups: the two plugin sections share one cursor group so
#: plugin marking behaves as it always has; every other section is its own
#: group, keeping CLI install marking inside the Agent CLIs section.
_MARK_SECTION_GROUPS: dict[str, str] = {
    "sase": "sase",
    "plugins-builtin": "plugins",
    "plugins-community": "plugins",
    "agent-clis": "agent-clis",
}


class PluginsBrowserRenderingDetailMixin:
    """Paint the Updates detail panel and manage highlight and marks."""

    if TYPE_CHECKING:
        _core_incoming_commits: dict[str, IncomingCommits]
        _detail_debouncer: DetailPanelDebouncer | None
        _detail_key: str | None
        _dev_root: str | None
        _incoming_commits_enabled: bool
        _install_mode: str | None
        _loading: bool
        _marked: set[str]
        _row_logical_row: dict[str, int]
        _rows: tuple[UpdateRow, ...]
        _rows_by_key: dict[str, UpdateRow]
        _selection_guard: ProgrammaticSelectionGuard
        _uv_tool: object | None

        def _agent_cli_detail_panel(self, status: AgentCliStatus) -> Panel: ...

        def _declared_preview_for_entry(self, entry: PluginCatalogEntry) -> Any: ...

        def _detail_widget(self) -> Static | None: ...

        def _ensure_plugin_declared_preview(
            self, entry: PluginCatalogEntry
        ) -> None: ...

        def _ensure_plugin_incoming_commits(
            self, entry: PluginCatalogEntry
        ) -> None: ...

        def _ensure_plugin_latest(self, entry: PluginCatalogEntry) -> None: ...

        def _hints(self) -> str: ...

        def _is_item(self, option_list: OptionList, index: int) -> bool: ...

        def _option_list(self) -> OptionList | None: ...

        def _plugin_incoming_commits_state(
            self, entry: PluginCatalogEntry
        ) -> tuple[IncomingCommits | None, bool]: ...

        def _record_bookmark(self, key: str | None) -> None: ...

        def _refresh_row(self, key: str) -> bool: ...

        def _render_agent_cli_history(self, *, force: bool = False) -> None: ...

        def _update_static(self, selector: str, content: RenderableType) -> None: ...

    def on_option_list_option_highlighted(
        self, event: OptionList.OptionHighlighted
    ) -> None:
        """Repaint the detail panel for the newly highlighted row (debounced).

        The cursor highlight is already instant (the ``OptionList`` paints it
        itself); only the comparatively expensive detail rebuild is funneled
        through the debouncer so a held j/k collapses to one final paint. The
        hints line (which gates row actions on the highlighted row) is cheap,
        so it refreshes immediately.
        """
        if event.option_list.id != "updates-list":
            return
        if event.option is None or event.option.id is None:
            return
        option_id = str(event.option.id)
        if option_id.startswith(_HEADER_PREFIX):
            return
        key = option_id.removeprefix(_ROW_PREFIX)
        current = self._highlighted_row()
        current_key = current.key if current is not None else None
        current_row = (
            self._row_logical_row.get(current_key) if current_key is not None else None
        )
        if (
            current_key is None
            or current_row is None
            or key != current_key
            or self._selection_guard.should_ignore(
                key,
                current_row,
                current_identity=current_key,
                current_row=current_row,
            )
        ):
            return
        self._record_bookmark(current_key)
        self._update_static("#updates-hints", self._hints())
        self._schedule_detail()

    def _schedule_detail(self) -> None:
        debouncer = self._detail_debouncer
        if debouncer is None:
            self._render_detail_now()
            return
        debouncer.schedule(self._render_detail_now)

    def _render_detail_now(self, *, force: bool = False) -> None:
        """Paint the detail panel for the currently highlighted row.

        Re-reads the live highlight (so the latest selection wins after a
        debounced burst) and skips redundant work when the same row is
        already shown, unless *force* is set (used after a reload whose data
        may have changed under an unchanged selection).
        """
        row = self._highlighted_row()
        key = row.key if row is not None else None
        if not force and key == self._detail_key:
            return
        self._detail_key = key
        detail = self._detail_widget()
        if detail is None:
            return
        try:
            history = self.query_one("#updates-history", Static)  # type: ignore[attr-defined]
        except Exception:
            history = None
        if row is None:
            detail.update(_DETAIL_PLACEHOLDER)
            if history is not None:
                history.display = False
            return
        if row.kind == "core" and isinstance(row.payload, CorePackageVersion):
            detail.update(self._core_detail_panel(row.payload))
            if history is not None:
                history.display = False
            return
        if row.kind == "plugin" and isinstance(row.payload, PluginCatalogEntry):
            entry = row.payload
            self._ensure_plugin_incoming_commits(entry)
            self._ensure_plugin_latest(entry)
            self._ensure_plugin_declared_preview(entry)
            detail.update(self._detail_renderable(entry))
            if history is not None:
                history.display = False
            return
        if row.kind == "agent-cli":
            if isinstance(row.payload, AgentCliStatus):
                detail.update(self._agent_cli_detail_panel(row.payload))
            if history is not None:
                history.display = True
                self._render_agent_cli_history(force=force)

    def _detail_renderable(self, entry: PluginCatalogEntry) -> RenderableType:
        """The ``show``-equivalent detail: community warning (if any) + panel."""
        parts: list[RenderableType] = []
        if entry.is_community:
            parts.append(build_community_warning_panel(entry))
        incoming, loading = self._plugin_incoming_commits_state(entry)
        parts.append(
            build_detail_panel(
                entry,
                incoming_commits=incoming,
                incoming_commits_loading=loading,
                declared_commands=self._declared_preview_for_entry(entry),
            )
        )
        return Group(*parts)

    def _core_detail_panel(self, package: CorePackageVersion) -> Panel:
        """Per-package installed/latest display for one SASE core package."""
        table = Table.grid(padding=(0, 2))
        table.add_column(no_wrap=True)
        table.add_column(style="bold", no_wrap=True)
        table.add_column(no_wrap=True)
        table.add_column()
        table.add_row(
            self._core_glyph(package),
            Text(package.name),
            self._core_version_cell(package),
            self._core_note_cell(package),
        )
        body: list[RenderableType] = [table]
        mode_line = self._mode_line()
        if mode_line is not None:
            body.append(Text(""))
            body.append(mode_line)
        incoming = self._core_incoming_section(package)
        if incoming is not None:
            body.append(Text(""))
            body.append(incoming)
        if isinstance(self._uv_tool, NotUvToolInstall):
            warning = Text()
            warning.append("! ", style="yellow")
            warning.append(
                "`sase update` unavailable — sase is not a `uv tool` install.",
                style="yellow",
            )
            body.append(warning)
        return Panel(Group(*body), title=package.name, border_style="#AF87FF")

    def _mode_line(self) -> Text | None:
        if isinstance(self._uv_tool, NotUvToolInstall):
            return None
        mode = self._install_mode
        if mode is None:
            return None
        labels = {
            "managed": "PyPI (managed)",
            "dev": "Dev (editable)",
            "mixed": "Mixed",
        }
        line = Text()
        line.append("Mode  ", style="dim")
        line.append(labels.get(mode, mode), style="bold #AF87FF")
        if mode == "dev" and self._dev_root:
            line.append(f" · {self._dev_root}", style="dim")
        return line

    def _core_incoming_section(
        self, package: CorePackageVersion
    ) -> RenderableType | None:
        if not self._incoming_commits_enabled:
            return None
        if not package.update_available:
            return None
        incoming = self._core_incoming_commits.get(package.name)
        loading = self._loading and incoming is None
        if incoming is None and not loading:
            return None
        return build_incoming_commits_renderable(incoming, loading=loading)

    @staticmethod
    def _core_glyph(package: CorePackageVersion) -> Text:
        if package.update_available:
            return Text(_UPDATE_GLYPH, style="bold cyan")
        return Text("·", style="dim")

    @staticmethod
    def _core_version_cell(package: CorePackageVersion) -> Text:
        installed = package.installed_version
        latest = package.latest_version
        if installed is None:
            return Text("not installed", style="dim")
        if package.update_available and latest:
            cell = Text()
            cell.append(f"v{installed}", style="dim")
            cell.append(" → ", style="dim")
            cell.append(f"v{latest}", style="cyan")
            if package.install_type == "editable":
                cell.append("   dev", style="dim")
            return cell
        cell = Text(f"v{installed}", style="dim")
        if package.install_type == "editable":
            cell.append("   dev", style="dim")
        return cell

    @staticmethod
    def _core_note_cell(package: CorePackageVersion) -> Text:
        if package.installed_version is None:
            return Text("not installed", style="dim")
        if not package.latest_checked:
            return Text("checking latest…", style="dim")
        if package.update_available:
            return Text("update available", style="cyan")
        if package.install_type == "editable":
            label = dev_state_label(package.latest_state)
            if label:
                return Text(label, style="dim")
            return Text("up to date", style="dim")
        if package.latest_version:
            return Text("up to date", style="dim")
        return Text("latest unknown", style="dim")

    def _current_entry(self) -> PluginCatalogEntry | None:
        row = self._highlighted_row()
        if row is None or row.kind != "plugin":
            return None
        payload = row.payload
        return payload if isinstance(payload, PluginCatalogEntry) else None

    def _highlighted_name(self) -> str | None:
        entry = self._current_entry()
        return entry.name if entry is not None else None

    def _highlighted_row(self) -> UpdateRow | None:
        option_list = self._option_list()
        if option_list is None or option_list.highlighted is None:
            return None
        try:
            opt = option_list.get_option_at_index(option_list.highlighted)
        except Exception:
            return None
        option_id = opt.id
        if not option_id or str(option_id).startswith(_HEADER_PREFIX):
            return None
        return self._rows_by_key.get(str(option_id).removeprefix(_ROW_PREFIX))

    def _marked_keys_with(self, capability: str) -> tuple[str, ...]:
        """Marked row keys whose live row still carries *capability*."""
        return tuple(
            key
            for key in sorted(self._marked)
            if (row := self._rows_by_key.get(key)) is not None
            and capability in row.capabilities
        )

    def _marked_plugin_names(self) -> tuple[str, ...]:
        """Plugin names currently marked for install."""
        return tuple(
            key.removeprefix("plugin:")
            for key in self._marked_keys_with("install")
            if key.startswith("plugin:")
        )

    def _marked_cli_install_names(self) -> tuple[str, ...]:
        """Agent-CLI provider names currently marked for install."""
        return tuple(
            key.removeprefix("cli:")
            for key in self._marked_keys_with("install")
            if key.startswith("cli:")
        )

    def _marked_cli_names(self) -> tuple[str, ...]:
        """Agent-CLI provider names currently marked for update."""
        return tuple(
            key.removeprefix("cli:") for key in self._marked_keys_with("mark_update")
        )

    def _advance_mark_selection(self, capability: str, *, section: str) -> None:
        """Move to the next row with *capability* in *section* after a toggle.

        Built-in and Community plugin rows share one mark group, so existing
        plugin marking behaves exactly as before; agent-CLI marking wraps
        within the Agent CLIs section and never jumps into the plugins.
        """
        option_list = self._option_list()
        if option_list is None or option_list.highlighted is None:
            return
        group = _MARK_SECTION_GROUPS.get(section, section)
        start = option_list.highlighted
        for offset in range(1, option_list.option_count + 1):
            index = (start + offset) % option_list.option_count
            if not self._is_item(option_list, index):
                continue
            option = option_list.get_option_at_index(index)
            key = str(option.id).removeprefix(_ROW_PREFIX)
            row = self._rows_by_key.get(key)
            if (
                row is not None
                and _MARK_SECTION_GROUPS.get(row.section, row.section) == group
                and capability in row.capabilities
            ):
                option_list.highlighted = index
                return

    def _clear_marks(self, keys: Iterable[str] | None = None) -> None:
        """Clear *keys* (or every mark) and patch still-visible rows in place."""
        to_clear = set(self._marked if keys is None else keys) & self._marked
        if not to_clear:
            return
        self._marked -= to_clear
        for key in to_clear:
            self._refresh_row(key)
        self._update_static("#updates-hints", self._hints())

    def _prune_marks(self) -> None:
        """Drop marks whose row is gone or no longer carries a markable capability."""
        if not self._marked:
            return
        live = {
            row.key
            for row in self._rows
            if "install" in row.capabilities or "mark_update" in row.capabilities
        }
        self._marked &= live


__all__ = ["PluginsBrowserRenderingDetailMixin"]
