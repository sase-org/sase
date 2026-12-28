"""Layer-2 host checks for legend plan ``research:`` locators.

Layer-1 (``sase-core``) validates ``research:`` syntax offline: scalar or
1-5 unique strings, no placeholders, no absolute/unsafe paths, and only
non-plan artifact kinds. This module resolves each locator against the
host — the filesystem, the artifact index, and the proposing agent's
own audit trail — and runs only in authoring (``sase plan propose``),
never in CI ``mode="archived"`` validation.

Enforcement follows ``decisions:research_enforcement = strict``:

- ``legend-research-self-created`` (error): the research file was created
  or modified in the planning turn. Legend plans require pre-existing
  research.
- ``legend-research-unread`` (error, agent turns only): no audited
  ``sase artifact read`` of the artifact-ref entry exists in the
  session/handoff chain. Direct human CLI runs skip this check.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from sase.sdd.plan_validate import (
    PlanDiagnostic,
    PlanDiagnosticSeverity,
    PlanValidationResult,
)

#: Resolution statuses that prove a reference points at a real document.
_READABLE_STATUSES = frozenset({"exact", "drifted", "vcs_backed"})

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


def validate_plan_research(
    content: str,
    validation: PlanValidationResult,
    artifacts_dir: str,
) -> list[PlanDiagnostic]:
    """Run Layer-2 ``research:`` host checks for one validated legend plan.

    Returns extra diagnostics; an empty list means every locator resolved
    to pre-existing, readable research. Never raises: unexpected host
    failures surface as a single error diagnostic so ``strict`` stays
    fail-closed without a traceback.
    """
    plan = validation.plan
    if plan is None or plan.tier != "legend":
        return []
    entries = tuple(plan.research)
    if not entries:
        return []
    try:
        return _validate_entries(content, entries, artifacts_dir)
    except Exception as exc:  # noqa: BLE001 - strict stays fail-closed.
        return [
            PlanDiagnostic(
                severity=PlanDiagnosticSeverity.ERROR,
                code="legend-research-host-check-failed",
                field_path="research",
                message=f"legend research host checks failed: {exc}",
                line=_research_key_line(content),
            )
        ]


def _validate_entries(
    content: str,
    entries: tuple[str, ...],
    artifacts_dir: str,
) -> list[PlanDiagnostic]:
    """Resolve every research entry and apply the strict guards."""
    lines = _research_item_lines(content, len(entries))
    workspace_root = _workspace_root()

    agent_turn, agent_name = _agent_turn_context(artifacts_dir)
    read_events = _chain_read_events(artifacts_dir) if agent_turn else ()
    explicit_paths = _explicit_snapshot_paths(artifacts_dir)
    diagnostics: list[PlanDiagnostic] = []
    for index, entry in enumerate(entries):
        line = lines[index] if index < len(lines) else lines[0] if lines else None
        field_path = f"research[{index}]"
        resolved = _resolve_entry(entry, workspace_root, field_path, line)
        if isinstance(resolved, PlanDiagnostic):
            diagnostics.append(resolved)
            continue
        resolved_path, is_ref, canonical = resolved
        if resolved_path is not None and _is_same_turn_created(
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
            and not _was_read_in_chain(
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
    from sase.artifact_cli.references import resolve_cli_reference

    try:
        result = resolve_cli_reference(entry)
    except Exception as exc:  # noqa: BLE001 - unresolvable reads as unresolved.
        return _unresolved(entry, field_path, line, str(exc))
    if result.resolution.status not in _READABLE_STATUSES:
        return _unresolved(entry, field_path, line)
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


def _is_same_turn_created(path: Path, explicit_paths: set[str]) -> bool:
    """Return whether *path* was created or modified in the planning turn.

    A dirty (modified or untracked) git working-tree entry counts as
    same-turn work, as does a ``file:explicit:`` snapshot stored by the
    proposing agent's own run. Unresolvable git context fails open here:
    without a repository there is nothing to compare against.
    """
    try:
        resolved = str(path.resolve(strict=False))
    except OSError:
        return False
    if resolved in explicit_paths:
        return True
    repo_root = _containing_repo_root(path)
    if repo_root is None:
        return False
    try:
        from sase.workspace_provider.slot_refusal import bounded_dirty_paths
    except Exception:  # noqa: BLE001 - no git context, no verdict.
        return False
    dirty = bounded_dirty_paths(repo_root)
    if not dirty:
        return False
    try:
        relative = path.resolve(strict=False).relative_to(
            repo_root.resolve(strict=False)
        )
    except (OSError, ValueError):
        return False
    return relative.as_posix() in set(dirty)


def _containing_repo_root(path: Path) -> Path | None:
    """Return the nearest ancestor directory containing ``.git``, if any."""
    try:
        current = path.resolve(strict=False).parent
    except OSError:
        return None
    for _ in range(64):
        try:
            if (current / ".git").exists():
                return current
        except OSError:
            return None
        parent = current.parent
        if parent == current:
            return None
        current = parent
    return None


def _explicit_snapshot_paths(artifacts_dir: str) -> set[str]:
    """Return stored paths of this run's ``file:explicit:`` snapshots."""
    if not artifacts_dir.strip():
        return set()
    try:
        from sase.core.artifact_file_explicit import list_explicit_artifact_files
    except Exception:  # noqa: BLE001 - snapshots are advisory.
        return set()
    try:
        rows = list_explicit_artifact_files(artifacts_dir)
    except Exception:  # noqa: BLE001 - snapshots are advisory.
        return set()
    paths: set[str] = set()
    for row in rows:
        for attr in ("stored_path", "path", "resolved_path"):
            value = getattr(row, attr, None)
            if isinstance(value, str) and value.strip():
                try:
                    paths.add(str(Path(value).resolve(strict=False)))
                except OSError:
                    continue
    return paths


