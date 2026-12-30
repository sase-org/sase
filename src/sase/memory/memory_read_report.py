"""Markdown reports for modern audited memory-read selector batches.

Frontend-agnostic on purpose: ACE hint selection materializes these reports,
and any other surface can reuse the same builder. It also exposes the
requested-file expansion for batch reads.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import re
import shlex
from pathlib import Path

from sase.core.paths import ensure_sase_directory, sase_subdir
from sase.core.time import format_local
from sase.memory.atomic_write import write_bytes_atomically
from sase.memory.read_log import (
    HOME_MEMORY_OWNER,
    MemoryReadError,
    MemoryReadEvent,
    is_foreign_memory_read,
    memory_read_event_targets,
    memory_read_owner,
)
from sase.memory.selector import (
    ResolvedMemorySelectorBatch,
    resolve_memory_selector_batch,
)
from sase.memory.selector_models import WebSelector, classify_selector
from sase.memory.selector_render import (
    memory_selector_batch_file_paths,
    memory_selector_batch_markdown,
)
from sase.project_display_names import project_display_name_for

_REPORT_SUBDIR = "memory_read_reports"
_REPORT_KEEP_COUNT = 50


@dataclass(frozen=True)
class MemoryReadReportSpec:
    """Deferred report write request for one modern memory read."""

    event: MemoryReadEvent
    agent_label: str | None
    report_path: str


def memory_read_report_path(event: MemoryReadEvent) -> str:
    """Return the deterministic report path for ``event`` without writing."""
    selector = _report_slug_seed(event)
    slug = _safe_filename(selector)
    hhmmss = format_local(event.timestamp, "%H%M%S", default="unknown")
    digest = hashlib.sha256(event.id.encode("utf-8")).hexdigest()[:8]
    return str(sase_subdir(_REPORT_SUBDIR) / f"{slug}-{hhmmss}-{digest}.md")


def _build_memory_read_report(spec: MemoryReadReportSpec) -> str:
    """Render one memory-read report as Markdown.

    Resolution failures degrade to recorded metadata plus a short note. The
    report is intentionally non-auditing: it resolves the equivalent
    ``memory show`` view and never appends a memory-read event.
    """
    event = spec.event
    selectors = _event_selectors(event)
    output: str | None = None
    failure_note: str | None = None
    try:
        view = _resolve_report_view(event, selectors)
        output = memory_selector_batch_markdown(view).rstrip()
    except (MemoryReadError, OSError, UnicodeError, RuntimeError, ValueError) as exc:
        failure_note = f"Could not re-resolve the memory selector batch: {exc}"

    lines: list[str] = [
        f"# Memory read: {_title_selectors(selectors)}",
        "",
        "```",
        _reproduced_command(event, selectors),
        "```",
        "",
        "## Recorded",
        "",
        *_metadata_lines(spec, selectors=selectors),
        "",
        *_versions_read_lines(event),
    ]
    if failure_note is not None:
        lines.extend(
            [
                "## Note",
                "",
                failure_note,
                "",
                f"Recorded selectors: {_title_selectors(selectors)}",
                "",
            ]
        )
        return _join_markdown(lines)

    lines.extend(
        [
            "## Output",
            "",
            output or "",
            "",
        ]
    )
    return _join_markdown(lines)


def memory_read_file_paths(event: MemoryReadEvent) -> tuple[str, ...]:
    """Return absolute paths of the memory files *event* requested, in read order."""
    selectors = _event_selectors(event)
    if not selectors:
        return ()
    try:
        view = _resolve_report_view(event, selectors)
    except (MemoryReadError, OSError, UnicodeError, RuntimeError, ValueError):
        return ()
    return tuple(str(path) for path in memory_selector_batch_file_paths(view))


def write_memory_read_report(spec: MemoryReadReportSpec) -> str | None:
    """Write a memory-read report atomically and return its path."""
    try:
        report_dir = Path(ensure_sase_directory(_REPORT_SUBDIR))
        report_path = Path(spec.report_path)
        content = _build_memory_read_report(spec)
        write_bytes_atomically(
            report_path,
            content.encode("utf-8"),
            overwrite=True,
        )
        _prune_reports(report_dir)
        return str(report_path)
    except OSError:
        return None


def _resolve_report_view(
    event: MemoryReadEvent,
    selectors: tuple[str, ...],
) -> ResolvedMemorySelectorBatch:
    event_cwd = Path(event.cwd).expanduser() if event.cwd else None
    home_root = Path.home()
    if is_foreign_memory_read(event):
        return _resolve_foreign_view(event, selectors, home_root=home_root)
    if _requests_home_memory(event, all_targets=True):
        return resolve_memory_selector_batch(
            list(selectors),
            depth=event.depth,
            project_root=home_root,
            home_root=home_root,
        )
    try:
        return resolve_memory_selector_batch(
            list(selectors),
            depth=event.depth,
            project_ref=event.project or None,
            project_root=event_cwd,
            home_root=home_root,
            allow_core=True,
        )
    except MemoryReadError:
        if event_cwd is None:
            raise
        return resolve_memory_selector_batch(
            list(selectors),
            depth=event.depth,
            project_ref=None,
            project_root=event_cwd,
            home_root=home_root,
            allow_core=True,
        )


def _resolve_foreign_view(
    event: MemoryReadEvent,
    selectors: tuple[str, ...],
    *,
    home_root: Path,
) -> ResolvedMemorySelectorBatch:
    """Resolve another project's memory from its own checkouts only.

    The checkout that was read comes first. Once it is gone, the project's
    registered checkout stands in. The reader's directory never does, because
    it can hold a note of the same name.
    """
    from sase.memory.read_target import MemoryReadTarget, MemoryTargetKind

    target_key = event.target_project or ""
    display_name = project_display_name_for(target_key) if target_key else ""
    raw_kind = event.target_kind
    kind: MemoryTargetKind = (
        "linked"
        if raw_kind == "linked"
        else "external"
        if raw_kind == "external"
        else "project"
    )
    root = Path(event.target_root).expanduser() if event.target_root else None
    if root is not None and root.is_dir():
        target = MemoryReadTarget(
            key=target_key,
            display_name=display_name or root.name,
            kind=kind,
            checkout=root,
            command_ref=display_name or target_key or None,
        )
        try:
            return resolve_memory_selector_batch(
                list(selectors),
                depth=event.depth,
                home_root=home_root,
                target=target,
            )
        except MemoryReadError:
            pass
    return resolve_memory_selector_batch(
        list(selectors),
        depth=event.depth,
        project_ref=event.target_project,
        home_root=home_root,
        allow_core=True,
    )


def _requests_home_memory(event: MemoryReadEvent, *, all_targets: bool) -> bool:
    """Return whether any, or all, of the requested files are home memory."""
    owned = [
        memory_read_owner(event, target) == HOME_MEMORY_OWNER
        for target in memory_read_event_targets(event)
        if event.scope_origin
    ]
    return bool(owned) and (all(owned) if all_targets else any(owned))


def _event_selectors(event: MemoryReadEvent) -> tuple[str, ...]:
    if event.selectors:
        return event.selectors
    if event.canonical_path:
        return (event.canonical_path,)
    return ()


def _metadata_lines(
    spec: MemoryReadReportSpec,
    *,
    selectors: tuple[str, ...],
) -> list[str]:
    event = spec.event
    agent = event.agent_name
    if spec.agent_label:
        agent = f"{agent} ({spec.agent_label})"
    depth = "unlimited" if event.depth is None else str(event.depth)
    resolved = ", ".join(event.resolved_targets) if event.resolved_targets else "(none)"
    included = ", ".join(event.included_targets) if event.included_targets else "(none)"
    scope_origin = (
        ", ".join(f"{target}={scope}" for target, scope in event.scope_origin)
        if event.scope_origin
        else "(none)"
    )
    return [
        f"- **Time**: {format_local(event.timestamp)}",
        f"- **Agent**: {agent}",
        f"- **Project**: {event.project or '(unresolved)'}",
        *_target_lines(event),
        f"- **CWD**: {event.cwd or '(none recorded)'}",
        f"- **Reason**: {event.reason}",
        f"- **Kind**: {event.kind}",
        f"- **Selectors**: {_title_selectors(selectors)}",
        f"- **Resolved targets**: {resolved}",
        f"- **Included targets**: {included}",
        f"- **Depth limit**: {depth}",
        f"- **Scope origin**: {scope_origin}",
        f"- **Definition bytes**: {event.byte_count}",
        f"- **Frontmatter stripped**: {event.frontmatter_stripped}",
    ]


def _target_lines(event: MemoryReadEvent) -> list[str]:
    """Name the owner of the memory when it is not the reader's project."""
    if event.target_project is None:
        return []
    kind = f" ({event.target_kind})" if event.target_kind else ""
    lines = [f"- **Memory of**: {project_display_name_for(event.target_project)}{kind}"]
    if event.target_root:
        lines.append(f"- **Read from checkout**: {event.target_root}")
    return lines


