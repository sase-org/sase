"""Shared Antigravity stream and trajectory input normalization."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from ._tool_call_agy_proto import payload_strings

_AGY_TOOL_DISPLAY_NAMES = {
    "run_command": "Bash",
    "view_file": "Read",
    "read_file": "Read",
    "write_file": "Write",
    "write_to_file": "Write",
    "edit_file": "Edit",
    "replace_file_content": "Edit",
    "multi_replace_file_content": "Edit",
    "grep": "Grep",
    "search": "Grep",
    "grep_search": "Grep",
    "list_dir": "Read",
}
# Public alias: the stream parser and the trajectory path share one normalizer.
AGY_TOOL_DISPLAY_NAMES = _AGY_TOOL_DISPLAY_NAMES

# Stream parameters arrive in PascalCase mixed with agy meta keys. These never
# describe tool input and must not leak into summarized rows.
_AGY_STREAM_META_KEYS = frozenset(
    {
        "toolAction",
        "toolSummary",
        "tool_action",
        "tool_summary",
    }
)
TOOL_NAME_KEYS = frozenset(
    {
        "function_name",
        "name",
        "tool",
        "tool_name",
    }
)


def _agy_display_tool_name(raw_tool_name: str) -> str:
    return _AGY_TOOL_DISPLAY_NAMES.get(raw_tool_name, raw_tool_name)


def agy_display_tool_name(raw_tool_name: str) -> str:
    """Return the display name for a raw agy tool name (public)."""
    return _agy_display_tool_name(raw_tool_name)


def normalize_agy_tool_input(
    mapping: Mapping[str, Any],
    raw_tool_name: str | None = None,
    *,
    payload: bytes | None = None,
) -> Mapping[str, Any]:
    """Normalize one stream/trajectory tool-input mapping to canonical keys.

    Public so the SQLite trajectory path and the stream-json path share one
    normalizer. PascalCase stream spellings (``CommandLine``, ``AbsolutePath``,
    ``TargetFile``) collapse to the canonical lowercase keys, and agy meta
    keys (``toolAction``, ``toolSummary``) are dropped.
    """
    normalized = {
        key: value
        for key, value in dict(mapping).items()
        if key not in _AGY_STREAM_META_KEYS
    }
    alias_first(
        normalized,
        "command",
        ("command", "CommandLine", "commandLine", "cmd", "shell_command"),
    )
    alias_first(
        normalized,
        "file_path",
        (
            "file_path",
            "AbsolutePath",
            "absolutePath",
            "absolute_path",
            "TargetFile",
            "targetFile",
            "target_file",
            "filePath",
            "filepath",
            "FilePath",
            "Path",
            "path",
            "file",
        ),
    )
    alias_first(
        normalized, "content", ("content", "Content", "contents", "text", "Text")
    )
    alias_first(
        normalized, "old_string", ("old_string", "OldString", "old", "oldContent")
    )
    alias_first(
        normalized,
        "new_string",
        ("new_string", "NewString", "new", "newContent", "replacement"),
    )
    alias_first(
        normalized,
        "pattern",
        ("pattern", "Pattern", "query", "Query", "search_term", "SearchTerm"),
    )
    alias_first(
        normalized,
        "path",
        ("path", "Path", "directory", "Directory", "root_dir", "RootDir"),
    )

    if isinstance(normalized.get("command"), list):
        normalized["command"] = " ".join(str(part) for part in normalized["command"])

    if payload is None or raw_tool_name is None:
        return normalized

    strings = payload_strings(payload)
    if raw_tool_name == "run_command" and "command" not in normalized:
        command = _first_payload_text(strings, raw_tool_name)
        if command:
            normalized["command"] = command
    elif (
        raw_tool_name
        in {
            "edit_file",
            "read_file",
            "replace_file_content",
            "view_file",
            "write_file",
            "write_to_file",
            "multi_replace_file_content",
        }
        and "file_path" not in normalized
    ):
        path = _first_path_like_text(strings, raw_tool_name)
        if path:
            normalized["file_path"] = path
    elif (
        raw_tool_name in {"grep", "search", "grep_search"}
        and "pattern" not in normalized
    ):
        pattern = _first_payload_text(strings, raw_tool_name)
        if pattern:
            normalized["pattern"] = pattern

    return normalized


def _first_payload_text(strings: Sequence[str], raw_tool_name: str) -> str | None:
    for text in strings:
        if is_useful_free_text(text, raw_tool_name) and not looks_like_json(text):
            return text
    return None


def _first_path_like_text(strings: Sequence[str], raw_tool_name: str) -> str | None:
    for text in strings:
        if not is_useful_free_text(text, raw_tool_name):
            continue
        if "/" in text or "." in text:
            return text
    return None


def is_useful_free_text(text: str, raw_tool_name: str) -> bool:
    stripped = text.strip()
    return (
        bool(stripped) and stripped != raw_tool_name and stripped not in TOOL_NAME_KEYS
    )


def looks_like_json(text: str) -> bool:
    stripped = text.strip()
    return stripped.startswith("{") and stripped.endswith("}")


def alias_first(
    target: dict[str, Any],
    canonical_key: str,
    aliases: Sequence[str],
) -> None:
    if canonical_key in target:
        return
    for alias in aliases:
        value = target.get(alias)
        if value is not None:
            target[canonical_key] = value
            return


__all__ = [
    "AGY_TOOL_DISPLAY_NAMES",
    "agy_display_tool_name",
    "alias_first",
    "is_useful_free_text",
    "looks_like_json",
    "normalize_agy_tool_input",
    "TOOL_NAME_KEYS",
]
