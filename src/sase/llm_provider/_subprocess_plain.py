"""Plain subprocess streaming, interrupt monitoring, and teardown watchdog."""

import json
import math
import os
import select
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Literal

from ._subprocess_artifacts import (
    open_live_reply_file,
    open_live_reply_timestamps_file,
    strip_ansi,
)
from ._subprocess_reap import (
    DEFAULT_TERMINATE_TIMEOUT_SECONDS,
    TeardownStall,
    register_teardown_stall,
    terminate_process_tree,
)
from ._subprocess_stream import (
    JsonlPipe,
    advance_reaped_pipe_settle,
    make_jsonl_pipe,
    settle_teardown_stall,
)

TEARDOWN_GRACE_ENV = "SASE_PROVIDER_TEARDOWN_GRACE_SECONDS"
DEFAULT_TEARDOWN_GRACE_SECONDS = 120.0
TEARDOWN_STALL_FILENAME = "provider_teardown_stall.json"
_WATCHDOG_POLL_SECONDS = 1.0
# Bounded descriptor reads: one ready pipe yields at most this much per pass,
# so a chatty stdout cannot starve stderr or the watchdog checks.
_PLAIN_READ_SIZE = 64 * 1024
_PLAIN_READ_BUDGET = 256 * 1024


@dataclass(frozen=True)
class ProviderTurnState:
    """Latest turn-lifecycle snapshot reported by a provider probe.

    ``phase`` is ``"started"`` while a turn is running and ``"ended"`` after
    the provider emits a turn-end event. ``outcome`` is the provider's
    outcome string (``completed``, ``error``, ``cancelled``) when the turn
    has ended, else ``None``. A probe returns ``None`` when the state is
    unknown.
    """

    phase: Literal["started", "ended"]
    outcome: str | None = None


def start_interrupt_monitor(
    process: subprocess.Popen[str],
    on_interrupt: Callable[[str | None], None],
) -> None:
    """Spin a daemon thread that watches for interrupt_request.json.

    When the file appears, invoke ``on_interrupt(message)`` with the
    ``"message"`` field from the JSON, unlink the file, and call
    ``process.terminate()``. Reads ``SASE_ARTIFACTS_DIR`` from the
    environment; no-op if unset.
    """
    artifacts_dir = os.environ.get("SASE_ARTIFACTS_DIR")
    if not artifacts_dir:
        return

    interrupt_path = Path(artifacts_dir) / "interrupt_request.json"

    def _monitor_interrupt() -> None:
        while process.poll() is None:
            if interrupt_path.exists():
                try:
                    data = json.loads(interrupt_path.read_text(encoding="utf-8"))
                    on_interrupt(data.get("message"))
                    interrupt_path.unlink(missing_ok=True)
                    process.terminate()
                except (OSError, json.JSONDecodeError):
                    pass
                return
            time.sleep(1.0)

    threading.Thread(target=_monitor_interrupt, daemon=True).start()


def _teardown_grace_seconds() -> float:
    """Return the post-declaration grace period; ``0`` disables the watchdog.

    An unset, unparseable, negative, or non-finite value keeps the default so
    a typo in the override cannot silently switch the guard off.
    """
    raw = os.environ.get(TEARDOWN_GRACE_ENV, "").strip()
    if not raw:
        return DEFAULT_TEARDOWN_GRACE_SECONDS
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_TEARDOWN_GRACE_SECONDS
    if not math.isfinite(value) or value < 0:
        return DEFAULT_TEARDOWN_GRACE_SECONDS
    return value


def _file_signature(path: Path) -> tuple[int, int] | None:
    """Identify one write of *path*; ``None`` when it does not exist.

    Declarations replace ``final_submission.json`` atomically, so a new
    acceptance always changes the inode or the mtime.
    """
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_ino, stat.st_mtime_ns


