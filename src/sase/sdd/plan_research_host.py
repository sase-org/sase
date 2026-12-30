"""Layer-2 host checks for plan ``research:`` locators.

Layer-1 (``sase-core``) validates ``research:`` syntax offline: scalar or
1-5 unique strings, no placeholders, no absolute/unsafe paths, and only
non-plan artifact kinds. This module resolves each locator against the
host — the filesystem, the artifact index, and the proposing agent's
own audit trail — and runs only in authoring (``sase plan propose``, and
``sase plan validate`` in an agent session for tales and epics), never in
CI ``mode="archived"`` validation.

Tales and epics may name research written during the same effort:

- ``research-missing`` (error): no such report in this project.
- ``research-private`` (error): a private report in a public plans repo. The
  message never repeats the report's name.
- ``research-unread`` (warning, agent turns only): the session has no audited
  read of the report.
- ``research-unchecked`` (warning): SASE could not look for the report, or
  could not verify who can see it.

Legends follow ``decisions:research_enforcement = strict``:

- ``legend-research-self-created`` (error): the research file was created
  or modified in the planning turn. Legend plans require pre-existing
  research.
- ``legend-research-unread`` (error, agent turns only): no audited
  ``sase artifact read`` of the artifact-ref entry exists in the
  session/handoff chain. Direct human CLI runs skip this check.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from functools import cached_property
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from sase.sdd.plan_validate import (
    PlanDiagnostic,
    PlanDiagnosticSeverity,
    PlanValidationResult,
)

if TYPE_CHECKING:
    from sase.sdd._store_types import SddStore

#: Resolution statuses that prove a reference points at a real document.
_READABLE_STATUSES = frozenset({"exact", "drifted", "vcs_backed"})

_SELF_CREATED_CODE = "legend-research-self-created"
_SELF_CREATED_MESSAGE = (
    "Legend plans require pre-existing research; do not create or modify "
    "the research artifact in the planning turn"
)
_MISSING_CODE = "research-missing"
_PRIVATE_CODE = "research-private"
_UNCHECKED_CODE = "research-unchecked"
_UNREAD_CODE = "legend-research-unread"
_UNREAD_MESSAGE = (
    'Read the research artifact with `sase artifact read <ref> "<reason>"` '
    "before proposing a legend"
)


@dataclass(frozen=True)
class UnnamedReports:
    """Reports missing from a plan's ``research:``, by where they turned up."""

    read: tuple[str, ...] = ()
    named_in_body: tuple[str, ...] = ()


def validate_plan_research(
    content: str,
    validation: PlanValidationResult,
    artifacts_dir: str,
) -> list[PlanDiagnostic]:
    """Run Layer-2 ``research:`` host checks for one validated plan.

    Returns extra diagnostics; an empty list means nothing to report. Never
    raises. An unexpected host failure is an error on a legend, whose checks
    fail closed, and a warning on a tale or epic.
    """
    plan = validation.plan
    if plan is None:
        return []
    entries = tuple(plan.research)
    if not entries:
        return []
    if plan.tier != "legend":
        try:
            return _check_named_reports(content, entries, artifacts_dir)
        except Exception as exc:  # noqa: BLE001 - a host fault is not the plan's.
            return [
                PlanDiagnostic(
                    severity=PlanDiagnosticSeverity.WARNING,
                    code=_UNCHECKED_CODE,
                    field_path="research",
                    # Name the fault only by type: its text may name a report.
                    message=(
                        "SASE could not check this plan's research "
                        f"({type(exc).__name__})"
                    ),
                    line=_research_key_line(content),
                )
            ]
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


def unnamed_reports(content: str, artifacts_dir: str) -> UnnamedReports:
    """Return the reports a planner may have relied on but left unnamed.

    Empty when the plan has a ``research:`` field. A report is skipped when
    naming it would be refused or would repeat an authored link.
    """
    from sase.artifact_ref_operations import scan_artifact_ref_document
    from sase.sdd.frontmatter import frontmatter_span
    from sase.sdd.plan_tiers import parse_plan_frontmatter

    frontmatter, error = parse_plan_frontmatter(content)
    in_agent, agent_name = _agent_turn_context(artifacts_dir)
    if error is not None or "research" in frontmatter or not in_agent:
        return UnnamedReports()
    links = frontmatter.get("links")
    linked = {
        link.get("ref")
        for link in (links if isinstance(links, list) else ())
        if isinstance(link, dict)
    }
    workspace_root = _workspace_root()
    sources = _ReportSources(workspace_root)

    def usable(refs: Iterable[str | None]) -> tuple[str, ...]:
        """Keep each report of this project that the plan may name, once."""
        kept: dict[str, None] = {}
        for ref in dict.fromkeys(refs):
            if ref is None or not ref.startswith("research:") or ref in linked:
                continue
            found = _find_report(ref, workspace_root)
            if found.status == "found" and (
                sources.visible_in_plans(ref, found.role) is not False
            ):
                kept[found.canonical or ref] = None
        return tuple(ref for ref in kept if ref not in linked)

    read = usable(
        event.ref
        for event in _chain_read_events(artifacts_dir)
        if _read_by_session(event, artifacts_dir, agent_name)
    )
    end = frontmatter_span(content)
    body = content if end is None else content[end:]
    scan = scan_artifact_ref_document(body, known_kinds=("research",))
    named = usable(link.artifact_reference for link in scan.links)
    return UnnamedReports(read, tuple(ref for ref in named if ref not in read))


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


