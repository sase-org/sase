"""Event construction, persistence, and summaries for memory read logs."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict
from datetime import UTC, datetime
import fcntl
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

from sase.agent.identity import AgentIdentity
from sase.agent.identity import require_agent_identity as _require_agent_identity
from sase.core.paths import sase_project_dir
from sase.core.rust import require_rust_binding
from sase.main.init_memory.config import project_memory_name
from sase.memory._read_log_models import (
    READ_LOG_SCHEMA_VERSION,
    MemoryReadAgentSummary,
    MemoryReadContent,
    MemoryReadError,
    MemoryReadEvent,
    MemoryReadKind,
)
from sase.memory.locks import locked_file
from sase.project_aliases import resolve_project_alias_ref

#: Owner of home memory, which belongs to no project.
HOME_MEMORY_OWNER = "home"


def require_agent_identity(env: Mapping[str, str] | None = None) -> AgentIdentity:
    """Return the current agent identity or raise a clear auditability error."""
    return _require_agent_identity(env, purpose="memory reads")


def normalize_read_reason(reason: str) -> str:
    """Normalize and validate a read reason for audit logging."""
    normalized = reason.strip()
    if not normalized:
        raise MemoryReadError("memory read reason must not be empty")
    return normalized


def build_memory_read_event(
    content: MemoryReadContent,
    *,
    reason: str,
    agent: AgentIdentity,
    project: str | None = None,
    cwd: Path | None = None,
    now: datetime | None = None,
    read_id: str | None = None,
    blob_oid: str | None = None,
    scope_origin: Mapping[str, str] | Sequence[tuple[str, str]] = (),
    target_project: str | None = None,
    target_kind: str | None = None,
    target_root: str | None = None,
) -> MemoryReadEvent:
    """Build a structured log event for a validated memory read."""
    cwd_path = (cwd or Path.cwd()).resolve(strict=False)
    project_name = project or project_memory_name(cwd_path)
    timestamp = _event_timestamp(now or datetime.now(tz=UTC))
    resolved_oid = blob_oid
    if resolved_oid is None:
        try:
            from sase.memory.blob_oid import git_blob_oid

            resolved_oid = git_blob_oid(content.raw_text.encode("utf-8"))
        except Exception:  # noqa: BLE001 - OID capture never blocks a read.
            resolved_oid = None
    return MemoryReadEvent(
        schema_version=READ_LOG_SCHEMA_VERSION,
        id=read_id or uuid4().hex[:12],
        timestamp=timestamp,
        project=project_name,
        cwd=str(cwd_path),
        canonical_path=content.path.canonical_path,
        resolved_path=str(content.path.resolved_path),
        agent_name=agent.name,
        agent_source=agent.source,
        artifacts_dir=agent.artifacts_dir,
        reason=normalize_read_reason(reason),
        byte_count=content.byte_count,
        frontmatter_stripped=content.frontmatter_stripped,
        kind="note",
        selectors=(content.path.canonical_path,),
        resolved_targets=(content.path.canonical_path,),
        scope_origin=_pair_sequence(scope_origin),
        blob_oid=resolved_oid,
        target_project=_optional_target_value(target_project),
        target_kind=_optional_target_value(target_kind),
        target_root=_optional_target_value(target_root),
    )


def build_memory_read_batch_event(
    *,
    kind: MemoryReadKind,
    selectors: Sequence[str],
    resolved_targets: Sequence[str],
    byte_count: int,
    frontmatter_stripped: bool,
    reason: str,
    agent: AgentIdentity,
    included_targets: Sequence[str] = (),
    depth: int | None = None,
    scope_origin: Mapping[str, str] | Sequence[tuple[str, str]] = (),
    project: str | None = None,
    cwd: Path | None = None,
    now: datetime | None = None,
    read_id: str | None = None,
    resolved_path: str = "",
    blob_oid: str | None = None,
    included_blob_oids: Mapping[str, str] | Sequence[tuple[str, str]] = (),
    target_project: str | None = None,
    target_kind: str | None = None,
    target_root: str | None = None,
) -> MemoryReadEvent:
    """Build a structured log event for a resolved selector batch.

    Used for any read that is not a single note: a bare web, a strand
    selector, an ``AGENTS.md`` view, or a batch mixing more than one selector.
    ``canonical_path`` falls back to the first resolved target for pre-web
    consumers; ``resolved_path`` defaults to empty for multi-file batches.
    """
    cwd_path = (cwd or Path.cwd()).resolve(strict=False)
    project_name = project or project_memory_name(cwd_path)
    timestamp = _event_timestamp(now or datetime.now(tz=UTC))
    resolved_list = tuple(resolved_targets)
    primary = resolved_list[0] if resolved_list else ""
    return MemoryReadEvent(
        schema_version=READ_LOG_SCHEMA_VERSION,
        id=read_id or uuid4().hex[:12],
        timestamp=timestamp,
        project=project_name,
        cwd=str(cwd_path),
        canonical_path=primary,
        resolved_path=resolved_path,
        agent_name=agent.name,
        agent_source=agent.source,
        artifacts_dir=agent.artifacts_dir,
        reason=normalize_read_reason(reason),
        byte_count=byte_count,
        frontmatter_stripped=frontmatter_stripped,
        kind=kind,
        selectors=tuple(selectors),
        resolved_targets=resolved_list,
        included_targets=tuple(included_targets),
        depth=depth,
        scope_origin=_pair_sequence(scope_origin),
        blob_oid=blob_oid,
        included_blob_oids=_pair_sequence(included_blob_oids),
        target_project=_optional_target_value(target_project),
        target_kind=_optional_target_value(target_kind),
        target_root=_optional_target_value(target_root),
    )


def resolve_memory_reader(
    cwd: Path, *, artifacts_dir: str | None = None
) -> tuple[str | None, str | None]:
    """Return ``(reader_key, project_name)`` for the reading process.

    An agent run keeps its launch project key wherever it changes directory
    to. Outside an agent run, a registered project checkout or the home
    directory selects its own key; any other directory returns ``(None, None)``
    so callers fall back to the directory's memory name.
    """
    from sase.agent.launch_project import (
        bound_launch_project_key,
        resolve_launch_project_key,
        run_artifacts_root,
    )

    artifacts_root = Path(artifacts_dir) if artifacts_dir else run_artifacts_root()
    key = bound_launch_project_key(artifacts_root)
    if key is None:
        key = resolve_launch_project_key(cwd)
    if key is None and _is_home_content_root(cwd):
        key = HOME_MEMORY_OWNER
    if key is None:
        return None, None
    if key == HOME_MEMORY_OWNER:
        return HOME_MEMORY_OWNER, HOME_MEMORY_OWNER
    return key, _registered_display_name(key)


def _pair_sequence(
    pairs: Mapping[str, str] | Sequence[tuple[str, str]],
) -> tuple[tuple[str, str], ...]:
    if isinstance(pairs, Mapping):
        return tuple(pairs.items())
    return tuple(pairs)


def _optional_target_value(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _is_home_content_root(path: Path) -> bool:
    """Return whether *path* is the user's home or chezmoi home root."""
    from sase.config import CHEZMOI_HOME, get_use_chezmoi

    resolved = path.expanduser().resolve(strict=False)
    if resolved == Path.home().expanduser().resolve(strict=False):
        return True
    return bool(
        get_use_chezmoi()
        and resolved == Path(CHEZMOI_HOME).expanduser().resolve(strict=False)
    )


