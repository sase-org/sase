"""Idempotent executor for detached file-hook batches."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import time
from typing import Any
from uuid import NAMESPACE_URL, uuid4, uuid5

from sase.core.paths import sase_subdir
from sase.core.time import get_timezone
from sase.file_hooks.audit import FILE_HOOK_STATE_DIRS
from sase.file_hooks.engine import BATCH_SCHEMA_VERSION
from sase.notifications.models import Notification
from sase.notifications.senders import upsert_notification_or_reopen
from sase.notifications.store import reconcile_notification_rows
from sase.sdd.agent_urls import valid_agent_url

_RETENTION_SECONDS = 30 * 24 * 60 * 60

_NOTIFICATION_SENDER = "file-hooks"

_SUCCESS_DEDUP_PREFIX = f"{_NOTIFICATION_SENDER}:ok:"

_FAILURE_DEDUP_PREFIX = f"{_NOTIFICATION_SENDER}:failed:"

_SIGNATURE_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    from sase.core.atomic_json import write_text_atomic as _shared_write_text_atomic

    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    _shared_write_text_atomic(path, text, mkdir_parents=False, sync_parent=True)


def _load_batch(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as stream:
        payload = json.load(stream)
    if not isinstance(payload, dict):
        raise ValueError("file-hook batch must be a JSON object")
    if payload.get("schema_version") != BATCH_SCHEMA_VERSION:
        raise ValueError(
            f"unsupported file-hook batch schema {payload.get('schema_version')!r}"
        )
    if not isinstance(payload.get("runs"), list):
        raise ValueError("file-hook batch has no runs list")
    return payload


def _pid_is_alive(pid: object) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except (OSError, ValueError):
        return False
    return True


def _claim_batch(path: Path) -> dict[str, Any] | None:
    lock_path = path.with_suffix(f"{path.suffix}.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        payload = _load_batch(path)
        if payload.get("status") == "finished":
            return None
        if payload.get("status") == "running" and _pid_is_alive(
            payload.get("runner_pid")
        ):
            return None
        payload["status"] = "running"
        payload["runner_pid"] = os.getpid()
        payload.setdefault("started_at", _now_iso())
        _atomic_write_json(path, payload)
        return payload


def _now_iso() -> str:
    from datetime import datetime

    return datetime.now(get_timezone()).isoformat()


def _run_log_path(batch_id: str, index: int, hook_name: str) -> Path:
    safe_hook = "".join(
        char if char.isalnum() or char in "-_" else "_" for char in hook_name
    )
    path = sase_subdir("file_hooks") / "runs"
    path.mkdir(parents=True, exist_ok=True)
    return path / f"{batch_id}-{index:04d}-{safe_hook}.log"


def _write_run_log(
    path: Path,
    *,
    command_line: str,
    cwd: str,
    output: str,
    outcome: str,
    project: str | None = None,
    agent_url: str | None = None,
) -> None:
    path.write_text(
        "\n".join(
            [
                f"command: {command_line}",
                f"cwd: {cwd}",
                f"project: {project if project is not None else '-'}",
                *([f"agent_url: {agent_url}"] if agent_url else []),
                f"outcome: {outcome}",
                "",
                output,
            ]
        ),
        encoding="utf-8",
    )


def _exported_hook_project(run: dict[str, Any]) -> str | None:
    """Return the project name to export, or None when it must stay unset."""
    # ``.get`` so a batch written by an older sase still runs.
    raw = run.get("project")
    if not isinstance(raw, str):
        return None
    if not raw.strip() or raw.strip() == "unknown":
        return None
    return raw


def _exported_hook_agent(run: dict[str, Any]) -> tuple[str | None, str | None]:
    """Only a named run may export a URL. Older batches can lack either key."""
    name = run.get("agent_name")
    if not isinstance(name, str) or not name.strip() or "\x00" in name:
        return None, None
    return name.strip(), valid_agent_url(run.get("agent_url"))


def _hook_identity(run: dict[str, Any]) -> str:
    """Return the identity one hook's notification rows are keyed on.

    Hook names are unique within the effective config, but a repo-local hook
    is only unique within its repository, so local hooks add their project.
    """
    hook_name = str(run["hook_name"])
    # ``.get`` so a batch written by an older sase still runs.
    layer = str(run.get("source_layer") or "unknown")
    if layer != "local":
        return f"{layer}:{hook_name}"
    scope = run.get("project") or run.get("repo_root") or "-"
    return f"{layer}:{scope}:{hook_name}"


def _failure_signature(exit_code: int | None, failure: str | None) -> str:
    """Return the stable signature that repeats of one failure share."""
    if failure is None:
        return f"exit {exit_code}"
    if failure.startswith("timeout after"):
        return "timeout"
    if failure.startswith("exit "):
        return failure
    return _SIGNATURE_NUMBER_RE.sub("N", failure)


def _dedup_digest(*parts: str) -> str:
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:16]


def _success_dedup_key(run: dict[str, Any]) -> str:
    """Return the dedup key of one hook's single silent success row."""
    return f"{_SUCCESS_DEDUP_PREFIX}{_dedup_digest(_hook_identity(run))}"