def _check_named_reports(
    content: str,
    entries: tuple[str, ...],
    artifacts_dir: str,
) -> list[PlanDiagnostic]:
    """Check the reports a tale or epic names."""
    lines = _research_item_lines(content, len(entries))
    workspace_root = _workspace_root()
    in_agent, agent_name = _agent_turn_context(artifacts_dir)
    read_events = _chain_read_events(artifacts_dir) if in_agent else ()
    explicit_paths = _explicit_snapshot_paths(artifacts_dir)
    sources = _ReportSources(workspace_root)

    def was_seen(entry: str, found: _FoundReport) -> bool:
        """Whether the session read the report, or wrote it."""
        if not in_agent or not found.is_ref:
            return True
        return _was_read_in_chain(
            entry, found.canonical, read_events, artifacts_dir, agent_name
        ) or (
            found.path is not None
            and _is_same_turn_created(found.path, explicit_paths, new_directories=True)
        )

    diagnostics: list[PlanDiagnostic] = []
    for index, entry in enumerate(entries):
        name = f"research[{index}]"
        found = _find_report(entry, workspace_root)
        visible = sources.visible_in_plans(entry, found.role)
        problems: list[tuple[PlanDiagnosticSeverity, str, str]] = []
        if visible is None:
            problems.append(
                (
                    PlanDiagnosticSeverity.WARNING,
                    _UNCHECKED_CODE,
                    f"SASE could not verify who can see {name}. Keep the entry only "
                    "if everyone who can read this plan may know the report exists",
                )
            )
        if visible is False:
            # Report nothing else here: other messages repeat the report's name.
            problems.append(
                (
                    PlanDiagnosticSeverity.ERROR,
                    _PRIVATE_CODE,
                    f"{name} is a private report, and this project's plans "
                    "repository is public. Remove the entry, and don't name the "
                    "report anywhere else in the plan",
                )
            )
        elif found.status == "unchecked":
            problems.append(
                (
                    PlanDiagnosticSeverity.WARNING,
                    _UNCHECKED_CODE,
                    f"SASE could not check that {name} exists: {found.detail}",
                )
            )
        elif found.status == "missing":
            problems.append(
                (
                    PlanDiagnosticSeverity.ERROR,
                    _MISSING_CODE,
                    f"{name} {entry!r} "
                    + _missing_report_fix(entry, found.canonical, read_events),
                )
            )
        elif not was_seen(entry, found):
            problems.append(
                (
                    PlanDiagnosticSeverity.WARNING,
                    "research-unread",
                    f"this session never read {name}. Read it before relying on it: "
                    f'`sase artifact read {found.canonical or entry} "<why>"`',
                )
            )
        diagnostics.extend(
            PlanDiagnostic(severity, code, name, message, lines[index])
            for severity, code, message in problems
        )
    return diagnostics


@dataclass(frozen=True)
class _FoundReport:
    """Where one entry of a tale or epic points."""

    status: Literal["found", "missing", "unchecked"]
    is_ref: bool = False
    path: Path | None = None
    canonical: str | None = None
    role: str | None = None
    detail: str | None = None


def _find_report(entry: str, workspace_root: Path) -> _FoundReport:
    """Look up one entry the way ``sase artifact read`` does."""
    if ":" not in entry:
        file = (workspace_root / entry).resolve(strict=False)
        inside = file.is_relative_to(workspace_root.resolve(strict=False))
        return _FoundReport("found" if inside and file.is_file() else "missing")

    from sase.artifact_cli.references import resolve_cli_document
    from sase.sdd.artifact_link_store import resolve_artifact_link_project_key

    kind = entry.split(":", 1)[0]
    try:
        result = resolve_cli_document(entry)
    except Exception as exc:  # noqa: BLE001 - one lookup must not hide the others.
        return _FoundReport("unchecked", is_ref=True, role=kind, detail=str(exc))
    context = getattr(result, "context", None)
    policy = None if context is None else context.document_expansion_for(kind)
    resolved_path = result.resolution.resolved_path
    path = None if resolved_path is None else Path(resolved_path)
    status: Literal["found", "missing", "unchecked"] = "missing"
    detail = None
    if result.resolution.status in _READABLE_STATUSES:
        status = "found" if path is None or path.is_file() else "missing"
    elif fallback_error := getattr(result, "fallback_error", None):
        status, detail = "unchecked", fallback_error
    elif resolve_artifact_link_project_key() is None:
        status, detail = "unchecked", "this directory belongs to no SASE project"
    return _FoundReport(
        status,
        is_ref=True,
        path=path,
        canonical=result.canonical_reference,
        role=kind if policy is None else policy.role,
        detail=detail,
    )


