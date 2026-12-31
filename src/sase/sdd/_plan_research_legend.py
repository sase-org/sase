"""Strict, fail-closed checks on a legend's ``research:`` entries."""

from __future__ import annotations

from pathlib import Path

from sase.sdd._plan_research_context import (
    agent_turn_context,
    chain_read_events,
    explicit_snapshot_paths,
    is_same_turn_created,
    research_workspace_root,
    was_read_in_chain,
)
from sase.sdd._plan_research_lines import research_item_lines
from sase.sdd._plan_research_reports import READABLE_STATUSES
from sase.sdd.plan_validate import PlanDiagnostic, PlanDiagnosticSeverity

_SELF_CREATED_CODE = "legend-research-self-created"
_SELF_CREATED_MESSAGE = (
    "Legend plans require pre-existing research; do not create or modify "
    "the research artifact in the planning turn"
)
_UNREAD_CODE = "legend-research-unread"
_UNREAD_MESSAGE = (
    'Read the research artifact with `sase artifact read <ref> "<reason>"` '
    "before proposing a legend"
)


def check_legend_entries(
    content: str,
    entries: tuple[str, ...],
    artifacts_dir: str,
) -> list[PlanDiagnostic]:
    """Resolve every research entry and apply the strict guards."""
    lines = research_item_lines(content, len(entries))
    workspace_root = research_workspace_root()

    agent_turn, agent_name = agent_turn_context(artifacts_dir)
    read_events = chain_read_events(artifacts_dir) if agent_turn else ()
    explicit_paths = explicit_snapshot_paths(artifacts_dir)
    diagnostics: list[PlanDiagnostic] = []
    for index, entry in enumerate(entries):
        line = lines[index] if index < len(lines) else lines[0] if lines else None
        field_path = f"research[{index}]"
        resolved = _resolve_entry(entry, workspace_root, field_path, line)
        if isinstance(resolved, PlanDiagnostic):
            diagnostics.append(resolved)
            continue
        resolved_path, is_ref, canonical = resolved
        if resolved_path is not None and is_same_turn_created(
            resolved_path, explicit_paths
        ):
            diagnostics.append(
                PlanDiagnostic(
                    severity=PlanDiagnosticSeverity.ERROR,
                    code=_SELF_CREATED_CODE,
                    field_path=field_path,
                    message=_SELF_CREATED_MESSAGE,
                    line=line,
                )
            )
        if (
            agent_turn
            and is_ref
            and not was_read_in_chain(
                entry, canonical, read_events, artifacts_dir, agent_name
            )
        ):
            diagnostics.append(
                PlanDiagnostic(
                    severity=PlanDiagnosticSeverity.ERROR,
                    code=_UNREAD_CODE,
                    field_path=field_path,
                    message=_UNREAD_MESSAGE,
                    line=line,
                )
            )
    return diagnostics


def _resolve_entry(
    entry: str,
    workspace_root: Path,
    field_path: str,
    line: int | None,
) -> PlanDiagnostic | tuple[Path | None, bool, str | None]:
    """Resolve one entry, returning a diagnostic or ``(path, is_ref, canonical)``."""
    if "://" in entry:
        return PlanDiagnostic(
            severity=PlanDiagnosticSeverity.ERROR,
            code="legend-research-url-not-allowed",
            field_path=field_path,
            message=(
                f"{field_path} {entry!r} cites a URL; cite a resolvable "
                "artifact reference or repo-relative file path and place "
                "external URLs in the plan body"
            ),
            line=line,
        )
    if ":" in entry:
        return _resolve_ref_entry(entry, workspace_root, field_path, line)
    return _resolve_path_entry(entry, workspace_root, field_path, line)