def _registered_display_name(project_key: str) -> str:
    """Return *project_key*'s display name, falling back to *project_key*."""
    from sase.core.project_lifecycle_wire import effective_project_name
    from sase.project_aliases import registered_project_records

    for record in registered_project_records():
        if record.project_name == project_key:
            return effective_project_name(record)
    return project_key


def _event_project_matches_key(project: str, key: str) -> bool:
    if not project or project == key:
        return True
    return project == _registered_display_name(key)


def _event_log_path(event: MemoryReadEvent) -> Path:
    """Choose the log file for *event* from the reader's launch project key."""
    from sase.agent.launch_project import (
        bound_launch_project_key,
        resolve_launch_project_key,
        run_artifacts_root,
    )

    artifacts_root = (
        Path(event.artifacts_dir) if event.artifacts_dir else run_artifacts_root()
    )
    bound_key = bound_launch_project_key(artifacts_root)
    if bound_key is not None:
        return sase_project_dir(bound_key, "memory_reads.jsonl")
    if event.cwd:
        cwd = Path(event.cwd).expanduser().resolve(strict=False)
        cwd_key = resolve_launch_project_key(cwd)
        if cwd_key is not None and _event_project_matches_key(event.project, cwd_key):
            return sase_project_dir(cwd_key, "memory_reads.jsonl")
        if _is_home_content_root(cwd) and (
            not event.project or event.project == HOME_MEMORY_OWNER
        ):
            return sase_project_dir(HOME_MEMORY_OWNER, "memory_reads.jsonl")
    return memory_read_log_path(event.project)


