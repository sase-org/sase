"""Styled, single-line layout for Config Center Updates inventory rows."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING

from rich.text import Text
from textual.content import Content
from textual.style import Style as TextualStyle
from textual.visual import RenderOptions, Visual

from sase.plugin_commands.chip import format_command_chip
from sase.plugins.catalog import PluginCatalogEntry
from sase.plugins.render_common import (
    _AVAILABLE_GLYPH,
    _INSTALLED_GLYPH,
    _UPDATE_GLYPH,
)

from .pane_entry_jump import apply_jump_hint_prefix
from .plugins_browser_rows import UpdateRow

if TYPE_CHECKING:
    from sase.plugins.declared_commands import DeclaredCommands
    from textual.css.styles import RulesMap
    from textual.strip import Strip


@dataclass(frozen=True, slots=True)
class RowField:
    text: str
    style: str = ""
    essential: bool = False

    def rich_text(self) -> Text:
        return Text(self.text, style=self.style)


@dataclass(frozen=True, slots=True)
class PluginsBrowserRowLayout:
    """All display parts for one row, before the available width is known."""

    hint: Text
    mark: RowField
    status: RowField
    name: RowField
    versions: tuple[RowField, ...]
    update: RowField | None
    source: RowField | None
    warning: RowField | None
    commands: tuple[RowField, ...]
    stars: RowField | None
    timestamp: RowField | None
    plugin_row: bool
    cli_row: bool
    missing_cli: bool

    @property
    def full_text(self) -> Text:
        """The unabridged form, retained for details and compatibility."""
        from .plugins_browser_row_fitting import compose_row_text

        return compose_row_text(
            self,
            version=self.versions[0] if self.versions else None,
            command_count=len(self.commands),
            include_source=self.source is not None,
            warning=self.warning,
            update_after_optional=True,
            stars=self.stars,
            timestamp=self.timestamp,
            gaps=None,
            name=self.name,
        )

    @property
    def signature(self) -> tuple[object, ...]:
        """Presentation identity used to safely reuse Option objects."""
        return (
            _text_signature(self.hint),
            self.mark,
            self.status,
            self.name,
            self.versions,
            self.update,
            self.source,
            self.warning,
            self.commands,
            self.stars,
            self.timestamp,
        )


def normalize_display_text(value: str) -> str:
    """Keep external display values on one terminal line."""
    value = value.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    value = value.replace("\t", " ")
    cleaned = "".join(
        " " if unicodedata.category(char) == "Cc" else char for char in value
    )
    return cleaned


def build_row_layout(
    row: UpdateRow,
    *,
    marked: bool,
    verbose: bool,
    cli_not_on_path: bool,
    declared_preview: DeclaredCommands | None,
    jump_hint: str | None,
) -> PluginsBrowserRowLayout:
    """Capture row fields and styles without composing a finished string."""
    entry = row.payload
    plugin_row = isinstance(entry, PluginCatalogEntry)
    cli_row = row.kind == "agent-cli"
    mark = RowField("[✓] ", "bold #00D700") if marked else RowField("    ")
    status = RowField(
        _INSTALLED_GLYPH if row.installed else _AVAILABLE_GLYPH,
        "green" if row.installed else "dim",
    )
    name = RowField(normalize_display_text(row.label), f"bold {row.accent}")
    from .plugins_browser_row_fitting import version_fields

    versions = version_fields(row)

    source: RowField | None = None
    warning: RowField | None = None
    commands: tuple[RowField, ...] = ()
    if cli_row:
        source = RowField(
            f"[{normalize_display_text(row.source.replace('_', ' '))}]", "bold dim"
        )
        if cli_not_on_path:
            warning = RowField("⚠ not on PATH", "yellow")
    elif isinstance(entry, PluginCatalogEntry):
        raw_commands: tuple[str, ...] = ()
        style = f"bold {row.accent}"
        if entry.installed.installed:
            raw_commands = entry.installed.commands
        elif declared_preview is not None and (
            declared_preview.status == "declared" and declared_preview.names
        ):
            raw_commands = declared_preview.names
            style = "dim"
        commands = tuple(
            RowField(normalize_display_text(format_command_chip(name)), style)
            for name in raw_commands
        )

    update = RowField(_UPDATE_GLYPH, "bold cyan") if row.update_available else None
    stars: RowField | None = None
    timestamp: RowField | None = None
    if verbose and isinstance(entry, PluginCatalogEntry):
        stars = RowField(f"★{entry.stars}", "dim")
        if entry.updated_at:
            timestamp = RowField(normalize_display_text(entry.updated_at), "dim")

    hint = (
        apply_jump_hint_prefix(Text(), jump_hint) if jump_hint is not None else Text()
    )
    return PluginsBrowserRowLayout(
        hint=hint,
        mark=mark,
        status=status,
        name=name,
        versions=versions,
        update=update,
        source=source,
        warning=warning,
        commands=commands,
        stars=stars,
        timestamp=timestamp,
        plugin_row=plugin_row,
        cli_row=cli_row,
        missing_cli=cli_row and not row.installed,
    )


class PluginsBrowserRowVisual(Visual):
    """OptionList visual that chooses its row form at the actual paint width."""

    def __init__(self, layout: PluginsBrowserRowLayout) -> None:
        self.layout = layout

    @property
    def plain(self) -> str:
        return self.layout.full_text.plain

    @property
    def signature(self) -> tuple[object, ...]:
        return self.layout.signature

    def get_optimal_width(self, rules: RulesMap, container_width: int) -> int:
        return self.layout.full_text.cell_len

    def get_height(self, rules: RulesMap, width: int) -> int:
        return 1

    def render_strips(
        self,
        width: int,
        height: int | None,
        style: TextualStyle,
        options: RenderOptions,
    ) -> list[Strip]:
        if width <= 0:
            return []
        content = Content.from_rich_text(fit_row_layout(self.layout, width))
        return content.render_strips(
            width, 1 if height is None else height, style, options
        )


def _text_signature(text: Text) -> tuple[object, ...]:
    return (
        text.plain,
        str(text.style),
        tuple((span.start, span.end, str(span.style)) for span in text.spans),
    )


def fit_row_layout(layout: PluginsBrowserRowLayout, width: int) -> Text:
    """Fit a row to *width* cells while preserving whole styled fields."""
    from .plugins_browser_row_fitting import fit_row_layout as fit

    return fit(layout, width)