def _failure_dedup_key(
    run: dict[str, Any], *, exit_code: int | None, failure: str | None
) -> str:
    """Return the dedup key shared by repeats of one hook failure."""
    signature = _failure_signature(exit_code, failure)
    return f"{_FAILURE_DEDUP_PREFIX}{_dedup_digest(_hook_identity(run), signature)}"


def _notify_run(
    run: dict[str, Any],
    *,
    command_line: str,
    duration_seconds: float,
    exit_code: int | None,
    failure: str | None,
    log_path: Path,
) -> None:
    hook_name = str(run["hook_name"])
    basename = Path(str(run["rel_path"])).name
    failed = failure is not None or exit_code not in (0,)
    timestamp = _now_iso()
    notes = [
        (
            f"❌ {hook_name} failed: {basename}"
            if failed
            else f"✅ {hook_name}: {basename}"
        ),
        f"hook: {hook_name}",
        f"command: {command_line}",
        f"file: {run['rel_path']}",
        f"operation: {run['op']}",
        # ``.get`` so a batch written by an older sase still runs.
        f"project: {run.get('project') or '-'}",
        f"repository: {run['repo_kind']}",
        # ``.get`` so a batch written before agent attribution existed still
        # executes and notifies.
        f"agent: {run.get('agent_name') or '-'}",
        f"duration: {duration_seconds:.3f}s",
        f"exit code: {exit_code if exit_code is not None else failure}",
    ]
    if not failed:
        _refresh_success_row(run, notes=notes, timestamp=timestamp, log_path=log_path)
        return
    notification = Notification(
        id=str(uuid4()),
        timestamp=timestamp,
        sender=_NOTIFICATION_SENDER,
        icon="❌",
        notes=notes,
        files=[str(log_path)],
        tags=["file-hooks", hook_name],
        action="ViewErrorReport",
        action_data={"error_report_path": str(log_path)},
        dedup_key=_failure_dedup_key(run, exit_code=exit_code, failure=failure),
    )
    # Identical notes coalesce through the store guard, so a hook failing the
    # same way on every save of one file adds one +1 per coalesce window.
    upsert_notification_or_reopen(
        notification,
        plus_one_note=f"❌ {basename}: {failure or f'exit {exit_code}'}",
    )


def _refresh_success_row(
    run: dict[str, Any],
    *,
    notes: list[str],
    timestamp: str,
    log_path: Path,
) -> None:
    """Create or refresh the hook's one silent success row in place.

    A stable row id plus the field-scoped reconcile write refreshes the notes
    and log link of the existing row: no new row, no +1 growth, no toast, and
    no unread count. A user dismissal of the row stays as it is on disk.
    """
    hook_name = str(run["hook_name"])
    dedup_key = _success_dedup_key(run)
    notification = Notification(
        id=str(uuid5(NAMESPACE_URL, f"sase:{dedup_key}")),
        timestamp=timestamp,
        sender=_NOTIFICATION_SENDER,
        icon="✅",
        notes=[*notes, f"last success: {timestamp}"],
        files=[str(log_path)],
        tags=["file-hooks", hook_name],
        silent=True,
        dedup_key=dedup_key,
    )
    reconcile_notification_rows([notification], refresh_files=True)


def _local_run_blocked(run: dict[str, Any]) -> str | None:
    """Return a skip reason when a local run lost trust, else None.

    The detached runner independently resolves trust; a dispatch-time
    boolean or prefiltered mapping is never authority. User/overlay runs
    (non-local source) proceed. An explicitly local run must carry provenance
    whenever the authoritative flag is enabled.
    """
    if run.get("source_layer") != "local":
        return None
    try:
        from sase.config.local_trust_enforcement import (
            is_local_command_trust_enabled,
        )

        if not is_local_command_trust_enabled():
            return None
    except Exception:
        return "local file hook skipped without current trust"
    descriptor = run.get("trust")
    if descriptor is None:
        return "local file hook skipped without current trust"
    if not isinstance(descriptor, dict):
        return "local file hook skipped without current trust"
    try:
        from sase.config.local_trust_enforcement import validate_trust_descriptor

        if validate_trust_descriptor(descriptor):
            return None
    except Exception:
        return "local file hook skipped without current trust"
    config_path = (
        descriptor.get("config_path") if isinstance(descriptor, dict) else None
    )
    if isinstance(config_path, str) and config_path:
        return (
            f"local file hook skipped without current trust (config "
            f"{config_path}); run `sase config trust allow {config_path}` "
            "after review"
        )
    return "local file hook skipped without current trust"