def final_submission_signature() -> tuple[int, int] | None:
    """Identify the currently accepted ``final_submission.json``, if any.

    Resolves the path from ``SASE_ARTIFACTS_DIR`` and
    ``FINAL_SUBMISSION_FILENAME``; returns ``None`` when no artifacts dir is
    configured or no submission has been accepted yet. A file that already
    existed before the caller snapshot is returned as-is; callers detect a
    new acceptance during their run with a before/after comparison.
    """
    artifacts_dir = os.environ.get("SASE_ARTIFACTS_DIR")
    if not artifacts_dir:
        return None
    from sase.finalizers.declaration_manifest import FINAL_SUBMISSION_FILENAME

    return _file_signature(Path(artifacts_dir) / FINAL_SUBMISSION_FILENAME)


def start_completion_watchdog(
    process: subprocess.Popen[str],
    *,
    runtime: str = "provider",
    on_stall: Callable[[TeardownStall], None] | None = None,
    grace_seconds: float | None = None,
    poll_seconds: float = _WATCHDOG_POLL_SECONDS,
    terminate_timeout: float = DEFAULT_TERMINATE_TIMEOUT_SECONDS,
    turn_end_probe: Callable[[], ProviderTurnState | None] | None = None,
) -> threading.Thread | None:
    """Spin a daemon thread that reaps a provider stuck after its turn ends.

    Two independent triggers arm the same grace period (default 120s,
    override with ``SASE_PROVIDER_TEARDOWN_GRACE_SECONDS``; ``0`` disables
    both): a ``final_submission.json`` accepted after the provider started,
    and a *turn_end_probe* that reports the provider's turn ended. A later
    probe report of a new turn started disarms the turn-end trigger. If
    *process* is still alive when either grace expires, it is terminated,
    its leaked descendants are reaped, the stall is written to
    ``provider_teardown_stall.json`` and stderr, and ``on_stall`` is called
    with the record.

    A probe that raises is treated as unknown and does not kill this
    thread, so the declaration trigger still works. A
    ``final_submission.json`` already present when the watchdog starts is
    ignored: it belongs to an earlier provider run in the same artifacts
    directory. Reads ``SASE_ARTIFACTS_DIR`` from the environment; no-op
    (returning ``None``) if unset or disabled.
    """
    artifacts_dir = os.environ.get("SASE_ARTIFACTS_DIR")
    if not artifacts_dir:
        return None
    grace = _teardown_grace_seconds() if grace_seconds is None else grace_seconds
    if grace <= 0:
        return None

    last_seen = final_submission_signature()

    def _watch() -> None:
        nonlocal last_seen
        declared_at: float | None = None
        declared_wall: datetime | None = None
        turn_ended_at: float | None = None
        turn_ended_wall: datetime | None = None
        turn_outcome: str | None = None
        while process.poll() is None:
            now = time.monotonic()
            signature = final_submission_signature()
            if signature is not None and signature != last_seen:
                # A new acceptance (re)starts the declaration grace period.
                last_seen = signature
                declared_at = now
                declared_wall = datetime.now(tz=UTC)
            state = _probe_turn_state(turn_end_probe)
            if state is not None:
                if state.phase == "ended":
                    if turn_ended_at is None:
                        turn_ended_at = now
                        turn_ended_wall = datetime.now(tz=UTC)
                    turn_outcome = state.outcome
                elif state.phase == "started":
                    turn_ended_at = None
                    turn_ended_wall = None
                    turn_outcome = None
            if declared_at is not None and now - declared_at >= grace:
                assert declared_wall is not None
                _tear_down_stalled_provider(
                    process,
                    artifacts_dir,
                    runtime=runtime,
                    declared_wall=declared_wall,
                    grace=grace,
                    waited=now - declared_at,
                    terminate_timeout=terminate_timeout,
                    on_stall=on_stall,
                    trigger="declaration",
                )
                return
            if turn_ended_at is not None and now - turn_ended_at >= grace:
                assert turn_ended_wall is not None
                _tear_down_stalled_provider(
                    process,
                    artifacts_dir,
                    runtime=runtime,
                    declared_wall=turn_ended_wall,
                    grace=grace,
                    waited=now - turn_ended_at,
                    terminate_timeout=terminate_timeout,
                    on_stall=on_stall,
                    trigger="provider_turn_end",
                    turn_outcome=turn_outcome,
                )
                return
            time.sleep(poll_seconds)

    thread = threading.Thread(target=_watch, daemon=True)
    thread.start()
    return thread


