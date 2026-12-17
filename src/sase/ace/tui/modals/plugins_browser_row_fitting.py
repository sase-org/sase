"""Pure cell-width fitting for Config Center Updates inventory rows."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from rich.cells import cell_len
from rich.text import Text

from sase.plugins.catalog import PluginCatalogEntry
from sase.ace.tui.modals.plugins_browser_rows import UpdateRow, dev_state_label

from .plugins_browser_row_layout import (
    PluginsBrowserRowLayout,
    RowField,
    normalize_display_text,
)

_GIT_BUILD = re.compile(
    r"^(?P<release>[^+]+)\+(?P<distance>untagged|[0-9]+)\.g"
    r"(?P<commit>[0-9a-fA-F]+)(?P<dirty>\.dirty)?$"
)


@dataclass(frozen=True, slots=True)
class _GitBuild:
    release: str
    commit: str
    dirty: bool


def fit_row_layout(layout: PluginsBrowserRowLayout, width: int) -> Text:
    """Fit a row to *width* cells while preserving whole styled fields."""
    if width <= 0:
        return Text()
    full = layout.full_text
    if full.cell_len <= width:
        return full

    versions = layout.versions or (RowField(""),)
    transition_versions = tuple(
        version for version in versions if not version.text.startswith("→ ")
    ) or (RowField(""),)
    if layout.missing_cli and transition_versions[-1].text:
        transition_versions = (*transition_versions, RowField(""))
    target_versions = tuple(
        version for version in versions if version.text.startswith("→ ")
    )
    command_counts = range(len(layout.commands), -1, -1)
    verbose_options = (
        (layout.stars, layout.timestamp),
        (layout.stars, None),
        (None, None),
    )

    for command_count in command_counts:
        for stars, timestamp in verbose_options:
            for include_source in _source_options(layout):
                for warning in _warning_options(layout):
                    for update_after_optional in (False, True):
                        for gaps in _gap_variants(layout, command_count):
                            candidate = compose_row_text(
                                layout,
                                version=versions[0] if versions else None,
                                command_count=command_count,
                                include_source=include_source,
                                warning=warning,
                                update_after_optional=update_after_optional,
                                stars=stars,
                                timestamp=timestamp,
                                gaps=gaps,
                                name=layout.name,
                            )
                            if candidate.cell_len <= width:
                                return candidate

        # Verbose fields have now been removed in timestamp-then-stars order.
        # Git metadata can compact before any command chip is sacrificed.
        for version in transition_versions[1:]:
            for include_source in _source_options(layout):
                for warning in _warning_options(layout):
                    for update_after_optional in (False, True):
                        for gaps in _gap_variants(layout, command_count):
                            candidate = compose_row_text(
                                layout,
                                version=version,
                                command_count=command_count,
                                include_source=include_source,
                                warning=warning,
                                update_after_optional=update_after_optional,
                                stars=None,
                                timestamp=None,
                                gaps=gaps,
                                name=layout.name,
                            )
                            if candidate.cell_len <= width:
                                return candidate

    # Keep a clearly marked target if even a compact transition cannot fit.
    for command_count in command_counts:
        for version in target_versions:
            for include_source in _source_options(layout):
                for warning in _warning_options(layout):
                    for include_update in (True, False):
                        for gaps in _gap_variants(layout, command_count):
                            candidate = compose_row_text(
                                layout,
                                version=version,
                                command_count=command_count,
                                include_source=include_source,
                                warning=warning,
                                update_after_optional=False,
                                stars=None,
                                timestamp=None,
                                gaps=gaps,
                                name=layout.name,
                                include_update=include_update,
                            )
                            if candidate.cell_len <= width:
                                return candidate

    # Optional metadata is gone. Keep the hint, mark slot, status, a recognizable
    # name, the editable/update state, and the update marker as width allows.
    for version in versions:
        for include_update in (True, False):
            minimum = compose_row_text(
                layout,
                version=version if version.essential else None,
                command_count=0,
                include_source=False,
                warning=None,
                update_after_optional=False,
                stars=None,
                timestamp=None,
                gaps=(),
                name=layout.name,
                include_update=include_update,
            )
            if minimum.cell_len <= width:
                return minimum
            # Keep the fixed identity prefix and let the name use remaining cells.
            prefix = Text()
            prefix.append_text(layout.hint)
            prefix.append_text(layout.mark.rich_text())
            prefix.append_text(layout.status.rich_text())
            prefix.append(" ")
            suffix = Text()
            if version.text and version.essential:
                suffix.append(" ")
                suffix.append_text(version.rich_text())
            if include_update and layout.update is not None:
                suffix.append(" ")
                suffix.append_text(layout.update.rich_text())
            available = width - prefix.cell_len - suffix.cell_len
            if available <= 0:
                continue
            name_text = _middle_ellipsis(layout.name.text, available)
            fitted = Text()
            fitted.append_text(prefix)
            fitted.append(name_text, style=layout.name.style)
            fitted.append_text(suffix)
            if fitted.cell_len <= width:
                return fitted

    return _emergency_fit(layout, width)


def _source_options(layout: PluginsBrowserRowLayout) -> tuple[bool, ...]:
    if layout.source is None:
        return (False,)
    # A missing CLI needs the route to remain actionable; installed source badges
    # are useful but can be dropped after the update transition.
    return (True,) if layout.missing_cli else (True, False)


def _warning_options(layout: PluginsBrowserRowLayout) -> tuple[RowField | None, ...]:
    if layout.warning is None:
        return (None,)
    if layout.warning.text == "⚠ not on PATH":
        return (layout.warning, RowField("⚠", layout.warning.style), None)
    return (layout.warning, None)


def _gap_variants(
    layout: PluginsBrowserRowLayout, command_count: int
) -> tuple[tuple[int, ...], ...]:
    # Gaps are ordered after the name, from left to right. Narrow them from the
    # right so the name's starting column never moves.
    count = int(bool(layout.versions)) + int(layout.update is not None)
    count += int(layout.source is not None) + int(layout.warning is not None)
    count += (
        command_count
        + int(layout.stars is not None)
        + int(layout.timestamp is not None)
    )
    result = [tuple(2 for _ in range(count))]
    current = [2] * count
    for index in range(count - 1, -1, -1):
        current[index] = 1
        result.append(tuple(current))
    return tuple(result)


def compose_row_text(
    layout: PluginsBrowserRowLayout,
    *,
    version: RowField | None,
    command_count: int,
    include_source: bool,
    warning: RowField | None,
    update_after_optional: bool,
    stars: RowField | None,
    timestamp: RowField | None,
    gaps: tuple[int, ...] | None,
    name: RowField,
    include_update: bool = True,
) -> Text:
    text = Text()
    text.append_text(layout.hint)
    text.append_text(layout.mark.rich_text())
    text.append_text(layout.status.rich_text())
    text.append(" ")
    text.append_text(name.rich_text())
    gap_index = 0

    def gap() -> None:
        nonlocal gap_index
        width = gaps[gap_index] if gaps is not None and gap_index < len(gaps) else 2
        text.append(" " * width)
        gap_index += 1

    if version is not None and version.text:
        gap()
        text.append_text(version.rich_text())
    if layout.update is not None and include_update and not update_after_optional:
        gap()
        text.append_text(layout.update.rich_text())
    if include_source and layout.source is not None:
        gap()
        text.append_text(layout.source.rich_text())
    if warning is not None:
        gap()
        text.append_text(warning.rich_text())
    for command in layout.commands[:command_count]:
        gap()
        text.append_text(command.rich_text())
    if layout.update is not None and include_update and update_after_optional:
        gap()
        text.append_text(layout.update.rich_text())
    if stars is not None:
        gap()
        text.append_text(stars.rich_text())
    if timestamp is not None:
        gap()
        text.append_text(timestamp.rich_text())
    return text


def version_fields(row: UpdateRow) -> tuple[RowField, ...]:
    full_label = normalize_display_text(row.version_label)
    if not full_label:
        return ()
    candidates = [RowField(full_label, "dim")]
    installed: str | None = row.installed_version
    latest: str | None = row.latest_version
    editable = row.source == "editable"
    state = ""
    if (
        isinstance(row.payload, PluginCatalogEntry)
        and row.payload.latest.source == "editable"
    ):
        latest_info = row.payload.latest
        installed = latest_info.current_version or row.payload.installed.version
        latest = latest_info.version
        state = dev_state_label(latest_info.state)
        if state == "update available":
            state = ""
        editable = True

    old_build = _parse_build(installed)
    new_build = _parse_build(latest) if row.update_available else None
    suffix = "  dev" if editable else ""
    if state:
        suffix += f" · {normalize_display_text(state)}"
    if old_build is not None and new_build is not None:
        old_version, new_version = _compact_transition(old_build, new_build)
        if (
            old_build.release == new_build.release
            and old_build.commit != new_build.commit
        ):
            old_commit, new_commit = _shared_commit_prefix(
                old_build.commit, new_build.commit
            )
            old_dirty = ".dirty" if old_build.dirty else ""
            new_dirty = ".dirty" if new_build.dirty else ""
            transition = f"g{old_commit}{old_dirty} → g{new_commit}{new_dirty}"
            candidates.append(RowField(transition + suffix, "dim"))
        elif (
            old_build.release == new_build.release
            and old_build.commit == new_build.commit
            and old_build.dirty == new_build.dirty
        ):
            candidates.append(RowField(f"→ {new_version}{suffix}", "dim"))
        else:
            candidates.append(RowField(f"{old_version} → {new_version}{suffix}", "dim"))
        if not candidates[-1].text.startswith("→ "):
            candidates.append(RowField(f"→ {new_version}{suffix}", "dim"))
    elif old_build is not None and not row.update_available:
        compact = _compact_single(old_build, 7)
        candidates.append(RowField(compact + suffix, "dim"))
    elif row.update_available and latest:
        # Opaque versions remain opaque. Showing an arrow plus the complete target
        # clearly identifies what will be installed without inventing a release.
        candidates.append(
            RowField(f"→ {normalize_display_text(latest)}{suffix}", "dim")
        )
    if editable and state:
        candidates.append(
            RowField(f"dev · {normalize_display_text(state)}", "dim", essential=True)
        )
    return tuple(dict.fromkeys(candidates))


def _parse_build(version: str | None) -> _GitBuild | None:
    if not version:
        return None
    match = _GIT_BUILD.fullmatch(version.removeprefix("v"))
    if match is None:
        return None
    return _GitBuild(
        release=match.group("release"),
        commit=match.group("commit").lower(),
        dirty=bool(match.group("dirty")),
    )


def _shared_commit_prefix(left: str, right: str) -> tuple[str, str]:
    length = min(7, len(left), len(right))
    while length < min(len(left), len(right)) and left[:length] == right[:length]:
        length += 1
    return left[:length], right[:length]


def _compact_single(build: _GitBuild, length: int) -> str:
    dirty = ".dirty" if build.dirty else ""
    return f"v{build.release}…g{build.commit[:length]}{dirty}"


def _compact_transition(left: _GitBuild, right: _GitBuild) -> tuple[str, str]:
    left_id, right_id = _shared_commit_prefix(left.commit, right.commit)
    if left.release == right.release:
        return f"g{left_id}", f"g{right_id}"
    left_text = _compact_single(left, len(left_id))
    right_text = _compact_single(right, len(right_id))
    return left_text, right_text


def _middle_ellipsis(value: str, width: int) -> str:
    if width <= 0:
        return ""
    if cell_len(value) <= width:
        return value
    if width == 1:
        return "…"
    clusters = _clusters(value)
    left_cells = max(0, (width - 1) * 2 // 5)
    right_cells = width - 1 - left_cells
    if "/" in value:
        # Repository suffixes are the most useful part of owner/repo labels.
        left_cells = max(1, (width - 1) // 3)
        right_cells = width - 1 - left_cells
    left = _take_cells(clusters, left_cells)
    right = _take_cells(list(reversed(clusters)), right_cells, reverse=True)
    if not left and not right:
        return "…"
    return left + "…" + right


def _emergency_fit(layout: PluginsBrowserRowLayout, width: int) -> Text:
    """Retain whole identity symbols as the terminal budget permits."""
    prefix = Text()
    remaining = width

    if layout.hint.cell_len and layout.hint.cell_len <= remaining:
        prefix.append_text(layout.hint)
        remaining -= layout.hint.cell_len

    mark = layout.mark.rich_text()
    if layout.mark.text != "    ":
        if mark.cell_len <= remaining:
            prefix.append_text(mark)
            remaining -= mark.cell_len
        elif remaining >= 3:
            prefix.append("[✓]", style=layout.mark.style)
            remaining -= 3
        elif remaining:
            prefix.append("✓", style=layout.mark.style)
            remaining -= 1
    elif remaining >= 4:
        prefix.append_text(mark)
        remaining -= mark.cell_len

    status = layout.status.rich_text()
    if status.cell_len <= remaining:
        prefix.append_text(status)
        remaining -= status.cell_len
    if remaining:
        prefix.append(" ")
        remaining -= 1

    if remaining <= 0:
        return prefix if prefix.plain.strip() else Text("…")

    include_update = (
        layout.update is not None
        and remaining >= layout.update.rich_text().cell_len + 1
    )
    name_width = remaining - (2 if include_update else 0)
    if name_width <= 0:
        name_width = remaining
        include_update = False
    fitted = Text()
    fitted.append_text(prefix)
    fitted.append(
        _middle_ellipsis(layout.name.text, name_width), style=layout.name.style
    )
    if include_update and layout.update is not None:
        fitted.append(" ")
        fitted.append_text(layout.update.rich_text())
    if fitted.cell_len <= width and fitted.plain.strip():
        return fitted
    return Text("…")


def _clusters(value: str) -> list[str]:
    result: list[str] = []
    join_next = False
    for char in value:
        category = unicodedata.category(char)
        if result and (
            unicodedata.combining(char)
            or category in {"Mc", "Me"}
            or char in ("\ufe0e", "\ufe0f", "\u200d")
            or join_next
        ):
            result[-1] += char
        else:
            result.append(char)
        join_next = char == "\u200d"
    return result


def _take_cells(clusters: list[str], width: int, *, reverse: bool = False) -> str:
    selected: list[str] = []
    used = 0
    for cluster in clusters:
        size = cell_len(cluster)
        if used + size > width:
            break
        selected.append(cluster)
        used += size
    if reverse:
        selected.reverse()
    return "".join(selected)
