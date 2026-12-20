"""Shared typed Python adapter over ``sase_core_rs.analyze_sase_block``.

Provides two-pass SASE-block static analysis without executing shell commands,
running workflows, opening bead stores, or launching agents:

1. A discovery pass (``include_macros=False``) surfaces ``+project`` /
   workspace overrides and top-level syntax facts so callers can resolve the
   effective project before loading project-scoped macro definitions.
2. An effective-project pass returns resolved macros (including
   ``task_dispatch`` contracts), directives, diagnostics, derived output stores,
   and planning/linker flags.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from sase.core.rust import require_rust_binding
from sase.macro.task_dispatch import TaskDispatch

if TYPE_CHECKING:
    from sase.macro._catalog_models import StructuredCatalogEntry
    from sase.macro.models import Macro
    from sase.macro.workflow_models import Workflow
    from sase.project_tags.catalog import ProjectTagTarget

_DiagnosticSeverity = Literal["error", "warning", "information", "hint"]
_ProjectForm = Literal["plus_tag", "workspace"]

_PROJECT_ERROR_CODES = frozenset(
    {
        "multiple_projects_in_sase_block",
        "multiple_leading_overrides",
        "misplaced_project_override",
        "ambiguous_project_override",
        "disabled_project_override",
        "unresolved_project_override",
    }
)


@dataclass(frozen=True, slots=True)
class _SaseBlockPosition:
    """Zero-based UTF-16 LSP position within a SASE block."""

    line: int
    character: int


@dataclass(frozen=True, slots=True)
class _SaseBlockRange:
    """Half-open ``[start, end)`` UTF-16 LSP range within a SASE block."""

    start: _SaseBlockPosition
    end: _SaseBlockPosition


@dataclass(frozen=True, slots=True)
class _SaseBlockDiagnosticSuggestion:
    """One diagnostic quick-fix suggestion from the core analyzer."""

    value: str
    title: str
    range: _SaseBlockRange
    new_text: str
    preferred: bool = False


@dataclass(frozen=True, slots=True)
class SaseBlockDiagnostic:
    """One diagnostic reported by ``analyze_sase_block``."""

    range: _SaseBlockRange
    severity: _DiagnosticSeverity
    code: str
    message: str
    suggestions: tuple[_SaseBlockDiagnosticSuggestion, ...] = ()

    @property
    def is_error(self) -> bool:
        """Return ``True`` when this diagnostic has ``error`` severity."""
        return self.severity == "error"


@dataclass(frozen=True, slots=True)
class SaseBlockArg:
    """One positional or named call/directive argument span."""

    name: str | None
    value: str
    start: int
    end: int
    range: _SaseBlockRange
    unresolved: bool = False


@dataclass(frozen=True, slots=True)
class _SaseBlockFraming:
    """Line-payload ``::`` (or ``: ``) framing attached to a macro call."""

    start: int
    end: int
    range: _SaseBlockRange
    text: str


@dataclass(frozen=True, slots=True)
class SaseBlockProjectRef:
    """One resolved ``+project`` tag or ``#gh:`` / ``#git:`` workspace ref."""

    form: _ProjectForm
    name: str
    workflow: str | None
    target: str
    start: int
    end: int
    range: _SaseBlockRange
    leading: bool
    nested: bool
    identity: str | None
    resolved: bool
    disabled: bool
    ambiguous: bool


@dataclass(frozen=True, slots=True)
class SaseBlockResolvedMacro:
    """One top-level ``#`` call with resolved catalog and dispatch facts."""

    name: str
    start: int
    end: int
    range: _SaseBlockRange
    name_start: int
    name_end: int
    syntax: str
    args: tuple[SaseBlockArg, ...]
    framing: _SaseBlockFraming | None
    nested: bool
    is_open: bool
    tags: tuple[str, ...]
    task_dispatch: TaskDispatch | None
    is_worker: bool
    is_planning_marker: bool
    is_dispatch: bool
    plan_requested: bool | None
    linker_requested: bool | None
    sets_model: bool
    prompt_omitted: bool
    resolved_name: str | None


@dataclass(frozen=True, slots=True)
class SaseBlockResolvedDirective:
    """One top-level ``%`` directive with canonical name and role facts."""

    raw_name: str
    canonical_name: str
    start: int
    end: int
    range: _SaseBlockRange
    args: tuple[SaseBlockArg, ...]
    nested: bool
    is_open: bool
    is_identity: bool
    sets_model: bool


