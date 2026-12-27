"""The ``presentation.copy`` snippets a custom gate's author declares.

The rules are the question ones: at most 20 unique items of 4 KiB, with labels
up to 48 characters. Only custom gates take them. Every other kind has its
presentation written by code in this repo, so a ``copy`` list there would be
dropped without a word; creation rejects it instead.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sase.core.question_copy_facade import (
    CopyItemsValidationError,
    QuestionCopyDisplay,
    display_copy_items,
    normalize_copy_items,
)
from sase.notification_gates.model_validation import GateError

_COPY_FIELD = "copy"
_COPY_TARGET = f"presentation.{_COPY_FIELD}"


def normalize_gate_copy(kind: str, presentation: Mapping[str, Any]) -> dict[str, Any]:
    """Return *presentation* with a canonical ``copy`` list, or none if empty."""
    result = dict(presentation)
    if _COPY_FIELD not in result:
        return result
    if kind != "custom":
        raise GateError("unsupported_gate_copy", _COPY_TARGET, _unsupported(kind))
    try:
        items = normalize_copy_items(result[_COPY_FIELD])
    except CopyItemsValidationError as exc:
        raise GateError(
            "invalid_gate_copy", f"presentation.{exc.location}", exc.message
        ) from exc
    if items:
        result[_COPY_FIELD] = items
    else:
        result.pop(_COPY_FIELD)
    return result


def validate_gate_copy(kind: str, presentation: Mapping[str, Any]) -> None:
    """Reject a spec whose ``copy`` list skipped :func:`normalize_gate_copy`."""
    canonical = normalize_gate_copy(kind, presentation)
    if canonical.get(_COPY_FIELD) != presentation.get(_COPY_FIELD):
        raise GateError(
            "invalid_gate_copy", _COPY_TARGET, "copy items must already be canonical"
        )


def declared_gate_copy(envelope: Mapping[str, Any]) -> QuestionCopyDisplay:
    """Read a stored gate's snippets, counting malformed entries as unavailable."""
    presentation = envelope.get("presentation")
    if not isinstance(presentation, Mapping):
        return QuestionCopyDisplay(items=(), unavailable=0)
    return display_copy_items(presentation.get(_COPY_FIELD))


def _unsupported(kind: str) -> str:
    if kind == "question":
        return (
            "question gates do not take presentation.copy; declare copyable "
            "values in the question's own 'copy' field"
        )
    return f"only custom gates take presentation.copy, not {kind} gates"


__all__ = [
    "declared_gate_copy",
    "normalize_gate_copy",
    "validate_gate_copy",
]