def _probe_turn_state(
    probe: Callable[[], ProviderTurnState | None] | None,
) -> ProviderTurnState | None:
    """Return the probe's snapshot, or ``None`` when it is missing or raises."""
    if probe is None:
        return None
    try:
        return probe()
    except Exception:
        return None


def _tear_down_stalled_provider(
    process: subprocess.Popen[str],
    artifacts_dir: str,
    *,
    runtime: str,
    declared_wall: datetime,
    grace: float,
    waited: float,
    terminate_timeout: float,
    on_stall: Callable[[TeardownStall], None] | None,
    trigger: Literal["declaration", "provider_turn_end"] = "declaration",
    turn_outcome: str | None = None,
) -> None:
    """Terminate *process*, record the stall, and publish it via ``settled``."""
    if process.poll() is not None:
        return
    stall = TeardownStall(
        runtime=runtime,
        provider_pid=process.pid,
        declared_at=declared_wall.isoformat(),
        grace_seconds=grace,
        waited_seconds=round(waited, 3),
        trigger=trigger,
        turn_outcome=turn_outcome,
    )
    # Registered before the signal so a stream loop that sees the provider
    # exit already knows why, and can wait for ``settled``.
    register_teardown_stall(process, stall)
    try:
        terminate_process_tree(process, stall, timeout=terminate_timeout)
        _write_stall_artifact(artifacts_dir, stall)
        print(stall.note, file=sys.stderr, flush=True)
        if on_stall is not None:
            on_stall(stall)
    except Exception as exc:
        print(f"[sase] provider teardown watchdog failed: {exc}", file=sys.stderr)
    finally:
        stall.settled.set()


def _write_stall_artifact(artifacts_dir: str, stall: TeardownStall) -> None:
    path = os.path.join(artifacts_dir, TEARDOWN_STALL_FILENAME)
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(stall.to_json(), f, indent=2, sort_keys=True)
            f.write("\n")
    except OSError:
        pass


