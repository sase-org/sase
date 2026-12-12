"""Provenance facts for the attachment audience decision.

Python only gathers facts; the ordered rule table lives in sase-core
(``attachment_audience_decision``) so every frontend agrees. All helpers
are lazy and fail private on uncertainty. Nothing here runs unless the
invocation actually attaches files.
"""

from __future__ import annotations

import os
import subprocess
from datetime import datetime
from pathlib import Path

from sase._interruptions import PublicationDrainTimedOut


def is_owner_only(path: Path) -> bool:
    """Return whether *path* has no group/other read bits (``st_mode``)."""
    try:
        mode = path.stat().st_mode
    except OSError:
        return False
    return mode & 0o044 == 0


def git_toplevel(start: Path) -> Path | None:
    """Return the checkout root containing *start*, or None."""
    result = _run_git(
        start if start.is_dir() else start.parent, ["rev-parse", "--show-toplevel"]
    )
    if result is None or result[0] != 0 or not result[1]:
        return None
    return Path(result[1])


def workspace_root(cwd: Path | None = None) -> str | None:
    """Return the checkout root of the invocation cwd, or None."""
    base = cwd or Path.cwd()
    root = git_toplevel(base)
    return str(root) if root is not None else None


def scratch_roots() -> list[str]:
    """Return SASE managed-tmp roots plus the run's managed TMPDIR."""
    roots: list[str] = []
    try:
        from sase.core.paths import managed_tmpdir_root

        roots.append(str(managed_tmpdir_root()))
    except Exception:
        pass
    for key in ("SASE_TMPDIR", "TMPDIR"):
        value = os.environ.get(key)
        if value and value.strip():
            candidate = value.strip()
            if candidate not in roots:
                roots.append(candidate)
    return roots


def current_actor() -> str:
    """Return ``human`` or ``agent``, failing closed to ``agent``."""
    if os.environ.get("SASE_AGENT") or os.environ.get("SASE_AGENT_NAME"):
        return "agent"
    try:
        from sase.agent.identity import discover_agent_identity

        return "agent" if discover_agent_identity() is not None else "human"
    except Exception:
        return "agent"


def produced_during_run(path: Path) -> bool | None:
    """Return whether *path* was produced during this agent run.

    ``None`` without a run window (human invocations have no run window,
    and malformed agent metadata also yields ``None``).
    """
    if current_actor() != "agent":
        return None
    try:
        from sase.agent.identity import discover_agent_identity

        identity = discover_agent_identity()
        if identity is None or not identity.artifacts_dir:
            return None
        meta_path = Path(identity.artifacts_dir) / "agent_meta.json"
        import json

        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        started_raw = meta.get("run_started_at")
        if not isinstance(started_raw, str) or not started_raw.strip():
            return None
        started = datetime.fromisoformat(started_raw.strip().replace("Z", "+00:00"))
        if started.tzinfo is None:
            return None
        mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=started.tzinfo)
        return mtime >= started
    except Exception:
        return None


def bead_store_visibility() -> str:
    """Return the configured beads sidecar visibility.

    Merged sidecar entries default to ``public``. Non-sidecar (legacy)
    bead storage counts as private.
    """
    try:
        from sase._linked_repo_config import (
            merged_sidecar_entries_from_config,
            resolution_config,
        )

        workspace = str(Path.cwd())
        config = resolution_config(workspace, None)
        for entry in merged_sidecar_entries_from_config(
            config,
            primary_workspace_dir=workspace,
        ):
            if entry.get("role") == "beads" or entry.get("_sidecar_role") == "beads":
                visibility = str(entry.get("visibility") or "public").strip().lower()
                return visibility if visibility in ("public", "private") else "public"
            # Entries use plain ``role`` in most call sites; be lenient.
            role = str(entry.get("role") or entry.get("name") or "")
            if role == "beads":
                visibility = str(entry.get("visibility") or "public").strip().lower()
                return visibility if visibility in ("public", "private") else "public"
        # No beads sidecar entry: check for any beads role key variant.
        for entry in merged_sidecar_entries_from_config(
            config,
            primary_workspace_dir=workspace,
        ):
            for key in ("role", "sidecar_role", "_role"):
                if str(entry.get(key) or "") == "beads":
                    visibility = (
                        str(entry.get("visibility") or "public").strip().lower()
                    )
                    return (
                        visibility if visibility in ("public", "private") else "public"
                    )
        return "public"
    except Exception:
        return "private"


