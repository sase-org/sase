"""Python facade for the Rust question-copy contract.

Questions and custom gates declare copyable values under the same rules.
``normalize_copy_items`` and ``display_copy_items`` read one ``copy`` array for
either; the question functions add only question-relative error locations.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sase.core.rust import require_rust_binding


@dataclass(frozen=True)
class QuestionCopyItem:
    """One validated text value that can be copied from a question."""

    text: str
    label: str | None = None


@dataclass(frozen=True)
class QuestionCopyDisplay:
    """Tolerant display result, including invalid stored entries."""

    items: tuple[QuestionCopyItem, ...]
    unavailable: int


@dataclass(frozen=True)
class QuestionCopyCandidate:
    """One conservative item detected in question prose."""

    text: str
    kind: str


class QuestionCopyValidationError(ValueError):
    """Strict copy-contract error with its question-relative location."""

    def __init__(self, target: str, message: str) -> None:
        super().__init__(f"{target}: {message}")
        self.target = target
        self.message = message


class CopyItemsValidationError(ValueError):
    """Strict copy-contract error located inside one ``copy`` array."""

    def __init__(self, location: str, message: str) -> None:
        super().__init__(f"{location}: {message}")
        self.location = location
        self.message = message


def normalize_copy_items(value: object) -> list[dict[str, Any]]:
    """Return the canonical form of one ``copy`` array, whoever declares it.

    Raises :class:`CopyItemsValidationError` with a location such as
    ``copy[1].text``. An empty array is valid and stays empty.
    """
    normalize = require_rust_binding("normalize_question_copy")
    try:
        items = normalize(value)
    except ValueError as exc:
        raise _copy_items_validation_error(exc) from exc
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise TypeError("normalize_question_copy returned a malformed result")
    return [dict(item) for item in items]


def display_copy_items(value: object) -> QuestionCopyDisplay:
    """Read one stored ``copy`` value tolerantly, counting malformed entries."""
    binding = require_rust_binding("display_question_copy")
    result = binding(value)
    if not isinstance(result, dict):
        raise TypeError("display_question_copy returned a non-mapping")
    raw_items = result.get("items")
    unavailable = result.get("unavailable")
    if not isinstance(raw_items, list) or not isinstance(unavailable, int):
        raise TypeError("display_question_copy returned a malformed result")

    items: list[QuestionCopyItem] = []
    for raw_item in raw_items:
        if not isinstance(raw_item, dict) or not isinstance(raw_item.get("text"), str):
            raise TypeError("display_question_copy returned a malformed item")
        label = raw_item.get("label")
        if label is not None and not isinstance(label, str):
            raise TypeError("display_question_copy returned a malformed label")
        items.append(QuestionCopyItem(text=raw_item["text"], label=label))
    return QuestionCopyDisplay(items=tuple(items), unavailable=unavailable)


def normalize_questions_copy(
    questions: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return questions with canonical ``copy`` arrays for creation paths.

    Empty arrays are accepted by the core normalizer and omitted from the
    returned question object. Questions without ``copy`` are preserved.
    """
    result: list[dict[str, Any]] = []
    for question_index, raw_question in enumerate(questions):
        question = dict(raw_question)
        if "copy" in question:
            try:
                items = normalize_copy_items(question["copy"])
            except CopyItemsValidationError as exc:
                raise QuestionCopyValidationError(
                    f"question[{question_index}].{exc.location}", exc.message
                ) from exc
            if items:
                question["copy"] = items
            else:
                question.pop("copy")
        result.append(question)
    return result


def display_question_copy_items(
    question: Mapping[str, Any],
) -> QuestionCopyDisplay:
    """Read question copy metadata tolerantly for display surfaces."""
    return display_copy_items(question.get("copy"))


def detect_question_copy_candidates(
    question_text: str,
    declared_texts: tuple[str, ...],
) -> tuple[QuestionCopyCandidate, ...]:
    """Find safe, non-declared copy candidates in question prose."""
    binding = require_rust_binding("detect_question_copy_candidates")
    result = binding(question_text, list(declared_texts))
    if not isinstance(result, list):
        raise TypeError("detect_question_copy_candidates returned a non-list")

    candidates: list[QuestionCopyCandidate] = []
    for item in result:
        if not isinstance(item, dict):
            raise TypeError("detect_question_copy_candidates returned a malformed item")
        text = item.get("text")
        kind = item.get("kind")
        if (
            not isinstance(text, str)
            or not isinstance(kind, str)
            or kind
            not in {
                "code",
                "url",
                "ref",
            }
        ):
            raise TypeError("detect_question_copy_candidates returned a malformed item")
        candidates.append(QuestionCopyCandidate(text=text, kind=kind))
    return tuple(candidates)


def _copy_items_validation_error(error: ValueError) -> CopyItemsValidationError:
    message = str(error)
    _code, separator, detail = message.partition(": ")
    if not separator:
        detail = message
    location, separator, reason = detail.partition(": ")
    if location != "copy" and not location.startswith("copy["):
        location = "copy"
    return CopyItemsValidationError(location, reason if separator else detail)


__all__ = [
    "CopyItemsValidationError",
    "QuestionCopyCandidate",
    "QuestionCopyDisplay",
    "QuestionCopyItem",
    "QuestionCopyValidationError",
    "detect_question_copy_candidates",
    "display_copy_items",
    "display_question_copy_items",
    "normalize_copy_items",
    "normalize_questions_copy",
]