def _missing_report_fix(
    entry: str, canonical: str | None, read_events: tuple[Any, ...]
) -> str:
    """Say what to do about a report this project doesn't have."""
    reference = canonical or entry
    owner = next(
        (
            event.target_project
            for event in reversed(read_events)
            if getattr(event, "target_project", None)
            and getattr(event, "ref", None) in {entry, reference}
        ),
        None,
    )
    if owner is not None:
        from sase.project_display_names import project_display_name_for

        project = project_display_name_for(owner)
        return (
            f"belongs to project {project}, and `research` can name only this "
            "project's reports. Remove the entry and name the report in the plan "
            f'body with `sase artifact read -p {project} {reference} "<why>"`'
        )
    fix = "does not exist in this project. Correct the path or remove the entry"
    if ":" not in entry:
        return fix
    return (
        f"{fix}. If the report belongs to another project, name it in the plan "
        f'body instead, with `sase artifact read -p <project> {reference} "<why>"`'
    )


class _ReportSources:
    """Answer whether the plans repository may name reports, per source."""

    def __init__(self, workspace_root: Path) -> None:
        self._workspace_root = workspace_root
        self._answers: dict[str | None, bool | None] = {}

    @cached_property
    def _store(self) -> SddStore | None:
        from sase.sdd.plan_refs import workspace_context_for_plan_resolution
        from sase.sdd.store import resolve_sdd_store

        try:
            return resolve_sdd_store(*workspace_context_for_plan_resolution(Path.cwd()))
        except Exception:  # noqa: BLE001 - an unreadable store proves nothing.
            return None

    def visible_in_plans(self, entry: str, role: str | None) -> bool | None:
        """Return ``False`` for a private report in a public plans repository."""
        from sase.sdd.repo_visibility import source_visible_from

        store = self._store
        if store is None:
            return None
        plans_url = store.remote_url_for_kind("plans")
        if not plans_url:
            # With no plans remote, the plan is published nowhere.
            return None if "plans" in store.unresolved_sidecars else True
        if ":" in entry:
            source_url = store.remote_url_for_kind(role) if role else None
        else:
            from sase.bead.attachments.provenance import checkout_origin_url

            source_url = checkout_origin_url(self._workspace_root)
        if source_url not in self._answers:
            self._answers[source_url] = source_visible_from(source_url, plans_url)
        return self._answers[source_url]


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
    if result.resolution.status not in _READABLE_STATUSES:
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


def _is_same_turn_created(
    path: Path, explicit_paths: set[str], *, new_directories: bool = False
) -> bool:
    """Return whether *path* was created or modified in the planning turn.

    A dirty (modified or untracked) git working-tree entry counts as
    same-turn work, as does a ``file:explicit:`` snapshot stored by the
    proposing agent's own run. Unresolvable git context fails open here:
    without a repository there is nothing to compare against.

    Git lists a new directory instead of the files in it. With
    *new_directories*, a file in one counts too.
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
    if relative.as_posix() in set(dirty):
        return True
    return new_directories and any(
        f"{parent.as_posix()}/" in dirty for parent in relative.parents
    )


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
        ref = getattr(event, "ref", None)
        if (
            isinstance(ref, str)
            and ref.strip() in wanted
            and _read_by_session(event, artifacts_dir, agent_name)
        ):
            return True
    return False


def _read_by_session(event: Any, artifacts_dir: str, agent_name: str | None) -> bool:
    """Return whether the session made this read, in its own project."""
    if getattr(event, "target_project", None) is not None:
        return False
    if getattr(event, "artifacts_dir", None) == artifacts_dir:
        return True
    if agent_name is None:
        return False
    event_agent = str(getattr(event, "agent_name", "") or "")
    return event_agent == agent_name or _same_session(event_agent, agent_name)


def _same_session(event_agent: str, agent_name: str) -> bool:
    """Return whether two agent names belong to one session chain."""
    try:
        from sase.plan_chain import agent_session_base
    except Exception:  # noqa: BLE001 - fall back to exact matching.
        return False
    try:
        # A name outside any session chain has no base, and stands for itself.
        return bool(event_agent) and (
            agent_session_base(event_agent) or event_agent
        ) == (agent_session_base(agent_name) or agent_name)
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
        return [None] * count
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
    item_indent: int | None = None
    for offset in range(key_index + 1, len(raw_lines)):
        if len(lines) >= count:
            break
        text = raw_lines[offset].strip()
        if not text:
            continue
        indent = len(raw_lines[offset]) - len(raw_lines[offset].lstrip())
        is_item = text == "-" or text.startswith("- ")
        if is_item and item_indent in (None, indent):
            item_indent = indent
            lines.append(offset + 2)
        elif indent == 0:
            break
    while len(lines) < count:
        lines.append(key_line)
    return lines


__all__ = ["UnnamedReports", "unnamed_reports", "validate_plan_research"]
