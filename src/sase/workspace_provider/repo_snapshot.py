"""One recovery snapshot per repository, renewed only when the files changed.

A caller that must not lose work before it gives a workspace away keeps the
last :class:`RepoSnapshot` of each repository and refreshes it as often as it
likes. An unchanged checkout costs one fingerprint.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sase.workspace_provider._snapshot_model import SNAPSHOT_PACK_NAME


@dataclass(frozen=True, slots=True)
class RepoSnapshot:
    """The verified snapshot that holds one repository's unfinished work."""

    repo: str
    reference: str
    fingerprint: str
    """What the checkout looked like, to tell whether it changed since."""

    manifest: str | None = None
    """The file to restore from, where the caller recorded it."""

    @classmethod
    def from_record(cls, record: Mapping[str, Any] | None) -> RepoSnapshot | None:
        """Read back :meth:`as_record`. ``None`` stands for no snapshot."""
        if record is None:
            return None
        return cls(
            repo=str(record.get("repo") or ""),
            reference=str(record.get("reference") or ""),
            fingerprint=str(record.get("fingerprint") or ""),
            manifest=str(record.get("manifest") or "") or None,
        )

    def as_record(self) -> dict[str, Any]:
        """Return the form that a hijack record keeps."""
        return {
            "repo": self.repo,
            "reference": self.reference,
            "fingerprint": self.fingerprint,
            **({"manifest": self.manifest} if self.manifest is not None else {}),
        }

    def matches_source(self, fingerprint: Mapping[str, str]) -> bool:
        """Whether the checkout matches. The payload still needs readback."""
        return self.fingerprint == _fingerprint_token(fingerprint)

    @property
    def is_missing(self) -> bool:
        """Return whether the snapshot's own files are known to be gone."""
        if self.manifest is None:
            return False
        manifest = Path(self.manifest)
        return not (
            manifest.is_file() and (manifest.parent / SNAPSHOT_PACK_NAME).is_file()
        )


def refresh_repo_snapshot(
    repo: str,
    recorded: RepoSnapshot | None,
    *,
    workspace_dir: str,
    workspace_num: int,
    label: str,
    reason: str,
    notify: bool = True,
    snapshot_repo: Callable[..., Any] | None = None,
    fingerprint_fn: Callable[[str], dict[str, str]] | None = None,
) -> RepoSnapshot | None:
    """Return a snapshot that holds everything unsaved in *repo* right now.

    *recorded* is reused while the checkout still matches it, and kept when the
    checkout has nothing unsaved any more. ``None`` means that there is nothing
    to save. Raises when the checkout cannot be read or fully captured.
    """
    if snapshot_repo is None or fingerprint_fn is None:
        from sase.workspace_provider import _snapshot_capture_source as capture

        snapshot_repo = snapshot_repo or capture.snapshot_git_repo
        fingerprint_fn = fingerprint_fn or capture.snapshot_source_fingerprint
    # Read before the capture: a change in between makes the token stale, so
    # the next refresh captures again.
    token = _fingerprint_token(fingerprint_fn(repo))
    if recorded is not None and recorded.is_missing:
        recorded = None
    if recorded is not None and recorded.fingerprint == token:
        return recorded
    captured = snapshot_repo(
        repo,
        workspace_dir=workspace_dir,
        workspace_num=workspace_num,
        label=label,
        reason=reason,
        **({} if notify else {"notify": False}),
    )
    if captured is None:
        return recorded
    manifest = getattr(captured, "manifest_path", None)
    return RepoSnapshot(
        repo=repo,
        reference=str(
            getattr(captured, "snapshot_id", "") or getattr(captured, "head", "")
        ),
        fingerprint=token,
        manifest=None if manifest is None else str(manifest),
    )


def _fingerprint_token(fingerprint: Mapping[str, str]) -> str:
    """Return *fingerprint* as one comparable string."""
    return json.dumps(dict(fingerprint), sort_keys=True, separators=(",", ":"))


__all__ = ["RepoSnapshot", "refresh_repo_snapshot"]