def _is_registered_kind(kind: str, workspace_root: Path) -> bool:
    """Return whether *kind* is a registered artifact kind or document role.

    Catalog kinds (``file:``, ``bead:``, ...) come from the compiled-in
    registry. Document roles (``research:``, custom ``<doc>:``) are
    workspace-configured sidecar roles, so they resolve through the
    workspace's linked-repo config instead.
    """
    from sase.artifact_ref_kinds import parsable_artifact_ref_kinds

    if kind in parsable_artifact_ref_kinds():
        return True
    try:
        from sase._linked_repo_config import (
            configured_sidecar_roles,
            resolution_config,
        )
        from sase.sdd.store import document_sidecar_roles

        config = resolution_config(str(workspace_root), None)
        roles = document_sidecar_roles(
            configured_sidecar_roles(
                config,
                primary_workspace_dir=str(workspace_root),
            ),
        )
    except Exception:  # noqa: BLE001 - unconfigured roles read as unregistered.
        return False
    return kind in roles


def _resolve_ref_entry(
    entry: str,
    workspace_root: Path,
    field_path: str,
    line: int | None,
) -> PlanDiagnostic | tuple[Path | None, bool, str | None]:
    """Resolve one ``<kind>:<arg>`` research entry through the artifact CLI."""
    kind = entry.split(":", 1)[0]
    if not _is_registered_kind(kind, workspace_root):
        return PlanDiagnostic(
            severity=PlanDiagnosticSeverity.ERROR,
            code="legend-research-unknown-kind",
            field_path=field_path,
            message=(
                f"{field_path} {entry!r} uses an unregistered artifact "
                f"kind {kind!r}; cite a resolvable artifact reference or "
                "repo-relative file path"
            ),
            line=line,
        )
    from sase.artifact_cli.references import resolve_cli_document

    try:
        result = resolve_cli_document(entry)
    except Exception as exc:  # noqa: BLE001 - unresolvable reads as unresolved.
        return _unresolved(entry, field_path, line, str(exc))
    if result.resolution.status not in READABLE_STATUSES:
        return _unresolved(
            entry, field_path, line, getattr(result, "fallback_error", None)
        )
    resolved_path = result.resolution.resolved_path
    if resolved_path is not None and not _is_readable_document(Path(resolved_path)):
        return _unresolved(entry, field_path, line)
    path = Path(resolved_path) if resolved_path is not None else None
    return path, True, result.canonical_reference


def _resolve_path_entry(
    entry: str,
    workspace_root: Path,
    field_path: str,
    line: int | None,
) -> PlanDiagnostic | tuple[Path | None, bool, str | None]:
    """Resolve one repo-relative path entry against the workspace root."""
    candidate = (workspace_root / entry).resolve(strict=False)
    try:
        candidate.relative_to(workspace_root.resolve(strict=False))
    except ValueError:
        return PlanDiagnostic(
            severity=PlanDiagnosticSeverity.ERROR,
            code="legend-research-unsafe-path",
            field_path=field_path,
            message=(
                f"{field_path} {entry!r} escapes the workspace; cite a "
                "repo-relative file path under the workspace root"
            ),
            line=line,
        )
    if not _is_readable_document(candidate):
        return PlanDiagnostic(
            severity=PlanDiagnosticSeverity.ERROR,
            code="legend-research-missing-file",
            field_path=field_path,
            message=(
                f"{field_path} {entry!r} is not a readable non-empty UTF-8 "
                "file under the workspace root"
            ),
            line=line,
        )
    return candidate, False, None


def _unresolved(
    entry: str,
    field_path: str,
    line: int | None,
    detail: str | None = None,
) -> PlanDiagnostic:
    """Build the ``legend-research-unresolved`` diagnostic for one entry."""
    message = f"{field_path} {entry!r} did not resolve to a readable document"
    if detail:
        message += f": {detail}"
    return PlanDiagnostic(
        severity=PlanDiagnosticSeverity.ERROR,
        code="legend-research-unresolved",
        field_path=field_path,
        message=message,
        line=line,
    )


def _is_readable_document(path: Path) -> bool:
    """Return whether *path* is a non-empty UTF-8 file."""
    try:
        if not path.is_file():
            return False
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return False
    return bool(text.strip())
