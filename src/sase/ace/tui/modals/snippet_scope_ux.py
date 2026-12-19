"""Pure Scope labels, smart defaults, badges, and YAML preview helpers."""

from __future__ import annotations

import difflib
from pathlib import Path
import re
from typing import Literal

from sase.core.snippet_catalog_facade import render_snipstop_entry_yaml
from sase.snippet.scope import infer_default_snippet_scope, snippet_capability_badge

SnippetScope = Literal["global", "sase"]

SCOPE_GLOBAL: SnippetScope = "global"
SCOPE_SASE: SnippetScope = "sase"
SCOPE_GLOBAL_LABEL = "Global · shared with Capture"
SCOPE_SASE_LABEL = "SASE only"

_TABSTOP_FIELD_RE = re.compile(r"\$\{(\d+)(?::[^}]*)?\}|\$(\d+)")
_CAPTURE_BADGE_PREFIX = "Capture ✓"

_BADGE_STYLES = {
    "Macro · read only": "bold #af87ff",
    "SASE only": "bold #87D7FF",
    "Global · Capture skips multiple lines": "bold #ffaf00",
}


def scope_label(scope: str) -> str:
    """Return the focusable-toggle label for *scope*."""
    return SCOPE_SASE_LABEL if scope == SCOPE_SASE else SCOPE_GLOBAL_LABEL


def other_scope(scope: str) -> SnippetScope:
    """Return the opposite writable Scope."""
    return SCOPE_GLOBAL if scope == SCOPE_SASE else SCOPE_SASE


def coerce_snippet_scope(scope: str | None) -> SnippetScope:
    """Return a writable Scope, defaulting unknown values to global."""
    return SCOPE_SASE if scope == SCOPE_SASE else SCOPE_GLOBAL


def infer_scope_unless_overridden(
    template: str,
    *,
    overridden: bool,
    current: str = SCOPE_GLOBAL,
    composed: str | None = None,
) -> SnippetScope:
    """Return the live Scope, preserving an explicit user override."""
    if overridden:
        return coerce_snippet_scope(current)
    return infer_default_snippet_scope(template, composed)


def _preview_capture_field_count(template: str) -> int:
    """Count unique non-zero tabstops for a live Capture badge preview."""
    indices: set[int] = set()
    for match in _TABSTOP_FIELD_RE.finditer(template):
        raw = match.group(1) or match.group(2)
        if raw and raw != "0":
            indices.add(int(raw))
    return len(indices)


def preview_capability_badge(
    template: str,
    scope: str,
    *,
    is_macro_derived: bool = False,
) -> str:
    """Return the live plain-word capability badge for a draft template."""
    if is_macro_derived:
        return snippet_capability_badge(is_macro_derived=True)
    if scope != SCOPE_GLOBAL:
        return snippet_capability_badge(scope=scope, capture_eligible=False)
    if "\n" in template:
        return snippet_capability_badge(
            scope=SCOPE_GLOBAL,
            capture_eligible=False,
            capture_omission_reason="multiline",
        )
    count = _preview_capture_field_count(template)
    return snippet_capability_badge(
        scope=SCOPE_GLOBAL,
        capture_eligible=True,
        capture_field_count=count,
    )


def capability_badge_style(badge: str) -> str:
    """Return the Rich style used to color a capability badge."""
    if badge.startswith(_CAPTURE_BADGE_PREFIX):
        return "bold #87ff87"
    return _BADGE_STYLES.get(badge, "bold")


def snipstop_preview_yaml(trigger: str, body: str, scope: str = SCOPE_GLOBAL) -> str:
    """Render one Snipstop entry as a scoped YAML preview."""
    indent = 2 if scope != SCOPE_SASE else 4
    entry_lines = render_snipstop_entry_yaml(trigger, body, entry_indent=indent)
    if scope == SCOPE_SASE:
        lines = ["scopes:", "  sase:", *entry_lines]
    else:
        lines = ["snippets:", *entry_lines]
    return "\n".join(lines) + "\n"


def unified_snippet_diff(
    *,
    trigger: str,
    draft_body: str,
    disk_body: str | None,
    scope: str,
    display_path: str,
) -> str:
    """Return a unified diff of disk YAML versus the user's draft YAML."""
    name = Path(display_path).name or "snippets.yml"
    draft_yaml = snipstop_preview_yaml(trigger, draft_body, scope)
    disk_yaml = (
        snipstop_preview_yaml(trigger, disk_body, scope)
        if disk_body is not None
        else ""
    )
    return "".join(
        difflib.unified_diff(
            disk_yaml.splitlines(keepends=True),
            draft_yaml.splitlines(keepends=True),
            fromfile=f"a/{name}",
            tofile=f"b/{name}",
        )
    )


def snippet_destination_preview(display_path: str, *, trigger: str, count: int) -> str:
    """Return the save-location picker preview for a Snipstop destination."""
    return f"→ {display_path} · ⇥ {trigger or '<trigger>'} · {count} snippets here"


__all__ = [
    "SCOPE_GLOBAL",
    "SCOPE_GLOBAL_LABEL",
    "SCOPE_SASE",
    "SCOPE_SASE_LABEL",
    "SnippetScope",
    "capability_badge_style",
    "coerce_snippet_scope",
    "infer_scope_unless_overridden",
    "other_scope",
    "preview_capability_badge",
    "scope_label",
    "snipstop_preview_yaml",
    "snippet_destination_preview",
    "unified_snippet_diff",
]