def stream_process_output(
    process: subprocess.Popen[str],
    suppress_output: bool = False,
    clean_ansi: bool = False,
) -> tuple[str, str, int]:
    """Stream stdout and stderr from a process in real-time.

    Reads at the descriptor level through the shared ``JsonlPipe`` machinery
    (bounded ``os.read`` plus an incremental UTF-8 decoder) instead of one
    buffered ``readline()`` per ``select()`` wakeup: a child that writes
    several lines in one write no longer leaves all but the first stranded in
    Python's buffer — where ``select`` cannot see them — until the next OS
    write or exit. Every complete line reaches ``live_reply.md`` at once.
    Watchdog teardown keeps reading and finalizing through that same decoder
    state, so a buffered unterminated line or a UTF-8 sequence split across
    the last pre-reap read still reaches the returned stdout.

    Args:
        process: The subprocess.Popen process to stream from.
        suppress_output: If True, don't print output to console.
        clean_ansi: If True, strip ANSI escape sequences from stdout
            lines before accumulating and writing to ``live_reply.md``.
            Useful when stdout is backed by a PTY that may inject
            terminal control codes.

    Returns:
        Tuple of (stdout_content, stderr_content, return_code).
    """
    stdout_lines: list[str] = []
    stderr_lines: list[str] = []
    live_reply_file = open_live_reply_file()
    timestamps_file = open_live_reply_timestamps_file()
    prev_line_blank = True

    def record_stdout(line: str) -> None:
        nonlocal prev_line_blank
        prev_line_blank = _handle_stdout_line(
            line,
            clean_ansi,
            stdout_lines,
            live_reply_file,
            timestamps_file,
            prev_line_blank,
            suppress_output,
        )

    def record_stderr_chunk(chunk: str) -> None:
        if not chunk:
            return
        stderr_lines.append(chunk)
        if not suppress_output:
            print(chunk, end="", file=sys.stderr, flush=True)

    try:
        stdout_pipe = make_jsonl_pipe("stdout", process.stdout)
        stderr_pipe = make_jsonl_pipe("stderr", process.stderr)
        pipes = [pipe for pipe in (stdout_pipe, stderr_pipe) if pipe is not None]

        def dispatch_stdout() -> None:
            if stdout_pipe is None:
                return
            while stdout_pipe.records:
                record_stdout(stdout_pipe.records.popleft())

        def finish_pipe(pipe: JsonlPipe) -> None:
            if pipe.eof:
                return
            pipe.eof = True
            record_stderr_chunk(pipe.finish())
            if pipe.is_stdout:
                # Flush an unterminated final line at EOF.
                dispatch_stdout()

        def read_ready_pipe(pipe: JsonlPipe) -> None:
            """Drain one ready descriptor; complete lines dispatch at once."""
            bytes_read = 0
            while not pipe.eof and bytes_read < _PLAIN_READ_BUDGET:
                read_size = min(_PLAIN_READ_SIZE, _PLAIN_READ_BUDGET - bytes_read)
                try:
                    data = os.read(pipe.fd, read_size)
                except InterruptedError:
                    continue
                except BlockingIOError:
                    break
                except OSError:
                    # PTY master raises EIO when the slave side closes.
                    finish_pipe(pipe)
                    break
                if not data:
                    finish_pipe(pipe)
                    break
                bytes_read += len(data)
                record_stderr_chunk(pipe.feed(data))
                if pipe.is_stdout:
                    dispatch_stdout()

        settle_deadline: float | None = None
        while pipes:
            settle_deadline, forced_settle = advance_reaped_pipe_settle(
                process, settle_deadline
            )
            if forced_settle:
                for pipe in pipes:
                    finish_pipe(pipe)
            dispatch_stdout()
            pending_stdout = stdout_pipe is not None and bool(stdout_pipe.records)
            if (
                process.poll() is not None
                and all(pipe.eof for pipe in pipes)
                and not pending_stdout
            ):
                break
            if forced_settle and not pending_stdout:
                break
            active = [pipe for pipe in pipes if not pipe.eof]
            if not active:
                # Both pipes hit EOF while the child is still alive (it
                # closed them and kept running); wait for exit, don't spin.
                if process.poll() is None:
                    time.sleep(0.1)
                    continue
                break
            ready_fds, _, _ = select.select([pipe.fd for pipe in active], [], [], 0.1)
            for pipe in active:
                if pipe.fd in ready_fds:
                    read_ready_pipe(pipe)
    finally:
        if live_reply_file:
            live_reply_file.close()
        if timestamps_file:
            timestamps_file.close()

    return_code = process.wait()
    return_code = settle_teardown_stall(process, stderr_lines, return_code)
    stdout_content = "".join(stdout_lines)
    stderr_content = "".join(stderr_lines)

    return stdout_content, stderr_content, return_code


def _handle_stdout_line(
    line: str,
    clean_ansi: bool,
    stdout_lines: list[str],
    live_reply_file: IO[str] | None,
    timestamps_file: IO[str] | None,
    prev_line_blank: bool,
    suppress_output: bool,
) -> bool:
    """Record one stdout line and return the next paragraph-boundary state."""
    if clean_ansi:
        line = strip_ansi(line)
    stdout_lines.append(line)
    if live_reply_file:
        if timestamps_file and prev_line_blank and line.strip():
            entry = {
                "byte_offset": live_reply_file.tell(),
                "timestamp": datetime.now(tz=UTC).isoformat(),
            }
            timestamps_file.write(json.dumps(entry) + "\n")
            timestamps_file.flush()
        prev_line_blank = not line.strip()
        live_reply_file.write(line)
        live_reply_file.flush()
    if not suppress_output:
        print(line, end="", flush=True)
    return prev_line_blank