def _execute_run(batch_id: str, run: dict[str, Any]) -> dict[str, Any]:
    index = int(run["index"])
    hook_name = str(run["hook_name"])
    blocked_reason = _local_run_blocked(run)
    if blocked_reason is not None:
        log_path = _run_log_path(batch_id, index, hook_name)
        _write_run_log(
            log_path,
            command_line=str(run.get("command", "")),
            cwd=str(run.get("repo_root", "")),
            output=blocked_reason + "\n",
            outcome="skipped without current trust",
            project=_exported_hook_project(run),
        )
        return {
            **run,
            "status": "finished",
            "finished_at": _now_iso(),
            "duration_seconds": 0.0,
            "exit_code": None,
            "failure": blocked_reason,
            "log_path": str(log_path),
        }
    command_line = f"{run['command']} {shlex.quote(str(run['abs_path']))}"
    log_path = _run_log_path(batch_id, index, hook_name)
    started = time.monotonic()
    exit_code: int | None = None
    failure: str | None = None
    output = ""
    hook_project = _exported_hook_project(run)
    hook_agent, hook_agent_url = _exported_hook_agent(run)
    child_env = os.environ.copy()
    child_env.pop("SASE_FILE_HOOK_PROJECT", None)
    # Older batches may lack either key, and a replay must never inherit
    # the parent environment: only the persisted pair is exported.
    child_env.pop("SASE_FILE_HOOK_AGENT", None)
    child_env.pop("SASE_FILE_HOOK_AGENT_URL", None)
    if hook_project is not None:
        child_env["SASE_FILE_HOOK_PROJECT"] = hook_project
    if hook_agent is not None:
        child_env["SASE_FILE_HOOK_AGENT"] = hook_agent
        if hook_agent_url is not None:
            child_env["SASE_FILE_HOOK_AGENT_URL"] = hook_agent_url
    try:
        completed = subprocess.run(
            command_line,
            shell=True,
            cwd=str(run["repo_root"]),
            env=child_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=float(run["timeout_seconds"]),
            check=False,
        )
        exit_code = completed.returncode
        output = completed.stdout or ""
        if exit_code != 0:
            failure = f"exit {exit_code}"
    except subprocess.TimeoutExpired as exc:
        failure = f"timeout after {run['timeout_seconds']}s"
        stdout = exc.stdout.decode() if isinstance(exc.stdout, bytes) else exc.stdout
        stderr = exc.stderr.decode() if isinstance(exc.stderr, bytes) else exc.stderr
        output = (stdout or "") + (stderr or "")
    except Exception as exc:
        failure = f"spawn error: {exc}"
        output = f"{type(exc).__name__}: {exc}\n"

    duration = time.monotonic() - started
    _write_run_log(
        log_path,
        command_line=command_line,
        cwd=str(run["repo_root"]),
        output=output,
        outcome=failure or "success",
        project=hook_project,
        agent_url=hook_agent_url,
    )
    _notify_run(
        run,
        command_line=command_line,
        duration_seconds=duration,
        exit_code=exit_code,
        failure=failure,
        log_path=log_path,
    )
    return {
        **run,
        "status": "finished",
        "finished_at": _now_iso(),
        "duration_seconds": duration,
        "exit_code": exit_code,
        "failure": failure,
        "log_path": str(log_path),
    }


def _prune_file_hook_state(
    *,
    now: float | None = None,
    retention_seconds: float = _RETENTION_SECONDS,
) -> list[Path]:
    """Remove audit files older than the retention window."""
    cutoff = (time.time() if now is None else now) - retention_seconds
    removed: list[Path] = []
    root = sase_subdir("file_hooks")
    for dirname in FILE_HOOK_STATE_DIRS:
        directory = root / dirname
        if not directory.is_dir():
            continue
        for path in directory.iterdir():
            try:
                if path.is_file() and path.stat().st_mtime < cutoff:
                    path.unlink()
                    removed.append(path)
            except OSError:
                continue
    return removed


def execute_batch(batch_path: str | Path) -> int:
    """Run every unfinished entry in a claimed batch exactly once per state."""
    path = Path(batch_path).expanduser().resolve()
    try:
        _prune_file_hook_state()
        payload = _claim_batch(path)
    except Exception as exc:
        print(f"file-hook batch error: {exc}")
        return 1
    if payload is None:
        return 0

    batch_id = str(payload["batch_id"])
    runs = payload["runs"]
    for index, raw_run in enumerate(runs):
        if not isinstance(raw_run, dict):
            continue
        if raw_run.get("status") == "finished":
            continue
        try:
            finished_run = _execute_run(batch_id, raw_run)
        except Exception as exc:
            finished_run = {
                **raw_run,
                "status": "finished",
                "finished_at": _now_iso(),
                "failure": f"runner error: {exc}",
            }
        runs[index] = finished_run
        _atomic_write_json(path, payload)

    payload["status"] = "finished"
    payload["finished_at"] = _now_iso()
    payload.pop("runner_pid", None)
    _atomic_write_json(path, payload)
    return 0


__all__ = ["execute_batch"]
