"""Shared low-level helpers used by the ``sase update`` sub-handlers."""

from __future__ import annotations

from collections.abc import Callable
from inspect import Parameter, signature
import json
import os
from typing import Any

from rich.console import Console

from sase.completion.install import CompletionRefreshReport
from sase.dev_update import DevUpdatePlan, DevUpdateResult
from sase.dev_update.code_swap_lock import CodeSwapWait
from sase.dev_update.models import DevCommandRunner, OutputSink
from sase.dev_update.progress import is_active_progress
from sase.main.update_restart import restart_gateway_after_update
from sase.main.update_types import (
    UPDATE_JSON_SCHEMA_VERSION,
    ClockFn,
    ExecuteDevFn,
    PlanDevFn,
    RestartInfo,
    RunUvFn,
)
from sase.update_progress import NULL_PROGRESS, UpdateProgress
from sase.update_progress.session import UpdateProgressSession
from sase.uv_tool.runner import UvChangeSet
from sase.uv_tool.detect import UvToolInstall
from sase.uv_tool.errors import UvToolError
from sase.uv_tool.receipt import ToolReceipt
from sase.uv_tool.render import render_uv_tool_error
from sase.version.inventory import VersionPackageRecord


def fail_update(
    error: UvToolError, *, as_json: bool, err: Console, log_path: str | None = None
) -> int:
    if as_json:
        print(
            json.dumps(
                {
                    "schema_version": UPDATE_JSON_SCHEMA_VERSION,
                    "error": str(error),
                    "log_path": log_path,
                },
                indent=2,
                sort_keys=True,
            )
        )
    else:
        render_uv_tool_error(str(error), console=err)
        if log_path is not None:
            err.print(f"Full log: {log_path}", style="dim")
    return 1


def tool_python(install: UvToolInstall) -> str:
    executable = "python.exe" if os.name == "nt" else "python"
    scripts_dir = "Scripts" if os.name == "nt" else "bin"
    return str(install.sase_dir / scripts_dir / executable)


def _callable_accepts_keyword(fn: Any, name: str) -> bool:
    try:
        params = signature(fn).parameters.values()
    except (TypeError, ValueError):
        return False
    for param in params:
        if param.kind is Parameter.VAR_KEYWORD:
            return True
        if param.name == name and param.kind in (
            Parameter.KEYWORD_ONLY,
            Parameter.POSITIONAL_OR_KEYWORD,
        ):
            return True
    return False


def call_plan_dev_update(
    fn: PlanDevFn,
    records: tuple[VersionPackageRecord, ...] | list[VersionPackageRecord],
    *,
    host_record: VersionPackageRecord,
    receipt: ToolReceipt | None,
    tool_python: str,
    stale_core_record: VersionPackageRecord | None = None,
    progress: UpdateProgress = NULL_PROGRESS,
) -> DevUpdatePlan:
    kwargs: dict[str, Any] = {"host_record": host_record, "receipt": receipt}
    if _callable_accepts_keyword(fn, "tool_python"):
        kwargs["tool_python"] = tool_python
    if _callable_accepts_keyword(fn, "stale_core_record"):
        kwargs["stale_core_record"] = stale_core_record
    # Forwarded only when a session is active and the fake accepts it, so
    # existing plan fakes keep working unchanged.
    if is_active_progress(progress) and _callable_accepts_keyword(fn, "progress"):
        kwargs["progress"] = progress
    return fn(records, **kwargs)


def call_execute_dev_update(
    fn: ExecuteDevFn,
    plan: DevUpdatePlan,
    *,
    run: DevCommandRunner,
    clock: ClockFn | None = None,
    progress: UpdateProgress = NULL_PROGRESS,
    wait: CodeSwapWait | None = None,
) -> DevUpdateResult:
    """Run the dev-update backend, forwarding progress when it is observed."""
    kwargs: dict[str, Any] = {}
    if clock is not None and _callable_accepts_keyword(fn, "clock"):
        kwargs["clock"] = clock
    # Forwarded only when a session is active and the fake accepts it, so
    # existing execute fakes keep working unchanged.
    if is_active_progress(progress) and _callable_accepts_keyword(fn, "progress"):
        kwargs["progress"] = progress
    if wait is not None and _callable_accepts_keyword(fn, "wait"):
        kwargs["wait"] = wait
    return fn(plan, run=run, **kwargs)