def _agent_turn_context(artifacts_dir: str) -> tuple[bool, str | None]:
    """Return ``(in_agent_turn, agent_name)`` for the proposing process."""
    if not artifacts_dir.strip():
        return False, None
    if "SASE_ARTIFACTS_DIR" not in os.environ and "SASE_AGENT" not in os.environ:
        return False, None
    try:
        from sase.agent.identity import resolve_audit_identity

        identity = resolve_audit_identity(os.environ)
    except Exception:  # noqa: BLE001 - identity failure means no agent turn.
        return False, None
    if identity.source == "interactive":
        return False, None
    return True, identity.name or None


def _chain_read_events(artifacts_dir: str) -> tuple[Any, ...]:
    """Return recorded artifact-read events for the proposing project."""
    try:
        from sase.artifact_read_log import read_artifact_read_events
        from sase.turns.settlement import project_name_from_artifacts_dir
    except Exception:  # noqa: BLE001 - no read history, every ref is unread.
        return ()
    try:
        project = project_name_from_artifacts_dir(artifacts_dir)
    except Exception:  # noqa: BLE001 - no project, no history.
        return ()
    try:
        return tuple(read_artifact_read_events(project=project))
    except Exception:  # noqa: BLE001 - no read history, every ref is unread.
        return ()


def _was_read_in_chain(
    entry: str,
    canonical: str | None,
    events: tuple[Any, ...],
    artifacts_dir: str,
    agent_name: str | None,
) -> bool:
    """Return whether the chain recorded an audited read of *entry*."""
    wanted = {entry.strip()}
    if canonical is not None and canonical.strip():
        wanted.add(canonical.strip())
    for event in events:
        if getattr(event, "target_project", None) is not None:
            continue
        ref = getattr(event, "ref", None)
        if not isinstance(ref, str) or ref.strip() not in wanted:
            continue
        if getattr(event, "artifacts_dir", None) == artifacts_dir:
            return True
        if agent_name is not None and getattr(event, "agent_name", None) == agent_name:
            return True
        if agent_name is not None and _same_session(
            str(getattr(event, "agent_name", "") or ""), agent_name
        ):
            return True
    return False


def _same_session(event_agent: str, agent_name: str) -> bool:
    """Return whether two agent names belong to one session chain."""
    try:
        from sase.plan_chain import agent_session_base
    except Exception:  # noqa: BLE001 - fall back to exact matching.
        return False
    try:
        return bool(event_agent) and agent_session_base(
            event_agent
        ) == agent_session_base(agent_name)
    except Exception:  # noqa: BLE001 - fall back to exact matching.
        return False


def _workspace_root() -> Path:
    """Return the primary workspace root for repo-relative research paths."""
    from sase.env_contracts import provider_project_dir_from_env

    try:
        project_dir = provider_project_dir_from_env()
    except Exception:  # noqa: BLE001 - fall back to the process directory.
        project_dir = None
    if project_dir:
        return Path(project_dir)
    return Path.cwd()


def _research_key_line(content: str) -> int | None:
    """Return the 1-based line of the frontmatter ``research:`` key, if any."""
    from sase.sdd.frontmatter import frontmatter_span

    end = frontmatter_span(content)
    if end is None:
        return None
    for lineno, raw_line in enumerate(content[4:end].splitlines(), start=2):
        stripped = raw_line.strip()
        if stripped.startswith("research:") or stripped.startswith("research :"):
            return lineno
    return None


def _research_item_lines(content: str, count: int) -> list[int | None]:
    """Return best-effort 1-based lines for ``research:`` and its items."""
    key_line = _research_key_line(content)
    if key_line is None:
        return []
    from sase.sdd.frontmatter import frontmatter_span

    end = frontmatter_span(content)
    if end is None:
        return [key_line] * count
    raw_lines = content[4:end].splitlines()
    # ``key_line`` counts from the opening fence: index 0 is the fence,
    # so the key sits at raw_lines[key_line - 2].
    key_index = key_line - 2
    key_text = raw_lines[key_index] if 0 <= key_index < len(raw_lines) else ""
    if key_text.split(":", 1)[-1].strip():
        return [key_line] * count
    lines: list[int | None] = []
    for offset in range(key_index + 1, len(raw_lines)):
        if len(lines) >= count:
            break
        if raw_lines[offset].strip().startswith("-"):
            lines.append(offset + 2)
        elif not raw_lines[offset].strip():
            continue
        else:
            break
    while len(lines) < count:
        lines.append(key_line)
    return lines


__all__ = ["validate_plan_research"]
