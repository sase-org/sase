"""Decode the ``analyze_sase_block`` wire payload into typed models."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sase.core.rust import require_rust_binding
from sase.macro._sase_block_models import (
    SaseBlockAnalysis,
    SaseBlockArg,
    SaseBlockDiagnostic,
    SaseBlockDiagnosticSeverity,
    SaseBlockDiagnosticSuggestion,
    SaseBlockFraming,
    SaseBlockPosition,
    SaseBlockProjectForm,
    SaseBlockProjectRef,
    SaseBlockRange,
    SaseBlockResolvedDirective,
    SaseBlockResolvedMacro,
)
from sase.macro.task_dispatch import TaskDispatch


def _byte_to_char_offsets(text: str) -> dict[int, int]:
    mapping: dict[int, int] = {}
    byte_index = 0
    for char_index, char in enumerate(text):
        mapping[byte_index] = char_index
        byte_index += len(char.encode("utf-8"))
    mapping[byte_index] = len(text)
    return mapping


def _char_offset(text: str, mapping: dict[int, int], byte_offset: Any) -> int:
    value = int(byte_offset)
    if value in mapping:
        return mapping[value]
    return len(text)


def _position_from_wire(payload: Mapping[str, Any]) -> SaseBlockPosition:
    return SaseBlockPosition(
        line=int(payload["line"]),
        character=int(payload["character"]),
    )


def _range_from_wire(payload: Mapping[str, Any]) -> SaseBlockRange:
    return SaseBlockRange(
        start=_position_from_wire(payload["start"]),
        end=_position_from_wire(payload["end"]),
    )


def _arg_from_wire(
    text: str,
    offsets: dict[int, int],
    payload: Mapping[str, Any],
) -> SaseBlockArg:
    raw_name = payload.get("name")
    return SaseBlockArg(
        name=str(raw_name) if raw_name is not None else None,
        value=str(payload["value"]),
        start=_char_offset(text, offsets, payload["start"]),
        end=_char_offset(text, offsets, payload["end"]),
        range=_range_from_wire(payload["range"]),
        unresolved=bool(payload.get("unresolved", False)),
    )


def _framing_from_wire(
    text: str,
    offsets: dict[int, int],
    payload: Mapping[str, Any] | None,
) -> SaseBlockFraming | None:
    if payload is None:
        return None
    return SaseBlockFraming(
        start=_char_offset(text, offsets, payload["start"]),
        end=_char_offset(text, offsets, payload["end"]),
        range=_range_from_wire(payload["range"]),
        text=str(payload["text"]),
    )


def _task_dispatch_from_wire(
    payload: Mapping[str, Any] | None,
) -> TaskDispatch | None:
    if payload is None:
        return None
    return TaskDispatch(
        prompt_input=str(payload["prompt_input"]),
        bead_input=str(payload["bead_input"]),
        delivery_kind=str(payload.get("delivery_kind", "research")),
        output_stores=tuple(str(item) for item in payload.get("output_stores", ())),
        plan_arg=str(payload["plan_arg"]),
        linker_args=tuple(str(item) for item in payload.get("linker_args", ())),
    )


def _project_ref_from_wire(
    text: str,
    offsets: dict[int, int],
    payload: Mapping[str, Any],
) -> SaseBlockProjectRef:
    raw_workflow = payload.get("workflow")
    raw_identity = payload.get("identity")
    raw_form = str(payload["form"])
    form: SaseBlockProjectForm = "workspace" if raw_form == "workspace" else "plus_tag"
    return SaseBlockProjectRef(
        form=form,
        name=str(payload["name"]),
        workflow=str(raw_workflow) if raw_workflow is not None else None,
        target=str(payload["target"]),
        start=_char_offset(text, offsets, payload["start"]),
        end=_char_offset(text, offsets, payload["end"]),
        range=_range_from_wire(payload["range"]),
        leading=bool(payload.get("leading", False)),
        nested=bool(payload.get("nested", False)),
        identity=str(raw_identity) if raw_identity is not None else None,
        resolved=bool(payload.get("resolved", False)),
        disabled=bool(payload.get("disabled", False)),
        ambiguous=bool(payload.get("ambiguous", False)),
    )


def _macro_from_wire(
    text: str,
    offsets: dict[int, int],
    payload: Mapping[str, Any],
) -> SaseBlockResolvedMacro:
    raw_resolved = payload.get("resolved_name")
    return SaseBlockResolvedMacro(
        name=str(payload["name"]),
        start=_char_offset(text, offsets, payload["start"]),
        end=_char_offset(text, offsets, payload["end"]),
        range=_range_from_wire(payload["range"]),
        name_start=_char_offset(text, offsets, payload["name_start"]),
        name_end=_char_offset(text, offsets, payload["name_end"]),
        syntax=str(payload["syntax"]),
        args=tuple(
            _arg_from_wire(text, offsets, item) for item in payload.get("args", ())
        ),
        framing=_framing_from_wire(text, offsets, payload.get("framing")),
        nested=bool(payload.get("nested", False)),
        is_open=bool(payload.get("is_open", False)),
        tags=tuple(str(tag) for tag in payload.get("tags", ())),
        task_dispatch=_task_dispatch_from_wire(payload.get("task_dispatch")),
        is_worker=bool(payload.get("is_worker", False)),
        is_planning_marker=bool(payload.get("is_planning_marker", False)),
        is_dispatch=bool(payload.get("is_dispatch", False)),
        plan_requested=payload.get("plan_requested"),
        linker_requested=payload.get("linker_requested"),
        sets_model=bool(payload.get("sets_model", False)),
        prompt_omitted=bool(payload.get("prompt_omitted", True)),
        resolved_name=str(raw_resolved) if raw_resolved is not None else None,
    )


def _directive_from_wire(
    text: str,
    offsets: dict[int, int],
    payload: Mapping[str, Any],
) -> SaseBlockResolvedDirective:
    return SaseBlockResolvedDirective(
        raw_name=str(payload["raw_name"]),
        canonical_name=str(payload["canonical_name"]),
        start=_char_offset(text, offsets, payload["start"]),
        end=_char_offset(text, offsets, payload["end"]),
        range=_range_from_wire(payload["range"]),
        args=tuple(
            _arg_from_wire(text, offsets, item) for item in payload.get("args", ())
        ),
        nested=bool(payload.get("nested", False)),
        is_open=bool(payload.get("is_open", False)),
        is_identity=bool(payload.get("is_identity", False)),
        sets_model=bool(payload.get("sets_model", False)),
    )


def _diagnostic_from_wire(payload: Mapping[str, Any]) -> SaseBlockDiagnostic:
    raw_data = payload.get("data")
    suggestions: list[SaseBlockDiagnosticSuggestion] = []
    if isinstance(raw_data, Mapping):
        for item in raw_data.get("suggestions", ()) or ():
            edit = item["edit"]
            suggestions.append(
                SaseBlockDiagnosticSuggestion(
                    value=str(item["value"]),
                    title=str(item["title"]),
                    range=_range_from_wire(edit["range"]),
                    new_text=str(edit["new_text"]),
                    preferred=bool(item.get("preferred", False)),
                )
            )
    raw_severity = str(payload["severity"])
    severity: SaseBlockDiagnosticSeverity
    if raw_severity in ("error", "warning", "information", "hint"):
        severity = raw_severity  # type: ignore[assignment]
    else:
        severity = "error"
    return SaseBlockDiagnostic(
        range=_range_from_wire(payload["range"]),
        severity=severity,
        code=str(payload["code"]),
        message=str(payload["message"]),
        suggestions=tuple(suggestions),
    )


def analysis_from_wire(text: str, payload: Mapping[str, Any]) -> SaseBlockAnalysis:
    offsets = _byte_to_char_offsets(text)
    schema_version = int(payload["schema_version"])
    expected_version = int(
        require_rust_binding("sase_block_analysis_wire_schema_version")()
    )
    if schema_version != expected_version:
        raise ValueError(
            f"Unsupported analyze_sase_block schema_version {schema_version}; "
            f"expected {expected_version}"
        )
    return SaseBlockAnalysis(
        schema_version=schema_version,
        project_refs=tuple(
            _project_ref_from_wire(text, offsets, item)
            for item in payload.get("project_refs", ())
        ),
        macros=tuple(
            _macro_from_wire(text, offsets, item) for item in payload.get("macros", ())
        ),
        directives=tuple(
            _directive_from_wire(text, offsets, item)
            for item in payload.get("directives", ())
        ),
        has_command_substitution=bool(payload.get("has_command_substitution", False)),
        diagnostics=tuple(
            _diagnostic_from_wire(item) for item in payload.get("diagnostics", ())
        ),
        sets_model=bool(payload.get("sets_model", False)),
        step_count=int(payload.get("step_count", 0)),
        fork_count=int(payload.get("fork_count", 0)),
    )
