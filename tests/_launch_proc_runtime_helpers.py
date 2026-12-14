"""Shared builders for launch-proc-runtime tests.

Split from ``tests.test_launch_proc_runtime``; the original module
re-exports its tests so its import path keeps working.

Names are public so the ``test_launch_proc_runtime_*`` split modules can
share them without importing ``_``-prefixed names across files.
"""

from __future__ import annotations

from sase.core.agent_launch_wire import (
    HoldFieldsWire,
    LaunchUnitWire,
    ProcUnitWire,
)
from sase.macro.code_value import make_code_value


def proc_unit(
    source: str,
    *,
    language: str = "bash",
    workspace: bool = False,
    cwd: str | None = None,
    proc_name: str | None = None,
    label: str | None = None,
    timeout: str | None = None,
    logical_id: str = "unit-1",
    selected_project: str | None = None,
    hold: HoldFieldsWire | None = None,
) -> LaunchUnitWire:
    return LaunchUnitWire(
        logical_id=logical_id,
        source_order=0,
        payload=ProcUnitWire(
            code=make_code_value(source, language, language),
            workspace=workspace,
            cwd=cwd,
            proc_name=proc_name,
            label=label,
            timeout=timeout,
            selected_project=selected_project,
            hold=hold,
        ),
    )
