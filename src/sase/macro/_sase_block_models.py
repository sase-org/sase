"""Typed semantic model of one analyzed SASE block interior."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from sase.macro.task_dispatch import TaskDispatch

SaseBlockDiagnosticSeverity = Literal["error", "warning", "information", "hint"]
SaseBlockProjectForm = Literal["plus_tag", "workspace"]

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
class SaseBlockPosition:
    """Zero-based UTF-16 LSP position within a SASE block."""

    line: int
    character: int


@dataclass(frozen=True, slots=True)
class SaseBlockRange:
    """Half-open ``[start, end)`` UTF-16 LSP range within a SASE block."""

    start: SaseBlockPosition
    end: SaseBlockPosition


@dataclass(frozen=True, slots=True)
class SaseBlockDiagnosticSuggestion:
    """One diagnostic quick-fix suggestion from the core analyzer."""

    value: str
    title: str
    range: SaseBlockRange
    new_text: str
    preferred: bool = False


@dataclass(frozen=True, slots=True)
class SaseBlockDiagnostic:
    """One diagnostic reported by ``analyze_sase_block``."""

    range: SaseBlockRange
    severity: SaseBlockDiagnosticSeverity
    code: str
    message: str
    suggestions: tuple[SaseBlockDiagnosticSuggestion, ...] = ()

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
    range: SaseBlockRange
    unresolved: bool = False


@dataclass(frozen=True, slots=True)
class SaseBlockFraming:
    """Line-payload ``::`` (or ``: ``) framing attached to a macro call."""

    start: int
    end: int
    range: SaseBlockRange
    text: str


@dataclass(frozen=True, slots=True)
class SaseBlockProjectRef:
    """One resolved ``+project`` tag or ``#gh:`` / ``#git:`` workspace ref."""

    form: SaseBlockProjectForm
    name: str
    workflow: str | None
    target: str
    start: int
    end: int
    range: SaseBlockRange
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
    range: SaseBlockRange
    name_start: int
    name_end: int
    syntax: str
    args: tuple[SaseBlockArg, ...]
    framing: SaseBlockFraming | None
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
    range: SaseBlockRange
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
    step_count: int = 0
    """Steps in the text and the macros it calls, before any template runs."""
    fork_count: int = 0
    """``%{ | }`` groups in the text and the macros it calls."""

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
