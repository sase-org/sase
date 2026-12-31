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
from typing import TYPE_CHECKING, Any

from sase.core.rust import require_rust_binding
from sase.macro._sase_block_catalog import (
    MacroWires,
    load_project_macro_wires,
    resolve_project_target_wires,
    serialize_supplied_macros,
)
from sase.macro._sase_block_models import (
    SaseBlockAnalysis,
    SaseBlockArg,
    SaseBlockDiagnostic,
    SaseBlockProjectRef,
    SaseBlockResolvedDirective,
    SaseBlockResolvedMacro,
)
from sase.macro._sase_block_wire import analysis_from_wire

if TYPE_CHECKING:
    from sase.macro._catalog_models import StructuredCatalogEntry
    from sase.macro.models import Macro
    from sase.macro.workflow_models import Workflow
    from sase.project_tags.catalog import ProjectTagTarget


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
    allow_swarms: bool = False,
) -> SaseBlockAnalysis:
    """Analyze a SASE block interior using the Rust core analyzer.

    Pass ``include_macros=False`` for a discovery pass that resolves project
    references and syntax diagnostics before choosing the effective project's
    macro catalog.

    Pass ``allow_swarms=True`` only from a caller that can plan a block with
    several agents. Otherwise ``---``, ``%{ | }`` and ``%id`` are errors.
    """
    target_wires = resolve_project_target_wires(project_targets)
    if not include_macros:
        macro_wires = MacroWires()
    elif macros is not None:
        macro_wires = serialize_supplied_macros(macros)
    else:
        macro_wires = load_project_macro_wires(
            project=project,
            include_aliases=include_aliases,
        )

    binding = require_rust_binding("analyze_sase_block")
    payload = binding(
        {
            "text": text,
            "project_targets": target_wires,
            "macros": macro_wires.entries,
            "macro_bodies": macro_wires.bodies,
            "allow_swarms": allow_swarms,
        }
    )
    return analysis_from_wire(text, payload)


__all__ = [
    "SaseBlockAnalysis",
    "SaseBlockArg",
    "SaseBlockDiagnostic",
    "SaseBlockProjectRef",
    "SaseBlockResolvedDirective",
    "SaseBlockResolvedMacro",
    "analyze_sase_block",
]