def memory_read_log_path(
    project: str | None = None, *, cwd: Path | None = None
) -> Path:
    """Return the project-scoped memory-read JSONL path under ``~/.sase``."""
    project_name = resolve_project_alias_ref(
        project or project_memory_name(cwd or Path.cwd())
    )
    return sase_project_dir(project_name, "memory_reads.jsonl")


def memory_read_event_row(event: MemoryReadEvent) -> dict[str, Any]:
    """Return the JSON row for *event*, without unset target fields."""
    row = asdict(event)
    for field in _TARGET_FIELDS:
        if row[field] is None:
            del row[field]
    return row


def append_memory_read_event(
    event: MemoryReadEvent,
    *,
    log_path: Path | None = None,
) -> None:
    """Append one memory-read event under an exclusive file lock."""
    path = log_path or _event_log_path(event)
    path.parent.mkdir(parents=True, exist_ok=True)
    with locked_file(path.with_suffix(".lock"), fcntl.LOCK_EX):
        with path.open("a", encoding="utf-8") as output_file:
            json.dump(memory_read_event_row(event), output_file, sort_keys=True)
            output_file.write("\n")
            output_file.flush()


def read_memory_read_events(
    *,
    project: str | None = None,
    log_path: Path | None = None,
) -> tuple[MemoryReadEvent, ...]:
    """Read memory-read events, skipping malformed JSONL rows."""
    path = log_path or memory_read_log_path(project)
    with locked_file(path.with_suffix(".lock"), fcntl.LOCK_SH):
        if not path.exists():
            return ()
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return ()

    events: list[MemoryReadEvent] = []
    for line in lines:
        if not line.strip():
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(data, dict):
            continue
        event = _event_from_mapping(data)
        if event is not None:
            events.append(event)
    return tuple(events)


def memory_read_event_targets(event: MemoryReadEvent) -> tuple[str, ...]:
    """Return the distinct memory files one read event requested, in read order.

    A multi-target batch covers every ``resolved_targets`` entry; any other event
    (single note, single strand, v1 row) is identified by ``canonical_path``.
    Link-expanded ``included_targets`` are context, not requested reads.
    """
    if len(event.resolved_targets) > 1:
        return tuple(dict.fromkeys(t for t in event.resolved_targets if t))
    return (event.canonical_path,) if event.canonical_path else ()


def memory_read_owner(event: MemoryReadEvent, target: str) -> str:
    """Return who owns one *target* of *event*.

    That is the key of the other project, ``home``, or the reader's own
    ``event.project``.
    """
    binding = require_rust_binding("memory_read_owner")
    return str(
        binding(
            event.project,
            event.target_project,
            target,
            [list(pair) for pair in event.scope_origin],
        )
    )


def is_foreign_memory_read(event: MemoryReadEvent) -> bool:
    """Return whether *event* read another project's memory.

    Home memory belongs to no project, so reading it is not foreign.
    """
    return event.target_project is not None


def summarize_memory_reads_by_agent(
    events: Iterable[MemoryReadEvent],
) -> tuple[MemoryReadAgentSummary, ...]:
    """Aggregate read counts and latest-read context by agent name."""
    grouped: dict[str, list[MemoryReadEvent]] = {}
    for event in events:
        grouped.setdefault(event.agent_name, []).append(event)

    summaries = [
        MemoryReadAgentSummary(
            agent_name=agent_name,
            read_count=len(agent_events),
            distinct_path_count=len(
                {
                    target
                    for event in agent_events
                    for target in memory_read_event_targets(event)
                }
            ),
            last_read_at=_latest_event(agent_events).timestamp,
            last_path=_latest_event(agent_events).canonical_path,
            last_reason=_latest_event(agent_events).reason,
        )
        for agent_name, agent_events in grouped.items()
    ]
    return tuple(sorted(summaries, key=lambda summary: summary.agent_name))


def _event_timestamp(now: datetime) -> str:
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    return now.astimezone(UTC).isoformat()


_VALID_SCHEMA_VERSIONS = frozenset({1, 2, 3})
_VALID_KINDS = frozenset({"note", "web", "strand"})
_TARGET_FIELDS = ("target_project", "target_kind", "target_root")


