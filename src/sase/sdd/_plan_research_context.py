"""The proposing turn: its workspace, audited reads, and same-turn files."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any


def research_workspace_root() -> Path:
    """Return the primary workspace root for repo-relative research paths."""
    from sase.env_contracts import provider_project_dir_from_env

    try:
        project_dir = provider_project_dir_from_env()
    except Exception:  # noqa: BLE001 - fall back to the process directory.
        project_dir = None
    if project_dir:
        return Path(project_dir)
    return Path.cwd()


def agent_turn_context(artifacts_dir: str) -> tuple[bool, str | None]:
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


def chain_read_events(artifacts_dir: str) -> tuple[Any, ...]:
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


def was_read_in_chain(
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
            and read_by_session(event, artifacts_dir, agent_name)
        ):
            return True
    return False


def read_by_session(event: Any, artifacts_dir: str, agent_name: str | None) -> bool:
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


def explicit_snapshot_paths(artifacts_dir: str) -> set[str]:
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


def is_same_turn_created(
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