@dataclass(frozen=True, slots=True)
class SaseBlockAnalysis:
    """Typed semantic analysis of one SASE block interior."""

    schema_version: int
    project_refs: tuple[SaseBlockProjectRef, ...]
    macros: tuple[SaseBlockResolvedMacro, ...]
    directives: tuple[SaseBlockResolvedDirective, ...]
    has_command_substitution: bool
    diagnostics: tuple[SaseBlockDiagnostic, ...]
    sets_model: bool

    @property
    def errors(self) -> tuple[SaseBlockDiagnostic, ...]:
        """Return diagnostics with ``error`` severity."""
        return tuple(d for d in self.diagnostics if d.is_error)

    @property
    def has_errors(self) -> bool:
        """Return ``True`` if any diagnostic has ``error`` severity."""
        return any(d.is_error for d in self.diagnostics)

    @property
    def top_level_project_refs(self) -> tuple[SaseBlockProjectRef, ...]:
        """Return non-nested project references."""
        return tuple(ref for ref in self.project_refs if not ref.nested)

    @property
    def leading_project_refs(self) -> tuple[SaseBlockProjectRef, ...]:
        """Return non-nested leading project override references."""
        return tuple(ref for ref in self.project_refs if ref.leading and not ref.nested)

    @property
    def explicit_project_identity(self) -> str | None:
        """Return the single resolved, enabled project key, else ``None``."""
        if any(d.code in _PROJECT_ERROR_CODES for d in self.diagnostics):
            return None
        top = self.top_level_project_refs
        if not top:
            return None
        if any(
            not ref.leading
            or not ref.resolved
            or ref.disabled
            or ref.ambiguous
            or not ref.identity
            for ref in top
        ):
            return None
        identities = {ref.identity for ref in top if ref.identity is not None}
        if len(identities) != 1:
            return None
        return next(iter(identities))

    @property
    def worker_macros(self) -> tuple[SaseBlockResolvedMacro, ...]:
        """Return explicit worker macro calls (``work_task_bead`` or ``bob``)."""
        return tuple(macro for macro in self.macros if macro.is_worker)

    @property
    def dispatch_macros(self) -> tuple[SaseBlockResolvedMacro, ...]:
        """Return resolved ``task_dispatch`` macro calls."""
        return tuple(macro for macro in self.macros if macro.is_dispatch)

    @property
    def planning_markers(self) -> tuple[SaseBlockResolvedMacro, ...]:
        """Return planning marker calls (``#plan``, ``#tale``, etc.)."""
        return tuple(macro for macro in self.macros if macro.is_planning_marker)

    @property
    def plan_requested(self) -> bool | None:
        """Return whether planning is requested, or ``None`` if unresolvable."""
        if self.planning_markers:
            return True
        if self.dispatch_macros:
            if any(macro.plan_requested is True for macro in self.dispatch_macros):
                return True
            if any(macro.plan_requested is None for macro in self.dispatch_macros):
                return None
            return False
        return False

    @property
    def linker_requested(self) -> bool | None:
        """Return whether a research linker is requested, or ``None`` if unknown."""
        if self.dispatch_macros:
            if any(macro.linker_requested is True for macro in self.dispatch_macros):
                return True
            if any(macro.linker_requested is None for macro in self.dispatch_macros):
                return None
            return False
        return False

    @property
    def has_unresolved_controls(self) -> bool:
        """Return ``True`` when planning or linker controls are unresolvable."""
        return self.plan_requested is None or self.linker_requested is None

    @property
    def output_stores(self) -> tuple[str, ...]:
        """Return ordered unique output stores required by this block."""
        stores: list[str] = ["beads", "agents"]
        for macro in self.dispatch_macros:
            if macro.task_dispatch is None:
                continue
            for store in macro.task_dispatch.output_stores:
                if store not in stores:
                    stores.append(store)
        if self.plan_requested is True and "plans" not in stores:
            stores.append("plans")
        is_pure_research = (
            bool(self.dispatch_macros)
            and all(
                macro.task_dispatch is not None
                and macro.task_dispatch.delivery_kind == "research"
                for macro in self.dispatch_macros
            )
            and not self.worker_macros
            and self.plan_requested is False
        )
        if not is_pure_research and "primary" not in stores:
            stores.append("primary")
        return tuple(stores)