def _event_from_mapping(data: Mapping[str, Any]) -> MemoryReadEvent | None:
    """Parse one JSONL row, accepting the v1, v2, and v3 event shapes.

    v1 rows (pre-web, ``schema_version: 1``) never had ``kind``/
    ``selectors``/etc.; they are upgraded in place to the note-only defaults
    so every reader can treat the log as one uniform sequence. v3 adds
    ``blob_oid``/``included_blob_oids``; missing fields tolerate older rows.
    """
    schema_version = data.get("schema_version")
    if schema_version not in _VALID_SCHEMA_VERSIONS:
        return None
    required_strings = (
        "id",
        "timestamp",
        "project",
        "cwd",
        "canonical_path",
        "resolved_path",
        "agent_name",
        "agent_source",
        "reason",
    )
    for key in required_strings:
        if not isinstance(data.get(key), str):
            return None
    if not isinstance(data.get("byte_count"), int):
        return None
    if not isinstance(data.get("frontmatter_stripped"), bool):
        return None
    artifacts_dir = data.get("artifacts_dir")
    if artifacts_dir is not None and not isinstance(artifacts_dir, str):
        return None

    kind = data.get("kind", "note")
    if kind not in _VALID_KINDS:
        return None
    canonical_path = data["canonical_path"]
    selectors = _string_tuple(data.get("selectors"), default=(canonical_path,))
    resolved_targets = _string_tuple(
        data.get("resolved_targets"), default=(canonical_path,)
    )
    included_targets = _string_tuple(data.get("included_targets"), default=())
    if selectors is None or resolved_targets is None or included_targets is None:
        return None
    depth = data.get("depth")
    if depth is not None and not isinstance(depth, int):
        return None
    scope_origin = _scope_origin_tuple(data.get("scope_origin"))
    if scope_origin is None:
        return None
    blob_oid = data.get("blob_oid")
    if blob_oid is not None and not isinstance(blob_oid, str):
        return None
    included_blob_oids = _scope_origin_tuple(data.get("included_blob_oids"))
    if included_blob_oids is None:
        return None
    targets: dict[str, str | None] = {}
    for field in _TARGET_FIELDS:
        value = data.get(field)
        if value is not None and not isinstance(value, str):
            return None
        targets[field] = value if value and value.strip() else None

    return MemoryReadEvent(
        schema_version=schema_version,
        id=data["id"],
        timestamp=data["timestamp"],
        project=data["project"],
        cwd=data["cwd"],
        canonical_path=canonical_path,
        resolved_path=data["resolved_path"],
        agent_name=data["agent_name"],
        agent_source=data["agent_source"],
        artifacts_dir=artifacts_dir,
        reason=data["reason"],
        byte_count=data["byte_count"],
        frontmatter_stripped=data["frontmatter_stripped"],
        kind=kind,
        selectors=selectors,
        resolved_targets=resolved_targets,
        included_targets=included_targets,
        depth=depth,
        scope_origin=scope_origin,
        blob_oid=blob_oid,
        included_blob_oids=included_blob_oids,
        **targets,
    )


def _string_tuple(value: Any, *, default: tuple[str, ...]) -> tuple[str, ...] | None:
    if value is None:
        return default
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        return None
    return tuple(value)


def _scope_origin_tuple(value: Any) -> tuple[tuple[str, str], ...] | None:
    if value is None:
        return ()
    if not isinstance(value, list):
        return None
    pairs: list[tuple[str, str]] = []
    for item in value:
        if (
            not isinstance(item, list)
            or len(item) != 2
            or not all(isinstance(part, str) for part in item)
        ):
            return None
        pairs.append((item[0], item[1]))
    return tuple(pairs)


def _latest_event(events: list[MemoryReadEvent]) -> MemoryReadEvent:
    return max(events, key=lambda event: event.timestamp)


__all__ = [
    "HOME_MEMORY_OWNER",
    "append_memory_read_event",
    "build_memory_read_batch_event",
    "build_memory_read_event",
    "is_foreign_memory_read",
    "memory_read_event_row",
    "memory_read_event_targets",
    "memory_read_log_path",
    "memory_read_owner",
    "normalize_read_reason",
    "read_memory_read_events",
    "require_agent_identity",
    "resolve_memory_reader",
    "summarize_memory_reads_by_agent",
]