def call_run_uv(
    fn: RunUvFn,
    argv: list[str],
    *,
    on_output: OutputSink | None = None,
) -> UvChangeSet:
    """Run a uv argv, streaming output lines when a session is active."""
    # Forwarded only when a session is active and the fake accepts it, so
    # existing run fakes keep working unchanged.
    if on_output is not None and _callable_accepts_keyword(fn, "on_output"):
        return fn(argv, on_output=on_output)
    return fn(argv)


ProgressSessionFactory = Callable[..., UpdateProgressSession]
"""Build the progress session for one update run.

Called as ``factory(err=err, as_json=..., quiet=..., verbose=...)``. Tests
inject a prebuilt session (for example with a fake clock or ``log_dir``)
via ``lambda **kwargs: session``.
"""


INSPECT_STEP_ID = "inspect"
INSPECT_STEP_TITLE = "Inspect install"
RESTART_STEP_ID = "restart"
RESTART_STEP_TITLE = "Restart scheduler"
GATEWAY_RESTART_STEP_ID = "gateway_restart"
GATEWAY_RESTART_STEP_TITLE = "Restart gateway"
COMPLETIONS_STEP_ID = "completions"
COMPLETIONS_STEP_TITLE = "Refresh shell completions"
"""Step ids and titles shared by the live and mode-switch session tails."""


def session_log_path(session: UpdateProgressSession) -> str | None:
    """Return the session transcript path as a string, if one was opened."""
    path = session.log_path
    return str(path) if path is not None else None


def finish_restart_step(
    progress: UpdateProgress, restart: RestartInfo, *, step_id: str = RESTART_STEP_ID
) -> None:
    """Finish a restart step without failing the update on restart issues."""
    if restart.status == "restarted":
        progress.finish(step_id, "done", detail=_restart_detail(restart))
    elif restart.status in ("failed", "unconfirmed"):
        progress.finish(step_id, "warned", detail=_restart_detail(restart))
    else:
        progress.finish(step_id, "skipped", detail=_restart_detail(restart))


def run_gateway_restart_step(
    progress: UpdateProgress,
    *,
    changed: bool,
    source: str,
    core_bindings_failed: bool = False,
) -> RestartInfo:
    """Restart a running gateway as its own timeline step."""
    progress.start(GATEWAY_RESTART_STEP_ID, title=GATEWAY_RESTART_STEP_TITLE)
    restart = restart_gateway_after_update(
        changed=changed,
        core_bindings_failed=core_bindings_failed,
        source=source,
    )
    finish_restart_step(progress, restart, step_id=GATEWAY_RESTART_STEP_ID)
    return restart


def _restart_detail(restart: RestartInfo) -> str:
    """Format the restart step detail line."""
    if restart.status == "skipped_no_change":
        return "skipped · no code changed"
    if restart.status == "skipped_not_running":
        return "skipped · not running"
    if restart.status == "skipped_core_bindings":
        return f"skipped · {restart.reason or restart.message}"
    if restart.message:
        return restart.message
    return restart.status


def finish_completions_step(
    progress: UpdateProgress, refresh: CompletionRefreshReport
) -> None:
    """Finish the completions step from the refresh report."""
    if not refresh.attempted:
        progress.finish(COMPLETIONS_STEP_ID, "skipped", detail="not attempted")
        return
    if not refresh.outcomes:
        progress.finish(COMPLETIONS_STEP_ID, "done", detail="no stamped shells")
        return
    failed = [outcome for outcome in refresh.outcomes if not outcome.ok]
    if not failed:
        detail = "; ".join(outcome.detail for outcome in refresh.outcomes)
        progress.finish(COMPLETIONS_STEP_ID, "done", detail=detail or None)
    else:
        detail = "; ".join(outcome.detail for outcome in failed)
        progress.finish(COMPLETIONS_STEP_ID, "warned", detail=detail or None)


def print_interrupted(err: Console, log_path: str | None) -> None:
    """Print the Ctrl-C line; no traceback ever escapes a session path."""
    if log_path is not None:
        err.print(f"Interrupted — full log: {log_path}", style="yellow")
    else:
        err.print("Interrupted", style="yellow")
