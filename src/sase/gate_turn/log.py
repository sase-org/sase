"""Bounded live-output log for a gate turn's approved command execution."""

from __future__ import annotations

from sase.plan_chain import (
    agent_session_role_value,
)

import json
import os
import subprocess
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sase.axe.run_agent_helpers_artifacts import update_meta_fields
from sase.core.runner_slots import QUEUE_WEIGHT_ERROR, valid_queue_weight
from sase.logs._bounded import DEFAULT_MAX_BYTES, append_bytes_locked, log_file_lock

GATE_TURN_LOG_FILENAME = "gate.log"


def _gate_turn_log_path(artifacts_dir: str) -> Path:
    """Return the live-output log path for a gate turn's artifacts dir."""
    return Path(artifacts_dir) / GATE_TURN_LOG_FILENAME


def _append_gate_turn_log_text(artifacts_dir: str, text: str) -> None:
    """Append *text* to a gate turn's bounded live-output log.

    Producers that already own their output in memory flush through this
    shared bounded-log primitive, the same pattern the proc store's own
    ``append_proc_log_text`` uses.
    """
    if not text:
        return
    path = _gate_turn_log_path(artifacts_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    with log_file_lock(path):
        append_bytes_locked(
            path,
            text.encode("utf-8"),
            max_bytes=DEFAULT_MAX_BYTES,
            truncate_oversized=True,
        )


def append_gate_turn_log_text(artifacts_dir: str, text: str) -> None:
    """Append text to a gate turn's bounded live-output log."""

    _append_gate_turn_log_text(artifacts_dir, text)


@dataclass(frozen=True)
class _GateTurnExecutionCallbacks:
    """The three ``execute_gate_selection`` callbacks bound to one gate turn."""

    on_command_start: Callable[[str, str, str, tuple[str, ...]], None]
    on_output_line: Callable[[str, str, str, str], None]
    on_process_state: Callable[[subprocess.Popen[bytes], bool], None]

    def as_kwargs(self) -> dict[str, Callable[..., None]]:
        """Return this binding as ``execute_gate_selection`` keyword arguments."""
        return {
            "on_command_start": self.on_command_start,
            "on_output_line": self.on_output_line,
            "on_process_state": self.on_process_state,
        }


def bind_gate_turn_execution_callbacks(
    artifacts_dir: str,
) -> _GateTurnExecutionCallbacks:
    """Bind gate.log streaming and pid recording for one gate turn's execution.

    ``on_command_start`` writes a ``$ commands/cleanup``-style header so an AND
    branch's multiple commands read as one attributable stream;
    ``on_output_line`` appends each line, tagging stderr; ``on_process_state``
    records the running command pid while the decision-run identity remains
    available for guard checks. Cancel applies only before execution is accepted;
    stop an accepted decision with an explicit kill of its gate member.
    """

    def on_command_start(
        _scope: str, _target_id: str, _label: str, argv: tuple[str, ...]
    ) -> None:
        _claim_gate_turn_execution_capacity(artifacts_dir)
        _append_gate_turn_log_text(artifacts_dir, f"$ {argv[0]}\n")

    def on_output_line(_scope: str, _target_id: str, stream: str, line: str) -> None:
        prefix = "! " if stream == "stderr" else ""
        _append_gate_turn_log_text(artifacts_dir, f"{prefix}{line}\n")

    def on_process_state(process: subprocess.Popen[bytes], started: bool) -> None:
        if started:
            from sase.core.process_identity import process_identity_token

            update_meta_fields(
                artifacts_dir,
                {
                    "pid": process.pid,
                    "process_identity": process_identity_token(process.pid),
                },
            )

    return _GateTurnExecutionCallbacks(
        on_command_start=on_command_start,
        on_output_line=on_output_line,
        on_process_state=on_process_state,
    )


def _read_gate_turn_meta(artifacts_dir: str) -> dict[str, Any]:
    try:
        with open(
            Path(artifacts_dir) / "agent_meta.json",
            encoding="utf-8",
        ) as f:
            loaded = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _gate_turn_queue_weight(meta: dict[str, Any]) -> float:
    if meta.get("queue_weight_invalid") is True:
        raise RuntimeError(
            "Invalid queue_weight in gate turn metadata: "
            f"{QUEUE_WEIGHT_ERROR}; got {meta.get('queue_weight')!r}."
        )
    if "queue_weight" not in meta:
        return 1.0
    queue_weight = valid_queue_weight(
        meta.get("queue_weight"),
        explicit=meta.get("queue_weight_explicit") is True,
    )
    if queue_weight is None:
        raise RuntimeError(
            "Invalid queue_weight in gate turn metadata: "
            f"{QUEUE_WEIGHT_ERROR}; got {meta.get('queue_weight')!r}."
        )
    return queue_weight


def _is_real_pending_gate_turn(meta: dict[str, Any]) -> bool:
    return (
        agent_session_role_value(meta) == "gate"
        and isinstance(meta.get("gate_id"), str)
        and bool(str(meta.get("gate_id") or "").strip())
        and meta.get("gate_state") == "pending"
    )


def _gate_turn_process_identity_fields() -> dict[str, Any]:
    """Stamp this process as the gate's live process and its decision run.

    ``pid``/``process_identity`` track whatever the gate is running right now
    and are overwritten with each option command's pid. The
    ``gate_decision_*`` pair is never overwritten by ``on_process_state``, so
    kill paths can still recognize the decision run itself and refuse to
    signal it unless the kill targets this gate.
    """
    from sase.core.process_identity import process_identity_token

    pid = os.getpid()
    identity = process_identity_token(pid)
    return {
        "pid": pid,
        "process_identity": identity,
        "gate_decision_pid": pid,
        "gate_decision_identity": identity,
    }


def _write_gate_turn_execution_meta(
    artifacts_dir: str,
    meta: dict[str, Any],
    fields: dict[str, Any],
) -> None:
    meta.update(fields)
    update_meta_fields(artifacts_dir, fields)
    if "gate_decision_pid" in fields and "gate_decision_identity" in fields:
        _record_gate_decision_pid(artifacts_dir, meta)


def gate_decision_pid_record_path(pid: int) -> Path:
    """Return the bounded home index entry for one decision process."""
    from sase.core.paths import sase_home

    return sase_home() / "gate_decision_pids" / f"{pid}.json"


def _record_gate_decision_pid(artifacts_dir: str, meta: dict[str, Any]) -> None:
    pid = meta.get("gate_decision_pid")
    identity = meta.get("gate_decision_identity")
    gate_id = meta.get("gate_id")
    if (
        isinstance(pid, bool)
        or not isinstance(pid, int)
        or pid <= 1
        or not isinstance(identity, str)
        or not isinstance(gate_id, str)
        or not gate_id
    ):
        return
    path = gate_decision_pid_record_path(pid)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(
                {
                    "pid": pid,
                    "identity": identity,
                    "gate_id": gate_id,
                    "artifacts_dir": str(Path(artifacts_dir).resolve()),
                },
                handle,
                sort_keys=True,
            )
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def _claim_gate_turn_execution_capacity(artifacts_dir: str) -> None:
    """Acquire runner-slot capacity for this gate, or proceed unclaimed.

    One locked claim attempt is enough: a free slot still transfers
    atomically so a follow-up coder can inherit it, but a blocked decision
    must not wait. Gate option commands are short trusted host work; the
    heavy successor already queues through ``wait_for_runner_slot``.
    """
    meta = _read_gate_turn_meta(artifacts_dir)
    if not _is_real_pending_gate_turn(meta):
        return

    queue_weight = _gate_turn_queue_weight(meta)

    timestamp = Path(artifacts_dir).name
    cl_name = (
        str(meta.get("cl_name") or meta.get("patch_name") or meta.get("name") or "")
        or "gate"
    )
    run_started_at = datetime.now(UTC).isoformat()

    def claim() -> str:
        _write_gate_turn_execution_meta(
            artifacts_dir,
            meta,
            {
                **_gate_turn_process_identity_fields(),
                "gate_state": "settling",
                "run_started_at": run_started_at,
            },
        )
        return run_started_at

    from sase.axe.run_agent_wait_slots import try_claim_runner_slot_without_parking

    started = try_claim_runner_slot_without_parking(
        artifacts_dir,
        cl_name,
        timestamp,
        meta,
        wait_runners=None,
        wait_priority=None,
        queue_weight=queue_weight,
        queue_weight_explicit=meta.get("queue_weight_explicit") is True,
        claim=claim,
    )
    if started is None:
        _write_gate_turn_execution_meta(
            artifacts_dir,
            meta,
            _gate_turn_process_identity_fields(),
        )


def gate_turn_output_tail(artifacts_dir: str, *, lines: int = 200) -> str:
    """Return the newest retained lines of a gate turn's live-output log."""
    from sase.axe.state import read_tail_seek

    return read_tail_seek(_gate_turn_log_path(artifacts_dir), lines)


__all__ = [
    "GATE_TURN_LOG_FILENAME",
    "append_gate_turn_log_text",
    "bind_gate_turn_execution_callbacks",
    "gate_turn_output_tail",
]
