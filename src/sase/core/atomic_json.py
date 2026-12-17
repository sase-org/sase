"""Shared atomic JSON marker writes for launch admission and monitor coordination."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, TextIO


def _fsync_dir(path: Path) -> None:
    """Best-effort fsync of *path* after an atomic rename.

    Mirrors the policy of ``sase.notification_gates.durability.fsync_dir``:
    open failures and fsync failures are ignored so an unsupported directory
    sync after publication never reports a missing save. The directory
    descriptor is always closed.
    """
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return
    try:
        try:
            os.fsync(fd)
        except OSError:
            pass
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


@contextmanager
def _atomic_text_stream(
    path: Path,
    *,
    mkdir_parents: bool = True,
    sync_parent: bool = True,
) -> Iterator[TextIO]:
    """Yield a UTF-8 text stream that publishes atomically onto *path*.

    The temp sibling is allocated with :func:`tempfile.mkstemp` in
    ``path.parent`` with prefix ``.<name>.`` and suffix ``.tmp``, so concurrent
    processes and threads never share a temp name. ``mkstemp`` creates the file
    mode ``0o600``; the published destination therefore inherits owner-only
    permissions. No caller in this repo depends on wider access: all targets
    live under ``~/.sase``, ``$SASE_ARTIFACTS_DIR``, or the SDD ``.sase``
    directory. Process-wide umask is never changed.

    On success the stream is flushed, fsynced, closed, then ``os.replace``d
    onto *path*, followed by an optional best-effort parent fsync. On any
    pre-publication failure only this call's temp is removed; a previous target
    is preserved and the original error is re-raised.
    """
    if mkdir_parents:
        path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    tmp_path = Path(tmp_name)
    stream: TextIO | None = None
    owns_fd = True
    try:
        stream = os.fdopen(fd, "w", encoding="utf-8")
        owns_fd = False
        yield stream
        stream.flush()
        os.fsync(stream.fileno())
        stream.close()
        stream = None
        os.replace(tmp_path, path)
    except BaseException:
        if stream is not None:
            try:
                stream.close()
            except BaseException:
                pass
        elif owns_fd:
            try:
                os.close(fd)
            except BaseException:
                pass
        try:
            tmp_path.unlink(missing_ok=True)
        except BaseException:
            pass
        raise

    # Replacement is the publication boundary. A parent-sync failure cannot
    # turn a visible save into a reported write failure or remove its old name.
    if sync_parent:
        _fsync_dir(path.parent)


def write_text_atomic(
    path: Path,
    text: str,
    *,
    mkdir_parents: bool = True,
    sync_parent: bool = True,
) -> None:
    """Write *text* to *path* without exposing partial content.

    A unique temp file is written next to *path*, fsynced, then
    ``os.replace``d into place, followed by a best-effort parent fsync when
    *sync_parent* is true. Every failure raises (after removing only this
    call's temp file) so callers can count and log it instead of dropping it
    silently. The published file inherits the ``0o600`` mkstemp mode; see
    :func:`_atomic_text_stream` for the owner-only permission note.
    """
    with _atomic_text_stream(
        path, mkdir_parents=mkdir_parents, sync_parent=sync_parent
    ) as handle:
        handle.write(text)


def write_json_value_atomic(
    marker_path: Path,
    value: object,
    *,
    mkdir_parents: bool = True,
    sync_parent: bool = False,
) -> None:
    """Write any JSON value to *marker_path* without exposing partial content.

    Streams ``json.dump(..., indent=2, sort_keys=True)`` with no trailing
    newline through the shared unique-temp protocol. Parent-directory sync is
    opt-in via *sync_parent* so existing marker callers keep their old
    behavior unless they ask for durability.
    """
    with _atomic_text_stream(
        marker_path, mkdir_parents=mkdir_parents, sync_parent=sync_parent
    ) as f:
        json.dump(value, f, indent=2, sort_keys=True)


def write_json_marker_atomic(
    marker_path: Path,
    payload: Mapping[str, Any],
    *,
    mkdir_parents: bool = True,
    sync_parent: bool = False,
) -> None:
    """Write *payload* as JSON to *marker_path* without exposing partial content.

    A unique temp file is written next to *marker_path*, fsynced, then
    ``os.replace``d into place for readers of monitor, launch-admission,
    staged-handoff, and condition-workspace markers.
    """
    write_json_value_atomic(
        marker_path, dict(payload), mkdir_parents=mkdir_parents, sync_parent=sync_parent
    )


__all__ = ["write_json_marker_atomic", "write_json_value_atomic", "write_text_atomic"]