def analyze_sase_block(
    text: str,
    *,
    project: str | None = None,
    include_macros: bool = True,
    project_targets: Sequence[ProjectTagTarget | Mapping[str, Any]] | None = None,
    macros: (
        Sequence[Workflow | Macro | StructuredCatalogEntry | Mapping[str, Any]]
        | Mapping[str, Workflow | Macro | StructuredCatalogEntry | Mapping[str, Any]]
        | None
    ) = None,
    include_aliases: bool = True,
) -> SaseBlockAnalysis:
    """Analyze a SASE block interior using the Rust core analyzer.

    Pass ``include_macros=False`` for a discovery pass that resolves project
    references and syntax diagnostics before choosing the effective project's
    macro catalog.
    """
    target_wires = _resolve_project_target_wires(project_targets)
    if not include_macros:
        macro_wires: list[dict[str, Any]] = []
    elif macros is not None:
        macro_wires = _serialize_supplied_macros(macros)
    else:
        macro_wires = _load_project_macro_wires(
            project=project,
            include_aliases=include_aliases,
        )

    binding = require_rust_binding("analyze_sase_block")
    payload = binding(
        {
            "text": text,
            "project_targets": target_wires,
            "macros": macro_wires,
        }
    )
    return _analysis_from_wire(text, payload)


def _resolve_project_target_wires(
    project_targets: Sequence[ProjectTagTarget | Mapping[str, Any]] | None,
) -> list[dict[str, Any]]:
    if project_targets is None:
        from sase.project_tags.catalog import load_project_tag_catalog

        return [dict(item) for item in load_project_tag_catalog().wire_targets()]

    wires: list[dict[str, Any]] = []
    for target in project_targets:
        if hasattr(target, "to_wire"):
            wires.append(dict(target.to_wire()))  # type: ignore[union-attr]
        elif isinstance(target, Mapping):
            wires.append(dict(target))
        else:
            raise TypeError(
                f"Expected ProjectTagTarget or mapping, got {type(target).__name__}"
            )
    return wires


def _serialize_supplied_macros(
    macros: (
        Sequence[Workflow | Macro | StructuredCatalogEntry | Mapping[str, Any]]
        | Mapping[str, Workflow | Macro | StructuredCatalogEntry | Mapping[str, Any]]
    ),
) -> list[dict[str, Any]]:
    if isinstance(macros, Mapping):
        return [
            _macro_definition_to_wire(item, name_override=str(name))
            for name, item in macros.items()
        ]
    return [_macro_definition_to_wire(item) for item in macros]


def _load_project_macro_wires(
    *,
    project: str | None,
    include_aliases: bool,
) -> list[dict[str, Any]]:
    from sase.macro.loader import get_all_prompts
    from sase.macro.local_trust import blocked_local_macro_message
    from sase.macro.project_identity import canonical_macro_project

    canonical_project = canonical_macro_project(project) if project else None
    loader_project = None if canonical_project == "home" else canonical_project
    prompts = get_all_prompts(project=loader_project)

    by_name: dict[str, dict[str, Any]] = {}
    for name, wf in prompts.items():
        if (
            blocked_local_macro_message(
                name,
                catalog_item=wf,
                project=loader_project,
            )
            is not None
        ):
            continue
        by_name[name] = _workflow_to_assist_wire(name, wf)

    if include_aliases:
        _append_alias_wires(by_name)

    return list(by_name.values())


def _append_alias_wires(by_name: dict[str, dict[str, Any]]) -> None:
    try:
        from sase.config import load_merged_config

        aliases = load_merged_config().get("macro_aliases", {})
    except Exception:
        return
    if not isinstance(aliases, Mapping):
        return
    for alias_name, target_name in aliases.items():
        if not isinstance(alias_name, str) or not isinstance(target_name, str):
            continue
        if alias_name in by_name or target_name not in by_name:
            continue
        target_wire = dict(by_name[target_name])
        target_wire["name"] = alias_name
        target_wire["display_label"] = alias_name
        prefix = str(target_wire.get("reference_prefix") or "#")
        target_wire["insertion"] = f"{prefix}{alias_name}"
        by_name[alias_name] = target_wire


