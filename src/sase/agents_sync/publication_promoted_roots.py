"""Redirect stubs for promoted session roots' pre-promotion agent pages."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

from sase.agents_sync.rendering_agent_session_page import (
    render_promoted_root_redirect_stub,
)
from sase.agents_sync.rendering_markdown import page_bytes
from sase.agents_sync.v2_models import V2HoodSnapshot, is_session_container
from sase.agents_sync.v2_run_io import run_metadata_from_json

_AGENT_SESSION_ROLE_KEY = "agent_session_role"


def plan_promoted_root_redirects(
    repo_root: Path,
    snapshots: Mapping[tuple[str, str, str], V2HoodSnapshot],
    payload: Mapping[str, bytes],
) -> tuple[dict[str, bytes], tuple[str, ...]]:
    """Plan redirect stubs for session roots missing their pre-promotion page.

    Ownership rules, in priority order:
    1. A run in the payload owns it: skip when ``agents/<g>/README.md`` is
       already in the payload.
    2. No directory, or README-only: when ``agents/<g>/meta.json`` does not
       exist on disk, write the stub.
    3. Ghost of a promoted member: when ``meta.json`` ``source_run_id``
       equals one of the session's member ids, replace the ghost with the
       stub and delete its siblings.
    4. Any other ``meta.json``: never touch it. Unreadable or invalid
       ``meta.json`` fails safe as another run.
    """

    stub_payload: dict[str, bytes] = {}
    deleted: list[str] = []
    root = repo_root.resolve(strict=False)
    for key in sorted(snapshots):
        snapshot = snapshots[key]
        for container in sorted(
            snapshot.containers, key=lambda item: (item.kind, item.global_name)
        ):
            if not is_session_container(container.kind):
                continue
            global_name = container.global_name
            stub_path = f"agents/{global_name}/README.md"
            if stub_path in payload or stub_path in stub_payload:
                continue
            meta_relative = f"agents/{global_name}/meta.json"
            meta_path = _safe_sidecar_path(repo_root, root, meta_relative)
            if meta_path is None:
                continue
            if not meta_path.is_file() or meta_path.is_symlink():
                if _sidecar_dir_is_missing_or_readme_only(repo_root, root, global_name):
                    root_member = _root_member_global(snapshot, container, None)
                    stub_payload[stub_path] = page_bytes(
                        render_promoted_root_redirect_stub(global_name, root_member)
                    )
                continue
            ghost_source_id = _ghost_source_run_id(meta_path)
            if ghost_source_id is None:
                continue
            if ghost_source_id not in set(container.member_source_run_ids):
                continue
            by_id = {run.source_run_id: run for run in snapshot.runs}
            matched = by_id.get(ghost_source_id)
            if matched is not None:
                root_member = matched.global_name
            else:
                root_member = _root_member_global(snapshot, container, ghost_source_id)
            stub_payload[stub_path] = page_bytes(
                render_promoted_root_redirect_stub(global_name, root_member)
            )
            deleted.extend(
                _ghost_sibling_deletions(repo_root, root, global_name, stub_path)
            )
    return stub_payload, tuple(dict.fromkeys(deleted))


def _root_member_global(
    snapshot: V2HoodSnapshot,
    container: object,
    ghost_source_id: str | None,
) -> str | None:
    """Return the first-turn member page to link, if identifiable."""

    from sase.agents_sync.v2_models import V2ContainerRecord

    assert isinstance(container, V2ContainerRecord)
    by_id = {run.source_run_id: run for run in snapshot.runs}
    if ghost_source_id is not None:
        matched = by_id.get(ghost_source_id)
        if matched is not None:
            return matched.global_name
    for source_id in container.member_source_run_ids:
        run = by_id.get(source_id)
        if run is None:
            continue
        metadata = dict(run.metadata)
        if metadata.get(_AGENT_SESSION_ROLE_KEY) == "root":
            return run.global_name
    return None


def _ghost_source_run_id(meta_path: Path) -> str | None:
    """Return the ghost meta.json source_run_id, or None when not a ghost."""

    try:
        raw = meta_path.read_bytes()
    except OSError:
        return None
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    try:
        parsed = run_metadata_from_json(value)
    except Exception:
        return None
    return parsed.source_run_id


def _safe_sidecar_path(repo_root: Path, root: Path, relative: str) -> Path | None:
    """Return the sidecar path when it has no symlink or escaping component."""

    cursor = repo_root
    for part in relative.split("/"):
        cursor = cursor / part
        if cursor.is_symlink():
            return None
    candidate = (root / relative).resolve(strict=False)
    try:
        if not candidate.is_relative_to(root):
            return None
    except (OSError, ValueError):
        return None
    return repo_root / relative


def _sidecar_dir_is_missing_or_readme_only(
    repo_root: Path, root: Path, global_name: str
) -> bool:
    """Return whether agents/<g>/ is absent or holds only a README."""

    directory = _safe_sidecar_path(repo_root, root, f"agents/{global_name}")
    if directory is None:
        return False
    if directory.is_symlink():
        return False
    if not directory.exists():
        return True
    if not directory.is_dir():
        return False
    try:
        entries = list(directory.iterdir())
    except OSError:
        return False
    for entry in entries:
        if entry.is_symlink():
            return False
    names = sorted(entry.name for entry in entries)
    if not names:
        return True
    return names == ["README.md"]


def _ghost_sibling_deletions(
    repo_root: Path,
    root: Path,
    global_name: str,
    stub_path: str,
) -> tuple[str, ...]:
    """List deletable ghost siblings under agents/<g>/, excluding the stub."""

    directory = _safe_sidecar_path(repo_root, root, f"agents/{global_name}")
    if directory is None:
        return ()
    if directory.is_symlink() or not directory.is_dir():
        return ()
    deletions: list[str] = []
    try:
        candidates = sorted(directory.rglob("*"), key=lambda item: item.as_posix())
    except OSError:
        return ()
    for candidate in candidates:
        if candidate.is_symlink():
            continue
        if not candidate.is_file():
            continue
        try:
            relative = candidate.resolve(strict=False).relative_to(root).as_posix()
        except (OSError, ValueError):
            continue
        if relative == stub_path:
            continue
        if not relative.startswith(f"agents/{global_name}/"):
            continue
        deletions.append(relative)
    return tuple(deletions)


__all__ = ["plan_promoted_root_redirects"]
