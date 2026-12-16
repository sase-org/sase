"""Trusted execution primitives shared by gate options and gate actions.

Every gate command — the terminal ones an option runs and the repeatable ones
an action runs — goes through :func:`run_owned_command`, so both share one
trust model: the command's hash is re-verified against the reviewed envelope,
it is started with ``shell=False`` against the descriptor it was hashed from,
and reviewer input reaches it as canonical JSON on stdin and never through
``argv``. A gate command runs inside the answering proc's lifetime but never
inherits its operation sidecar contract, so nested ``sase`` subcommands behave
as if run outside any proc. See :func:`_exec_target` for how that descriptor becomes an argv[0]
on platforms without ``/proc``.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

from sase.notification_gates.durability import atomic_write_json, canonical_json_bytes
from sase.notification_gates.models import GATE_RESPONSE_SCHEMA_VERSION, GateError
from sase.notification_gates.paths import open_regular_nofollow, owned_resource_path

_PROC_FD_DIR = Path("/proc/self/fd")

#: Marker exported into every owned gate command's environment so the
#: ``sase run`` ingress can classify automation launches as generated.
#: ``sase run`` is the only human entry point automation can reach, so the
#: check lives there rather than in the central store helper (a daemon
#: restarted from inside a gate command would otherwise inherit the marker
#: across a proc boundary and silently drop human mobile/Telegram rows).
GATE_COMMAND_ENV = "SASE_GATE_COMMAND"

#: Inherited checkout exported into ``inherit`` gate-turn commands so
#: ``sase bead close`` can guard against the tree the gate turn inherits
#: instead of the routed owner's primary workspace. Never exported for
#: ``release`` policy or non-turn gates; the cwd stays the bundle directory.
GATE_WORKSPACE_ENV = "SASE_GATE_WORKSPACE_DIR"


def run_owned_command(
    bundle_path: Path,
    command_argv: tuple[str, ...],
    *,
    expected_hash: str,
    input_data: object,
    on_output_line: Callable[[str, str], None] | None = None,
    on_process_state: Callable[[subprocess.Popen[bytes], bool], None] | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """Run one hash-verified bundle command with JSON input on its stdin."""
    command_path = owned_resource_path(bundle_path, command_argv[0])
    command_fd = open_regular_nofollow(command_path)
    try:
        if _sha256_fd(command_fd) != expected_hash:
            raise GateError(
                "hash_mismatch",
                command_argv[0],
                "command changed before execution",
            )
        os.lseek(command_fd, 0, os.SEEK_SET)
        argv, pass_fds = _exec_target(command_fd, command_path, command_argv)
        try:
            from sase.agent.env_hygiene import scrub_proc_operation_sidecar_env

            command_env = {**os.environ}
            scrub_proc_operation_sidecar_env(command_env)
            command_env[GATE_COMMAND_ENV] = "1"
            _apply_gate_turn_command_env(bundle_path, command_env)
            if on_output_line is not None:
                return _run_command_streaming(
                    argv,
                    input_data=canonical_json_bytes(input_data) + b"\n",
                    cwd=bundle_path,
                    pass_fds=pass_fds,
                    env=command_env,
                    on_output_line=on_output_line,
                    on_process_state=on_process_state,
                )
            return subprocess.run(
                argv,
                input=canonical_json_bytes(input_data) + b"\n",
                capture_output=True,
                cwd=bundle_path,
                env=command_env,
                pass_fds=pass_fds,
                shell=False,
                check=False,
            )
        except OSError as exc:
            if exc.errno == errno.ENOEXEC:
                raise GateError(
                    "command_not_executable",
                    command_argv[0],
                    f"cannot start command: {exc}; command resources run "
                    "without a shell and must start with a '#!' interpreter "
                    "line (for example '#!/bin/sh') or be a native executable",
                ) from exc
            raise GateError(
                "command_start_failed",
                command_argv[0],
                f"cannot start command: {exc}",
            ) from exc
    finally:
        os.close(command_fd)


def _apply_gate_turn_command_env(bundle_path: Path, env: dict[str, str]) -> None:
    """Add the gate-turn contract to a turn-backed command's environment.

    A turn-backed command is gate-owned: it carries the gate-run marker and
    never the launch scratch key of whichever agent answered or created the
    gate, so killing that agent cannot reach it. An ``inherit`` turn also
    exports its inherited checkout. A bundle with no gate turn (an ordinary
    gate) gets neither.
    """
    record = _gate_turn_for_bundle(bundle_path)
    if record is None:
        return
    from sase.agent.env_hygiene import mark_gate_run_env

    # The turn was found by this id: a bundle's request id is its gate id.
    mark_gate_run_env(env, bundle_path.name)
    inherited = _gate_inherited_workspace_dir(record)
    if inherited is not None:
        env[GATE_WORKSPACE_ENV] = str(inherited)


def _gate_turn_for_bundle(bundle_path: Path) -> Any | None:
    """Return the gate turn backing *bundle_path*, or ``None`` on any miss."""
    try:
        request_id = bundle_path.name
        if not request_id:
            return None
        from sase.gate_turn.store import find_gate_turn_by_gate_id

        return find_gate_turn_by_gate_id(None, request_id)
    except Exception:
        return None


def _gate_inherited_workspace_dir(record: Any) -> Path | None:
    """Return the checkout an ``inherit`` gate turn inherits, if resolvable.

    Any failure (``release`` policy, missing meta, non-directory value)
    returns ``None`` so the caller falls back to the primary workspace.
    """
    try:
        if record.workspace_policy != "inherit":
            return None
        artifacts = Path(record.artifacts_dir).expanduser()
        meta_path = artifacts / "agent_meta.json"
        try:
            import json

            data = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        raw = data.get("workspace_dir")
        if not isinstance(raw, str) or not raw:
            return None
        candidate = Path(raw).expanduser()
        try:
            if not candidate.is_dir():
                return None
        except OSError:
            return None
        return candidate
    except Exception:
        return None


def _exec_target(
    command_fd: int, command_path: Path, command_argv: tuple[str, ...]
) -> tuple[tuple[str, ...], tuple[int, ...]]:
    """Resolve the argv and inherited descriptors one verified command runs with.

    Where ``/proc`` exists the command is exec'd as ``/proc/self/fd/N``, so the
    bytes that run are exactly the bytes that were just hashed and no path is
    resolved a second time. macOS has neither ``/proc`` nor ``fexecve``, so
    there the command runs from its own path, re-checked against the verified
    descriptor's device and inode: a file swapped in after hashing no longer
    names the same inode and is refused rather than executed.
    """
    if _PROC_FD_DIR.is_dir():
        return (f"/proc/self/fd/{command_fd}", *command_argv[1:]), (command_fd,)
    _reject_swapped_command(command_fd, command_path, command_argv[0])
    return (str(command_path), *command_argv[1:]), ()


def _reject_swapped_command(fd: int, path: Path, target: str) -> None:
    """Refuse a path that no longer names the descriptor whose bytes were hashed."""
    verified = os.fstat(fd)
    try:
        current = os.lstat(path)
    except OSError as exc:
        raise GateError(
            "unsafe_file",
            target,
            f"cannot re-check command before execution: {exc}",
        ) from exc
    if (current.st_dev, current.st_ino) != (verified.st_dev, verified.st_ino):
        raise GateError("hash_mismatch", target, "command changed before execution")


def _ignorable_stdin_error(exc: OSError) -> bool:
    """Report whether one stdin error just means the command ignored its input."""
    return isinstance(exc, BrokenPipeError) or exc.errno == errno.EINVAL


def _write_command_stdin(process: subprocess.Popen[bytes], input_data: bytes) -> None:
    """Hand one payload to a command that is free to never read it.

    A command may exit before draining stdin. The buffered writer then raises
    BrokenPipeError from ``flush()`` and, because the payload stays buffered,
    raises it a second time from ``close()``. Both have to be tolerated, exactly
    as ``subprocess.Popen._stdin_write`` does for ``communicate()``.
    """
    assert process.stdin is not None
    try:
        try:
            process.stdin.write(input_data)
            process.stdin.flush()
        except OSError as exc:
            if not _ignorable_stdin_error(exc):
                raise
    finally:
        try:
            process.stdin.close()
        except OSError as exc:
            if not _ignorable_stdin_error(exc):
                raise


def _run_command_streaming(
    argv: tuple[str, ...],
    *,
    input_data: bytes,
    cwd: Path,
    pass_fds: tuple[int, ...],
    env: dict[str, str] | None = None,
    on_output_line: Callable[[str, str], None],
    on_process_state: Callable[[subprocess.Popen[bytes], bool], None] | None,
) -> subprocess.CompletedProcess[bytes]:
    """Run one trusted gate command while streaming both output channels."""
    process = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=cwd,
        env=env,
        pass_fds=pass_fds,
        shell=False,
    )
    if on_process_state is not None:
        on_process_state(process, True)

    stdout_chunks: list[bytes] = []
    stderr_chunks: list[bytes] = []

    def drain(stream: Any, chunks: list[bytes], stream_name: str) -> None:
        for chunk in iter(stream.readline, b""):
            chunks.append(chunk)
            line = chunk.decode("utf-8", errors="replace").rstrip("\r\n")
            if line:
                on_output_line(stream_name, line)

    assert process.stdin is not None
    assert process.stdout is not None
    assert process.stderr is not None
    stdout_thread = threading.Thread(
        target=drain,
        args=(process.stdout, stdout_chunks, "stdout"),
        name=f"sase-gate-stdout-{process.pid}",
        daemon=True,
    )
    stderr_thread = threading.Thread(
        target=drain,
        args=(process.stderr, stderr_chunks, "stderr"),
        name=f"sase-gate-stderr-{process.pid}",
        daemon=True,
    )
    stdout_thread.start()
    stderr_thread.start()
    try:
        try:
            _write_command_stdin(process, input_data)
        except BaseException:
            process.kill()
            raise
        finally:
            returncode = process.wait()
            stdout_thread.join()
            stderr_thread.join()
    finally:
        if on_process_state is not None:
            on_process_state(process, False)
    return subprocess.CompletedProcess(
        argv,
        returncode,
        stdout=b"".join(stdout_chunks),
        stderr=b"".join(stderr_chunks),
    )


def reject_command_terminal_state(
    response_path: Path,
    cancellation_path: Path,
    *,
    target: str,
) -> None:
    """Refuse a command that wrote a terminal file, and remove what it wrote."""
    if not response_path.exists() and not cancellation_path.exists():
        return
    _remove_untrusted_terminal(response_path)
    _remove_untrusted_terminal(cancellation_path)
    raise GateError(
        "terminal_state_changed",
        target,
        "command may not create response.json or cancellation.json",
    )


def _remove_untrusted_terminal(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.is_dir():
        shutil.rmtree(path)


def decode_json_result(value: bytes) -> Any:
    """Decode one command's stdout as a single JSON value."""
    return json.loads(value)