def _versions_read_lines(event: MemoryReadEvent) -> list[str]:
    """Render the per-target versions the agent read (agents-bridge).

    Lists each target's blob OID short form so a batch read names the
    exact version read per file. Reads that predate blob capture list
    no versions.
    """
    pairs = _read_blob_pairs(event)
    if not pairs:
        return []
    lines = ["## Versions read", ""]
    for target, oid in pairs:
        if oid:
            lines.append(f"- **{target}**: `blob:{oid[:12]}`")
        else:
            lines.append(f"- **{target}**: (version not recorded)")
    lines.append("")
    return lines


def _read_blob_pairs(event: MemoryReadEvent) -> list[tuple[str, str | None]]:
    """Return ``(target, blob_oid)`` pairs in read order for *event*."""
    if event.included_blob_oids:
        pairs: list[tuple[str, str | None]] = []
        for entry in event.included_blob_oids:
            try:
                target, oid = entry
            except (TypeError, ValueError):
                continue
            pairs.append((str(target), str(oid) if oid else None))
        if pairs:
            return pairs
    selectors = _event_selectors(event)
    targets = list(selectors) or (
        [event.canonical_path] if event.canonical_path else []
    )
    single_oid: str | None = (
        event.blob_oid if isinstance(event.blob_oid, str) and event.blob_oid else None
    )
    return [(str(target), single_oid) for target in targets if str(target)]