def checkout_facts(
    path: Path, *, content: bytes | None = None
) -> dict[str, object] | None:
    """Return git facts for *path*, or None when outside a checkout.

    *content* compares bytes captured earlier instead of rereading *path*.
    ``relpath`` and ``remote_revision`` name the compared blob: the path
    inside the checkout and the remote-tracking default-branch commit.
    """
    try:
        resolved = path.resolve()
    except OSError:
        return None
    root = git_toplevel(resolved)
    if root is None:
        return None
    try:
        relpath = resolved.relative_to(root).as_posix()
    except ValueError:
        relpath = None
    revision = remote_tracking_default_commit(root)
    return {
        "root": str(root),
        "ignored": _is_ignored(root, resolved),
        "tracked_identical_to_remote": (
            relpath is not None
            and revision is not None
            and _identical_to_blob(root, f"{revision}:{relpath}", resolved, content)
        ),
        "origin_url": checkout_origin_url(root),
        "relpath": relpath,
        "remote_revision": revision,
    }


def _run_git(
    root: Path, args: list[str], *, stdin: bytes | None = None
) -> tuple[int, str] | None:
    """Run one bounded git query, or return None when it could not run."""
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=str(root),
            capture_output=True,
            input=stdin,
            check=False,
            timeout=5,
        )
        return result.returncode, result.stdout.decode("utf-8").strip()
    except PublicationDrainTimedOut:
        raise
    except Exception:
        return None


def _is_ignored(root: Path, path: Path) -> bool:
    result = _run_git(root, ["check-ignore", "-q", str(path)])
    return result is not None and result[0] == 0


def checkout_origin_url(root: Path) -> str | None:
    """Return the checkout's origin URL as Git resolves it, or None."""
    result = _run_git(root, ["remote", "get-url", "origin"])
    return result[1] or None if result is not None and result[0] == 0 else None


def remote_tracking_default_commit(root: Path) -> str | None:
    """Return the last fetched commit of the remote default branch, or None."""
    for candidate in ("origin/HEAD", "origin/main", "origin/master"):
        result = _run_git(
            root,
            [
                "rev-parse",
                "--verify",
                "--quiet",
                f"refs/remotes/{candidate}^{{commit}}",
            ],
        )
        if result is not None and result[0] == 0 and result[1]:
            return result[1]
    return None


def _identical_to_blob(
    root: Path, blob: str, path: Path, content: bytes | None
) -> bool:
    """Return True only when the raw bytes equal *blob*.

    Clean filters must not run: a git-crypt style filter maps plaintext on
    disk to the ciphertext that is public, which would make private plaintext
    look identical to the remote.
    """
    local = (
        _run_git(root, ["hash-object", "--no-filters", "--", str(path)])
        if content is None
        else _run_git(root, ["hash-object", "--stdin"], stdin=content)
    )
    remote = _run_git(root, ["rev-parse", "--verify", "--quiet", blob])
    return (
        local is not None
        and remote is not None
        and local[0] == 0
        and remote[0] == 0
        and bool(local[1])
        and local[1] == remote[1]
    )


__all__ = [
    "bead_store_visibility",
    "checkout_facts",
    "checkout_origin_url",
    "current_actor",
    "git_toplevel",
    "is_owner_only",
    "produced_during_run",
    "remote_tracking_default_commit",
    "scratch_roots",
    "workspace_root",
]
