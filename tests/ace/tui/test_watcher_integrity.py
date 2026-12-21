"""Watcher liveness, shutdown vs failure, CLOEXEC, and allowlist tests."""

from __future__ import annotations

import fcntl
import logging
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from sase.ace.tui.actions.event_refresh._constants import (
    _AGENTS_RELEVANT_ARTIFACT_MARKERS,
)
from sase.ace.tui.util._fs_watcher_core import _runtime_error_means_app_exiting
from sase.ace.tui.util.fs_watcher import ArtifactWatcher
from sase.legacy_xprompt_names import (
    LEGACY_MACROS_FILENAME,
    LEGACY_RAW_XPROMPT_FILENAME,
    MACROS_FILENAME,
    RAW_PROMPT_FILENAME,
)
from tests.ace.tui._event_handlers_dirty_flags_helpers import _FakeApp
from tests.ace.tui._fs_watcher_helpers import LINUX_ONLY, wait

# Pinned from crates/sase_core/src/agent_scan/index/record_summary.rs
# MARKER_FILES until sase_core_rs exposes the set.
_RUST_SCANNER_MARKER_FILES = frozenset(
    {
        "agent_meta.json",
        "done.json",
        MACROS_FILENAME,
        "pending_question.json",
        "plan_path.json",
        RAW_PROMPT_FILENAME,
        LEGACY_RAW_XPROMPT_FILENAME,
        "running.json",
        "waiting.json",
        "workflow_state.json",
        LEGACY_MACROS_FILENAME,
    }
)

# crates/sase_core/src/agent_scan/host_completion.rs
_RUST_FINALIZER_MARKER_FILES = frozenset(
    {
        "finalizer_plan.json",
        "finalizer_result.json",
    }
)


def _scanner_marker_files() -> frozenset[str]:
    try:
        import sase_core_rs
    except ImportError:
        return _RUST_SCANNER_MARKER_FILES
    exported = getattr(sase_core_rs, "agent_scan_marker_files", None)
    if callable(exported):
        return frozenset(exported())
    if exported is not None:
        return frozenset(exported)
    return _RUST_SCANNER_MARKER_FILES


def test_watcher_active_follows_is_alive() -> None:
    app = _FakeApp(watcher_active=True)
    assert app._watcher_active() is True

    app._fs_watcher = None
    assert app._watcher_active() is False

    app._fs_watcher = SimpleNamespace(is_alive=lambda: True)
    assert app._watcher_active() is True

    app._fs_watcher = SimpleNamespace(is_alive=lambda: False)
    assert app._watcher_active() is False

    def boom() -> bool:
        raise RuntimeError("probe failed")

    app._fs_watcher = SimpleNamespace(is_alive=boom)
    assert app._watcher_active() is False


def test_runtime_error_means_app_exiting_matches_textual_messages() -> None:
    assert _runtime_error_means_app_exiting(RuntimeError("App is not running"))
    assert _runtime_error_means_app_exiting(RuntimeError("Event loop is closed"))
    assert not _runtime_error_means_app_exiting(
        RuntimeError(
            "The `call_from_thread` method must run in a different thread from the app"
        )
    )
    assert not _runtime_error_means_app_exiting(RuntimeError("unexpected boom"))


def test_app_exiting_runtime_error_requests_stop(tmp_path: Path) -> None:
    def schedule(_cb: object) -> None:
        raise RuntimeError("App is not running")

    watcher = ArtifactWatcher(
        [tmp_path],
        on_change=lambda: None,
        schedule_callback=schedule,
        coalesce_s=0.01,
        deadline_s=0.01,
    )
    now = time.monotonic() - 1.0
    watcher._first_pending_mono = now  # noqa: SLF001
    watcher._last_event_mono = now  # noqa: SLF001
    watcher._pending_paths.add(tmp_path / "x.json")  # noqa: SLF001
    watcher._maybe_flush()  # noqa: SLF001
    assert watcher._stop_requested is True  # noqa: SLF001
    assert watcher._stop_event.is_set()  # noqa: SLF001
    assert watcher.is_alive() is False