def decode_output(value: bytes, *, limit: int = 16_384) -> str:
    """Render bounded command output for an error record."""
    return value[:limit].decode("utf-8", errors="replace").strip()


def validate_json_instance(value: object, schema: dict[str, Any], target: str) -> None:
    """Validate one JSON value against a declared schema, or raise."""
    try:
        from jsonschema import Draft202012Validator  # type: ignore[import-untyped]

        Draft202012Validator(schema).validate(value)
    except Exception as exc:
        raise GateError("schema_validation_failed", target, str(exc)) from exc


def record_execution_error(
    bundle_path: Path,
    *,
    option_id: str,
    code: str,
    message: str,
    source: str,
    returncode: int | None = None,
    stdout: str | None = None,
    stderr: str | None = None,
    stage: str | None = None,
    attempt_id: str | None = None,
    outcome_id: str | None = None,
) -> str:
    """Write one diagnosable failure record a reviewer can read with ``d``.

    Returns the written file's path relative to *bundle_path*, so a caller
    that also records a durable failure outcome
    (:func:`sase.notification_gates.failure_outcome.record_failure_outcome`)
    can reference this same record as ``error_record`` instead of writing a
    second one for the same failure.
    """
    errors = bundle_path / "errors"
    filename = f"{time.time_ns()}-{uuid4().hex}.json"
    payload = {
        "schema_version": GATE_RESPONSE_SCHEMA_VERSION,
        "option_id": option_id,
        "code": code,
        "message": message,
        "source": source,
        "returncode": returncode,
        "stdout": stdout,
        "stderr": stderr,
        "stage": stage,
        "attempt_id": attempt_id,
        "outcome_id": outcome_id,
        "created_at_unix": time.time(),
    }
    atomic_write_json(errors / filename, payload)
    return f"errors/{filename}"