def _macro_definition_to_wire(
    item: Workflow | Macro | StructuredCatalogEntry | Mapping[str, Any],
    *,
    name_override: str | None = None,
) -> dict[str, Any]:
    from sase.macro._catalog_models import StructuredCatalogEntry
    from sase.macro.models import Macro, macro_to_workflow
    from sase.macro.workflow_models import Workflow

    if isinstance(item, Mapping):
        wire = dict(item)
        if name_override is not None:
            wire.setdefault("name", name_override)
        dispatch = wire.get("task_dispatch")
        if isinstance(dispatch, TaskDispatch):
            wire["task_dispatch"] = dispatch.to_mapping()
        return wire
    if isinstance(item, StructuredCatalogEntry):
        from sase.macro.highlight import macro_arg_assist_entries_to_wire

        [wire] = macro_arg_assist_entries_to_wire([item])
        if name_override is not None:
            wire["name"] = name_override
        return wire
    if isinstance(item, Macro):
        wf = macro_to_workflow(item)
        return _workflow_to_assist_wire(name_override or item.name, wf)
    if isinstance(item, Workflow):
        return _workflow_to_assist_wire(name_override or item.name, item)
    raise TypeError(f"Unsupported macro catalog item type: {type(item).__name__}")


def _workflow_to_assist_wire(name: str, wf: Workflow) -> dict[str, Any]:
    from sase.macro._catalog_format import format_inputs
    from sase.macro._catalog_structured import display_label, structured_inputs
    from sase.macro._input_hint_wire import macro_input_hint_to_wire
    from sase.macro.reference_display import (
        workflow_kind_value,
        workflow_reference_insertion,
        workflow_reference_prefix,
    )

    inputs = structured_inputs(wf.inputs, include_string_defaults=True)
    dispatch = wf.task_dispatch
    dispatch_wire = (
        dispatch.to_mapping() if isinstance(dispatch, TaskDispatch) else dispatch
    )
    return {
        "name": name,
        "display_label": display_label(name),
        "insertion": workflow_reference_insertion(name, wf),
        "reference_prefix": workflow_reference_prefix(wf),
        "kind": workflow_kind_value(wf),
        "source_bucket": "",
        "project": None,
        "tags": sorted(tag.value for tag in wf.tags),
        "task_dispatch": dispatch_wire,
        "input_signature": format_inputs(wf.inputs) or None,
        "inputs": [
            macro_input_hint_to_wire(
                name=inp.name,
                type=inp.type,
                description=inp.description,
                required=inp.required,
                default_display=inp.default_display,
                position=inp.position,
                repeatable=inp.repeatable,
                keyword_only=inp.keyword_only,
                choices=inp.choices,
                named_type=inp.named_type,
                value_role=inp.value_role,
            )
            for inp in inputs
        ],
        "content_preview": None,
        "description": wf.description,
        "source_path_display": None,
        "definition_path": None,
        "definition_range": None,
        "is_skill": wf.skill_name is not None,
        "skill_name": wf.skill_name,
        "memory_type": wf.memory_type,
    }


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


def _position_from_wire(payload: Mapping[str, Any]) -> _SaseBlockPosition:
    return _SaseBlockPosition(
        line=int(payload["line"]),
        character=int(payload["character"]),
    )


def _range_from_wire(payload: Mapping[str, Any]) -> _SaseBlockRange:
    return _SaseBlockRange(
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
) -> _SaseBlockFraming | None:
    if payload is None:
        return None
    return _SaseBlockFraming(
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
    form: _ProjectForm = "workspace" if raw_form == "workspace" else "plus_tag"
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
    suggestions: list[_SaseBlockDiagnosticSuggestion] = []
    if isinstance(raw_data, Mapping):
        for item in raw_data.get("suggestions", ()) or ():
            edit = item["edit"]
            suggestions.append(
                _SaseBlockDiagnosticSuggestion(
                    value=str(item["value"]),
                    title=str(item["title"]),
                    range=_range_from_wire(edit["range"]),
                    new_text=str(edit["new_text"]),
                    preferred=bool(item.get("preferred", False)),
                )
            )
    raw_severity = str(payload["severity"])
    severity: _DiagnosticSeverity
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


def _analysis_from_wire(text: str, payload: Mapping[str, Any]) -> SaseBlockAnalysis:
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
    )


__all__ = [
    "SaseBlockAnalysis",
    "SaseBlockArg",
    "SaseBlockDiagnostic",
    "SaseBlockProjectRef",
    "SaseBlockResolvedDirective",
    "SaseBlockResolvedMacro",
    "analyze_sase_block",
]