def test_thread_mismatch_runtime_error_does_not_stop_watcher(tmp_path: Path) -> None:
    def schedule(_cb: object) -> None:
        raise RuntimeError(
            "The `call_from_thread` method must run in a different thread from the app"
        )

    watcher = ArtifactWatcher(
        [tmp_path],
        on_change=lambda: None,
        schedule_callback=schedule,
        coalesce_s=0.01,
        deadline_s=0.01,
    )
    now = time.monotonic() - 1.0
    watcher._first_pending_mono = now  # noqa: SLF001
    watcher._last_event_mono = now  # noqa: SLF001
    watcher._pending_paths.add(tmp_path / "x.json")  # noqa: SLF001
    watcher._maybe_flush()  # noqa: SLF001
    assert watcher._stop_requested is False  # noqa: SLF001
    assert not watcher._stop_event.is_set()  # noqa: SLF001


def test_unrequested_loop_exit_logs_warning(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr(
        "sase.ace.tui.util._fs_watcher_core.trace_event",
        lambda name, **fields: events.append((name, fields)),
    )
    watcher = ArtifactWatcher(
        [tmp_path],
        on_change=lambda: None,
        schedule_callback=lambda cb: cb(),
    )
    watcher._loop = lambda: None  # type: ignore[method-assign]  # noqa: SLF001
    with caplog.at_level(logging.WARNING):
        watcher._run_worker()  # noqa: SLF001
    assert watcher._stop_event.is_set()  # noqa: SLF001
    assert watcher._stop_requested is False  # noqa: SLF001
    assert watcher.is_alive() is False
    assert any("stopped unexpectedly" in record.message for record in caplog.records)
    assert events == [
        ("refresh.watcher_stopped", {"requested": False, "reason": "loop_exited"})
    ]


def test_requested_stop_does_not_log_unexpected(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr(
        "sase.ace.tui.util._fs_watcher_core.trace_event",
        lambda name, **fields: events.append((name, fields)),
    )
    watcher = ArtifactWatcher(
        [tmp_path],
        on_change=lambda: None,
        schedule_callback=lambda cb: cb(),
    )
    watcher._stop_requested = True  # noqa: SLF001
    watcher._loop = lambda: None  # type: ignore[method-assign]  # noqa: SLF001
    with caplog.at_level(logging.WARNING):
        watcher._run_worker()  # noqa: SLF001
    assert events == []
    assert not any(
        "stopped unexpectedly" in record.message for record in caplog.records
    )


def test_agents_relevant_markers_cover_rust_scanner_files() -> None:
    scanner = _scanner_marker_files()
    assert scanner <= _AGENTS_RELEVANT_ARTIFACT_MARKERS
    assert _RUST_FINALIZER_MARKER_FILES <= _AGENTS_RELEVANT_ARTIFACT_MARKERS
    assert "retry_state.json" in _AGENTS_RELEVANT_ARTIFACT_MARKERS


@LINUX_ONLY
def test_callback_exception_does_not_kill_thread(tmp_path: Path) -> None:
    calls: list[tuple[Path, ...]] = []

    def on_change(paths: tuple[Path, ...]) -> None:
        calls.append(paths)
        raise RuntimeError("boom")

    watcher = ArtifactWatcher(
        [tmp_path],
        on_change=on_change,
        schedule_callback=lambda cb: cb(),
        coalesce_s=0.02,
    )
    assert watcher.start() is True
    try:
        assert watcher.is_alive() is True
        (tmp_path / "a.json").write_text("{}")
        assert wait(lambda: len(calls) >= 1, timeout=3.0)
        assert watcher.is_alive() is True
        (tmp_path / "b.json").write_text("{}")
        assert wait(lambda: len(calls) >= 2, timeout=3.0)
        assert watcher.is_alive() is True
    finally:
        watcher.stop()
    assert watcher.is_alive() is False


@LINUX_ONLY
def test_inotify_fd_is_cloexec(tmp_path: Path) -> None:
    watcher = ArtifactWatcher(
        [tmp_path],
        on_change=lambda: None,
        schedule_callback=lambda cb: cb(),
    )
    assert watcher.start() is True
    try:
        flags = fcntl.fcntl(watcher._fd, fcntl.F_GETFD)  # noqa: SLF001
        assert flags & fcntl.FD_CLOEXEC
        assert watcher.is_alive() is True
    finally:
        watcher.stop()
    assert watcher.is_alive() is False
