"""Per-attempt artifact snapshotting for retried agent executions.

When the retry loop switches from attempt N to attempt N+1, this module
moves the current `live_reply.md` / `live_reply_timestamps.jsonl`, the
attempt's continuation capture directory, `finalizer_result.json`, and
`finalizers/progress.jsonl` into `attempts/<N>/` alongside a per-attempt
metadata record. The root artifacts dir is then truncated so attempt N+1
streams into clean files. Per-instance `finalizers/<instance_id>/`
artifacts and `finalizer_result.lock` stay in the root.
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

AttemptStatus = Literal["failed", "raised"]

ATTEMPTS_DIRNAME = "attempts"
ATTEMPT_META_FILENAME = "attempt_meta.json"


@dataclass
class _AttemptMeta:
    """Per-attempt metadata written to ``attempts/<N>/attempt_meta.json``."""

    attempt_number: int
    status: AttemptStatus
    start_epoch: float
    end_epoch: float
    model: str | None
    used_fallback: bool
    error_snippet: str
    error_full: str
    # Set when a "raised" attempt skipped retry for a reason other than
    # exhausting max_retries (e.g. a usage-limit failure), so the ACE
    # attempts view can explain why no retry was attempted.
    reason: str | None = None


def _attempt_dir(artifacts_dir: str, attempt_number: int) -> Path:
    return Path(artifacts_dir) / ATTEMPTS_DIRNAME / f"{attempt_number:02d}"


def _tmp_attempt_dir(artifacts_dir: str, attempt_number: int) -> Path:
    return Path(artifacts_dir) / ATTEMPTS_DIRNAME / f"{attempt_number:02d}.tmp"


def _move_into_tmp(src: Path, dest: Path) -> None:
    """Move *src* to *dest* if it exists; tolerate missing files and OS errors."""
    if not src.exists():
        return
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dest))
    except OSError:
        pass


def snapshot_attempt(
    artifacts_dir: str,
    attempt_number: int,
    *,
    status: AttemptStatus,
    start_epoch: float,
    end_epoch: float,
    error_full: str,
    error_snippet: str,
    model: str | None,
    used_fallback: bool,
    reason: str | None = None,
) -> None:
    """Move current reply and finalizer artifacts into ``attempts/<N>/``.

    Creates ``attempts/<N>.tmp/`` first, populates it, then atomically renames
    to ``attempts/<N>/``. After a successful snapshot the root
    ``live_reply.md`` / ``live_reply_timestamps.jsonl`` files are truncated so
    the next attempt streams into clean files from byte 0. Archived files:

    - ``live_reply.md`` / ``live_reply_timestamps.jsonl``
    - ``continuation/``
    - ``finalizer_result.json``
    - ``finalizers/progress.jsonl`` (the controller journal)
    - ``no_commit_reason.json`` (a ``failed`` attempt of a commit-expectation
      stamped agent: its ``NO_COMMIT_REASON`` output variable, which is then
      cleared from the live metadata before the retry runs)

    ``finalizer_result.lock`` and per-instance ``finalizers/<instance_id>/``
    artifacts stay in the root. Missing source files are tolerated (meta is
    still written). Idempotent: if ``attempts/<N>/`` already exists, this is
    a no-op.
    """
    final_dir = _attempt_dir(artifacts_dir, attempt_number)
    if final_dir.exists():
        return

    tmp_dir = _tmp_attempt_dir(artifacts_dir, attempt_number)
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir, ignore_errors=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)

    root = Path(artifacts_dir)
    for name in (
        "live_reply.md",
        "live_reply_timestamps.jsonl",
        "finalizer_result.json",
    ):
        _move_into_tmp(root / name, tmp_dir / name)
    continuation_dir = root / "continuation"
    if continuation_dir.exists():
        try:
            shutil.move(str(continuation_dir), str(tmp_dir / "continuation"))
        except OSError:
            pass
    _move_into_tmp(
        root / "finalizers" / "progress.jsonl",
        tmp_dir / "finalizers" / "progress.jsonl",
    )

    meta = _AttemptMeta(
        attempt_number=attempt_number,
        status=status,
        start_epoch=start_epoch,
        end_epoch=end_epoch,
        model=model,
        used_fallback=used_fallback,
        error_snippet=error_snippet,
        error_full=error_full,
        reason=reason,
    )
    meta_path = tmp_dir / ATTEMPT_META_FILENAME
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(asdict(meta), f, indent=2)

    if status == "failed":
        # A retry follows: the failed attempt's NO_COMMIT_REASON must never
        # satisfy it. No-op unless the agent is commit-expectation stamped.
        from sase.axe.commit_expectation_stamp import (
            archive_and_clear_no_commit_reason,
        )

        archive_and_clear_no_commit_reason(artifacts_dir, tmp_dir)

    os.rename(tmp_dir, final_dir)

    # Truncate root reply files so attempt N+1 streams into a clean slate.
    for name in ("live_reply.md", "live_reply_timestamps.jsonl"):
        path = root / name
        try:
            with open(path, "w", encoding="utf-8"):
                pass
        except OSError:
            pass
