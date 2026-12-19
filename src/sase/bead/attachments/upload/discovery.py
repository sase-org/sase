"""Shared-store discovery for attachment uploads."""

from __future__ import annotations

import subprocess
import threading
from pathlib import Path
from typing import Any

from sase.bead.attachments.upload.errors import AttachmentProjectKeyError

# Public helpers from sibling modules resolve through the ``upload`` facade
# at call time, so monkeypatching ``sase.bead.attachments.upload.<name>``
# keeps working after the split.

_PUBLIC_MATERIALIZATION_ATTEMPTED: set[str] = set()
_PUBLIC_MATERIALIZATION_LOCK = threading.Lock()


def _default_role() -> str:
    try:
        from sase.sdd._store_types import ATTACHMENTS_PRIVATE_SIDECAR_ROLE
    except Exception:
        return "attachments-private"
    return ATTACHMENTS_PRIVATE_SIDECAR_ROLE


def _public_role() -> str:
    try:
        from sase.sdd._store_types import ATTACHMENTS_SIDECAR_ROLE
    except Exception:
        return "attachments"
    return ATTACHMENTS_SIDECAR_ROLE


def hidden_clone_path(project_key: str, role: str | None = None) -> Path | None:
    """Return the hidden clone path for *project_key* and *role*.

    Raises :class:`AttachmentProjectKeyError` when *project_key* cannot name a
    clone, so a raw ``owner/repo`` key never reads as a missing store.
    """
    try:
        from sase._linked_repo_paths import hidden_sidecar_clone_dir
        from sase.sdd._store_types import ATTACHMENTS_PRIVATE_SIDECAR_ROLE
    except Exception:
        return None
    resolved_role = role or ATTACHMENTS_PRIVATE_SIDECAR_ROLE
    try:
        return Path(hidden_sidecar_clone_dir(project_key, resolved_role))
    except ValueError as exc:
        raise AttachmentProjectKeyError(project_key) from exc
    except OSError:
        return None


def _primary_workspace_for_context(
    bead_context: Any | None,
    project_key: str | None = None,
) -> Path | None:
    """Resolve the destination project's primary workspace without using cwd."""
    if bead_context is not None:
        nested = getattr(bead_context, "context", None)
        ownership = getattr(bead_context, "ownership_context", None)
        for source in (bead_context, ownership, nested):
            if source is None:
                continue
            for attr in ("primary_workspace", "primary_checkout_dir"):
                value = getattr(source, attr, None)
                if isinstance(value, (str, Path)) and str(value).strip():
                    candidate = Path(value).expanduser()
                    if candidate.is_dir():
                        return candidate
        for source in (bead_context, ownership, nested):
            if source is None:
                continue
            checkout = getattr(source, "checkout_dir", None)
            if isinstance(checkout, (str, Path)) and str(checkout).strip():
                candidate = Path(checkout).expanduser()
                if candidate.is_dir():
                    return candidate
    if project_key:
        try:
            from sase.bead.workspace import resolve_primary_workspace_for_project

            primary = resolve_primary_workspace_for_project(project_key)
            if primary is not None and primary.is_dir():
                return primary
        except Exception:
            pass
    return None


def _cwd_matches_project(
    bead_context: Any | None, project_key: str | None
) -> tuple[bool, str | None]:
    from sase.bead.attachments import upload

    try:
        cwd_project = upload.resolve_project_key(None)
    except Exception:
        cwd_project = None
    if bead_context is None:
        return True, cwd_project
    return (project_key is not None and cwd_project == project_key), cwd_project