@contextmanager
def recorded_rejection(
    bundle_path: Path, option_id: str, source: str
) -> Iterator[None]:
    """Write a pre-execution rejection to ``errors/`` before it propagates.

    Input-schema, bounds, feedback, and adapter-selection failures all happen
    before the first command runs, so without this they leave no trace and a
    reviewer pressing ``d`` sees nothing at all.

    Every rejection is recorded, not only :class:`GateError`: an adapter
    rejects with its own type -- the plan adapter raises
    ``PlanApprovalValidationError`` from ``validate_edited_resource`` -- and a
    narrower clause let exactly those rejections reach the reviewer with an
    empty ``errors/``. The exception itself propagates unchanged so callers
    that discriminate on the adapter's own type still can.
    """
    try:
        yield
    except Exception as exc:
        record_execution_error(
            bundle_path,
            option_id=option_id,
            code=exc.code if isinstance(exc, GateError) else "adapter_rejected",
            message=str(exc),
            source=source,
        )
        raise


def _sha256_fd(fd: int) -> str:
    digest = hashlib.sha256()
    os.lseek(fd, 0, os.SEEK_SET)
    while True:
        block = os.read(fd, 1024 * 1024)
        if not block:
            break
        digest.update(block)
    return digest.hexdigest()


__all__ = [
    "GATE_COMMAND_ENV",
    "GATE_WORKSPACE_ENV",
    "decode_json_result",
    "decode_output",
    "record_execution_error",
    "recorded_rejection",
    "reject_command_terminal_state",
    "run_owned_command",
    "validate_json_instance",
]