def _reproduced_command(event: MemoryReadEvent, selectors: tuple[str, ...]) -> str:
    parts = ["sase", "memory", "show"]
    if event.target_project is not None:
        parts.extend(["-p", project_display_name_for(event.target_project)])
    elif event.project and not _requests_home_memory(event, all_targets=False):
        parts.extend(["-p", event.project])
    parts.extend(selectors)
    if _has_bare_web_selector(selectors):
        parts.append("-a")
    if event.depth is not None:
        parts.extend(["-d", str(event.depth)])
    parts.extend(["--format", "markdown"])
    return " ".join(shlex.quote(part) for part in parts)


def _has_bare_web_selector(selectors: tuple[str, ...]) -> bool:
    """Return whether any selector is a bare web name needing ``-a`` to replay."""
    for raw in selectors:
        try:
            classified = classify_selector(raw)
        except MemoryReadError:
            continue
        if isinstance(classified, WebSelector):
            return True
    return False


def _title_selectors(selectors: tuple[str, ...]) -> str:
    return ", ".join(selectors) if selectors else "(no selectors)"


def _report_slug_seed(event: MemoryReadEvent) -> str:
    selectors = _event_selectors(event)
    if selectors:
        return selectors[0]
    return event.kind or "memory"


def _join_markdown(lines: list[str]) -> str:
    return "\n".join(lines).rstrip() + "\n"


def _prune_reports(report_dir: Path) -> None:
    reports = sorted(
        report_dir.glob("*.md"),
        key=lambda path: (_mtime_ns(path), path.name),
        reverse=True,
    )
    for path in reports[_REPORT_KEEP_COUNT:]:
        try:
            path.unlink()
        except OSError:
            pass


def _mtime_ns(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def _safe_filename(value: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", value.strip().lower()).strip("-._")
    return safe or "memory"


__all__ = [
    "MemoryReadReportSpec",
    "memory_read_file_paths",
    "memory_read_report_path",
    "write_memory_read_report",
]
