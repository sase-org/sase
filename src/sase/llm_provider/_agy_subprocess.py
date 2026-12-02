"""Antigravity subprocess execution for one ``agy --print`` cycle.

:mod:`sase.llm_provider._agy_invocation` imports :class:`AgySubprocessMixin`;
no ``_``-prefixed name is imported across modules.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

from ._subprocess import (
    start_completion_watchdog,
    start_interrupt_monitor,
    stream_process_output,
)
from ._subprocess_agy import AgyCycleResult, AgyTurnProgress, analyze_agy_turn_progress
from ._subprocess_agy_stream import stream_and_parse_agy_json_output


def _agy_executable_not_found_error(command: str) -> FileNotFoundError:
    """Build an actionable missing-Antigravity diagnostic."""
    return FileNotFoundError(
        "Unable to launch Antigravity CLI executable "
        f"{command!r}. Set SASE_AGY_PATH to the Antigravity (`agy`) binary or "
        "ensure 'agy' is discoverable on PATH."
    )


def _agy_workspace_dir_not_found_error(cwd: str) -> FileNotFoundError:
    """Build an actionable missing-workspace diagnostic."""
    return FileNotFoundError(
        "Unable to launch Antigravity CLI from workspace directory "
        f"{cwd!r} because it does not exist. Clear stale workspace environment "
        "variables such as CODEX_PROJECT_DIR or SASE_ACTIVE_PROJECT_DIR, or "
        "start the provider from an existing workspace."
    )


class AgySubprocessMixin:
    """Subprocess execution methods used by the invocation mixin."""

    def _run_subprocess(
        self,
        args: list[str],
        suppress_output: bool,
        *,
        cwd: str,
        stream_mode: bool = True,
        snapshot: Any = None,
    ) -> AgyCycleResult:
        """Run one ``agy --print`` cycle and parse its output.

        Stream mode parses ``--output-format stream-json`` into live
        artifacts, usage, conversation id, and structural progress. Text
        mode keeps the legacy plain-stdout path and fills only the content,
        stderr, and return code (plus trajectory progress).
        """
        env = os.environ.copy()
        env["NO_COLOR"] = "1"
        env["TERM"] = "dumb"

        try:
            process = subprocess.Popen(
                args,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
                cwd=cwd,
            )
        except FileNotFoundError as exc:
            if not Path(cwd).is_dir():
                raise _agy_workspace_dir_not_found_error(cwd) from exc
            raise _agy_executable_not_found_error(args[0]) from exc

        start_interrupt_monitor(
            process,
            on_interrupt=lambda msg: setattr(self, "_pending_interrupt_message", msg),
        )
        start_completion_watchdog(process, runtime="agy")

        if stream_mode:
            return stream_and_parse_agy_json_output(
                process, suppress_output=suppress_output, cwd=cwd
            )
        content, stderr_content, return_code = stream_process_output(
            process, suppress_output=suppress_output, clean_ansi=True
        )
        progress: AgyTurnProgress | None = None
        if snapshot is not None:
            progress = analyze_agy_turn_progress(snapshot)
        return AgyCycleResult(
            content=content,
            stderr=stderr_content,
            return_code=return_code,
            usage=None,
            conversation_id=None,
            progress=progress,
        )