def _sidecar_entry_for_project_role(
    bead_context: Any | None,
    project_key: str | None,
    role: str,
) -> dict[str, Any] | None:
    """Return the sidecar entry for *role* from *bead_context*'s destination."""
    primary = _primary_workspace_for_context(bead_context, project_key)
    cwd_matches, cwd_project = _cwd_matches_project(bead_context, project_key)
    if primary is not None:
        try:
            from sase._linked_repo_config import (
                merged_sidecar_entries_from_config,
                resolution_config,
            )
            from sase._linked_repo_config_keys import (
                SIDECAR_REMOTE_URL_KEY,
                SIDECAR_ROLE_KEY,
            )
            from sase.sdd._store_records import read_sdd_store_record

            workspace = str(primary)
            config = resolution_config(workspace, None)
            found: dict[str, Any] | None = None
            for entry in merged_sidecar_entries_from_config(
                config, primary_workspace_dir=workspace
            ):
                entry_role = entry.get(SIDECAR_ROLE_KEY) or entry.get("role")
                if entry_role == role or entry.get("name") == role:
                    found = dict(entry)
                    break
            record = read_sdd_store_record(primary)
            record_sidecar = record.sidecars.get(role) if record is not None else None
            if found is None and record_sidecar is not None:
                found = {
                    "role": role,
                    "name": role,
                    "repo": record_sidecar.repo,
                    "remote_url": record_sidecar.remote_url,
                    SIDECAR_REMOTE_URL_KEY: record_sidecar.remote_url,
                }
            elif found is not None and record_sidecar is not None:
                if not found.get(SIDECAR_REMOTE_URL_KEY) and not found.get(
                    "remote_url"
                ):
                    found["remote_url"] = record_sidecar.remote_url
                    found[SIDECAR_REMOTE_URL_KEY] = record_sidecar.remote_url
            if found is not None:
                return found
        except Exception:
            pass
    if cwd_matches or (primary is None and cwd_project is None):
        return _sidecar_entry_for_role(role)
    return None


def _sidecar_entry_for_role(role: str) -> dict[str, Any] | None:
    """Return the merged sidecar entry for *role*, if configured."""
    try:
        from pathlib import Path as _Path

        from sase._linked_repo_config import (
            merged_sidecar_entries_from_config,
            resolution_config,
        )
        from sase._linked_repo_config_keys import SIDECAR_ROLE_KEY

        workspace = str(_Path.cwd())
        config = resolution_config(workspace, None)
        for entry in merged_sidecar_entries_from_config(
            config, primary_workspace_dir=workspace
        ):
            entry_role = entry.get(SIDECAR_ROLE_KEY) or entry.get("role")
            if entry_role == role:
                return dict(entry)
            if entry.get("name") == role:
                return dict(entry)
    except Exception:
        return None
    return None


def role_disabled(
    role: str,
    *,
    bead_context: Any | None = None,
    project_key: str | None = None,
) -> bool:
    entry = _sidecar_entry_for_project_role(bead_context, project_key, role)
    return bool(entry is not None and entry.get("disabled") is True)


def _role_disabled(
    role: str,
    *,
    bead_context: Any | None = None,
    project_key: str | None = None,
) -> bool:
    return role_disabled(role, bead_context=bead_context, project_key=project_key)


def _configured_remote_for_role(role: str) -> str | None:
    entry = _sidecar_entry_for_role(role)
    return _remote_from_sidecar_entry(entry)


def _remote_from_sidecar_entry(entry: dict[str, Any] | None) -> str | None:
    if entry is None:
        return None
    try:
        from sase._linked_repo_config_keys import SIDECAR_REMOTE_URL_KEY
    except Exception:
        SIDECAR_REMOTE_URL_KEY = "_sase_sidecar_remote_url"  # type: ignore[assignment]
    for key in (SIDECAR_REMOTE_URL_KEY, "remote_url"):
        try:
            value = entry.get(key)
        except Exception:
            continue
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _configured_remote_for_context(
    bead_context: Any | None,
    project_key: str | None,
    role: str,
) -> str | None:
    entry = _sidecar_entry_for_project_role(bead_context, project_key, role)
    remote = _remote_from_sidecar_entry(entry)
    if remote:
        return remote
    cwd_matches, cwd_project = _cwd_matches_project(bead_context, project_key)
    primary = _primary_workspace_for_context(bead_context, project_key)
    if cwd_matches or (primary is None and cwd_project is None):
        return _configured_remote_for_role(role)
    return None


def clone_has_remote(clone: Path) -> bool:
    try:
        result = subprocess.run(
            ["git", "config", "--get", "remote.origin.url"],
            cwd=clone,
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0 and bool((result.stdout or "").strip())


def _probe_remote_visibility(remote: str) -> str:
    """Return ``public`` | ``private`` | ``unknown`` for *remote*."""
    try:
        from sase.bead.attachments.remote_visibility import resolve_remote_visibility
    except Exception:
        return "unknown"
    try:
        return resolve_remote_visibility(remote)
    except Exception:
        return "unknown"


def describe_label(clone: Path, project_key: str, audience: str = "private") -> str:
    """Return the human-readable store label for *clone*.

    The private suffix reflects a live visibility probe of the clone's
    origin, never a hard-coded claim: ``(private)`` only when the remote
    probes private, ``(private, unverified)`` when it cannot be verified,
    and an explicit alarm when the remote probes public.
    """
    word = "public" if audience == "public" else "private"
    try:
        result = subprocess.run(
            ["git", "config", "--get", "remote.origin.url"],
            cwd=clone,
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
        remote = (result.stdout or "").strip() if result.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        remote = ""
    if remote:
        try:
            from sase._git_remote import parse_hosted_git_remote
        except Exception:
            parse_hosted_git_remote = None  # type: ignore[assignment]
        if parse_hosted_git_remote is not None:
            try:
                parsed = parse_hosted_git_remote(remote)
            except Exception:
                parsed = None
            if parsed is not None and "/" in parsed.repo:
                if word == "public":
                    return f"{parsed.repo} (public)"
                visibility = _probe_remote_visibility(remote)
                if visibility == "public":
                    return f"{parsed.repo} (PUBLIC — not private!)"
                if visibility == "unknown":
                    return f"{parsed.repo} (private, unverified)"
                return f"{parsed.repo} (private)"
    if word == "public":
        return f"{project_key}--attachments (public)"
    return f"{project_key}--attachments-private (private, unverified)"


def discover_shared_store(bead_context: Any | None = None) -> Any | None:
    """Return a ``GitAttachmentStore`` when the hidden clone has a remote.

    Returns None when there is no clone, it is not a bare repo, or it has no
    remote. Never raises for a missing store; a project key that matches no
    registered project raises :class:`AttachmentProjectKeyError`.
    """
    from sase.bead.attachments import upload

    project_key = upload.resolve_project_key(bead_context)
    if not project_key:
        return None
    if _role_disabled(
        _default_role(), bead_context=bead_context, project_key=project_key
    ):
        return None
    clone = upload.hidden_clone_path(project_key)
    if clone is None or not clone.is_dir():
        return None
    if not (clone / "HEAD").is_file() or not (clone / "objects").is_dir():
        return None
    if not upload.clone_has_remote(clone):
        return None
    try:
        from sase.bead.attachments.git_store import GitAttachmentStore
    except Exception:
        return None
    label = upload.describe_label(clone, project_key)
    try:
        return GitAttachmentStore(clone, label)
    except Exception:
        return None


def discover_shared_store_with_meta(
    bead_context: Any | None = None,
) -> tuple[Any | None, str | None, str | None]:
    """Return ``(store, repo_path, project_key)``; Nones when no store.

    Raises :class:`AttachmentProjectKeyError` like :func:`discover_shared_store`.
    """
    from sase.bead.attachments import upload

    project_key = upload.resolve_project_key(bead_context)
    if not project_key:
        return (None, None, None)
    if _role_disabled(
        _default_role(), bead_context=bead_context, project_key=project_key
    ):
        return (None, None, project_key)
    clone = upload.hidden_clone_path(project_key)
    if clone is None or not clone.is_dir():
        return (None, None, project_key)
    if not (clone / "HEAD").is_file() or not (clone / "objects").is_dir():
        return (None, None, project_key)
    if not upload.clone_has_remote(clone):
        return (None, None, project_key)
    try:
        from sase.bead.attachments.git_store import GitAttachmentStore
    except Exception:
        return (None, None, project_key)
    label = upload.describe_label(clone, project_key)
    try:
        return (GitAttachmentStore(clone, label), str(clone), project_key)
    except Exception:
        return (None, None, project_key)


def _ensure_public_clone(project_key: str, *, bead_context: Any | None = None) -> None:
    """Create the public bare clone once per process when it is wanted."""
    try:
        from sase.bead.attachments import upload as _upload

        _clone = _upload.hidden_clone_path(project_key, _public_role())
        _key = str(_clone) if _clone is not None else project_key
    except Exception:
        _key = project_key
    with _PUBLIC_MATERIALIZATION_LOCK:
        if _key in _PUBLIC_MATERIALIZATION_ATTEMPTED:
            return
        _PUBLIC_MATERIALIZATION_ATTEMPTED.add(_key)
    try:
        from sase.bead.attachments import upload

        clone = upload.hidden_clone_path(project_key, _public_role())
        if clone is None:
            return
        if clone.is_dir() and (clone / "HEAD").is_file():
            return
        remote = _configured_remote_for_context(
            bead_context, project_key, _public_role()
        )
        if not remote:
            return
        try:
            from sase.bead.attachments.remote_visibility import (
                resolve_remote_visibility,
            )
        except Exception:
            return
        try:
            visibility = resolve_remote_visibility(remote)
        except Exception:
            return
        if visibility != "public":
            return
        try:
            from sase.sdd._sidecar_bare import ensure_attachments_bare_clone

            ensure_attachments_bare_clone(clone, remote, role=_public_role())
        except Exception:
            return
    except Exception:
        return


def discover_public_store(bead_context: Any | None = None) -> Any | None:
    """Return the public ``GitAttachmentStore``, materializing it when wanted.

    Raises :class:`AttachmentProjectKeyError` like :func:`discover_shared_store`.
    """
    from sase.bead.attachments import upload

    project_key = upload.resolve_project_key(bead_context)
    if not project_key:
        return None
    if _role_disabled(
        _public_role(), bead_context=bead_context, project_key=project_key
    ):
        return None
    _ensure_public_clone(project_key, bead_context=bead_context)
    clone = upload.hidden_clone_path(project_key, _public_role())
    if clone is None or not clone.is_dir():
        return None
    if not (clone / "HEAD").is_file() or not (clone / "objects").is_dir():
        return None
    if not upload.clone_has_remote(clone):
        return None
    try:
        from sase.bead.attachments.git_store import GitAttachmentStore
    except Exception:
        return None
    try:
        label = upload.describe_label(clone, project_key, "public")
    except TypeError:
        label = upload.describe_label(clone, project_key)
    try:
        return GitAttachmentStore(clone, label, name="public", layout="public")
    except Exception:
        return None


def discover_large_store(bead_context: Any | None = None) -> Any | None:
    """Return a ``RcloneAttachmentStore`` when ``large_store`` is configured.

    Returns None when the config has no remote. Never raises for a missing
    tier; a missing ``rclone`` binary only fails at use time with a clear
    error (and a doctor finding).
    """
    primary: Path | None = None
    if bead_context is not None:
        try:
            from sase.bead.attachments import upload

            project_key = upload.resolve_project_key(bead_context)
        except Exception:
            project_key = None
        primary = _primary_workspace_for_context(bead_context, project_key)
    try:
        from sase.bead.config import get_attachment_large_store
    except Exception:
        return None
    try:
        configured = (
            get_attachment_large_store()
            if primary is None
            else get_attachment_large_store(primary_workspace=primary)
        )
    except Exception:
        return None
    if not configured:
        return None
    try:
        from sase.bead.attachments.rclone_store import RcloneAttachmentStore

        raw_max = configured["max_bytes"]
        max_bytes = (
            raw_max
            if isinstance(raw_max, int) and not isinstance(raw_max, bool)
            else 2147483648
        )
        return RcloneAttachmentStore(
            str(configured["remote"]),
            str(configured["remote"]),
            max_bytes=max_bytes,
        )
    except Exception:
        return None


def discover_stores(bead_context: Any | None = None) -> dict[str, Any]:
    """Return every reachable shared store by tier name, public first.

    Best effort: a project key that matches no registered project hides the
    git tiers instead of raising. Callers that report a missing store call
    ``resolve_project_key`` first to tell the two apart.
    """
    from sase.bead.attachments import upload

    stores: dict[str, Any] = {}
    try:
        public_store = upload.discover_public_store(bead_context)
    except Exception:
        public_store = None
    if public_store is not None:
        stores["public"] = public_store
    try:
        git_store = upload.discover_shared_store(bead_context)
    except Exception:
        git_store = None
    if git_store is not None:
        stores["git"] = git_store
    try:
        large_store = upload.discover_large_store(bead_context)
    except Exception:
        large_store = None
    if large_store is not None:
        stores["large"] = large_store
    return stores


__all__ = [
    "clone_has_remote",
    "describe_label",
    "discover_large_store",
    "discover_public_store",
    "discover_shared_store",
    "discover_shared_store_with_meta",
    "discover_stores",
    "hidden_clone_path",
]
