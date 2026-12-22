"""Receipt and handoff builders for the live monitor follow-up receipt tests.

Names are public so the ``test_monitor_wait_dependency_live_receipt_*`` modules
can share them without importing ``_``-prefixed names across files.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sase.core.wait_dependency_resolution import (
    WaitDependencyIndex,
    build_wait_dependency_index,
)
from tests._agent_names_fixtures import DEAD_PID
from tests._monitor_wait_dependency_helpers import (
    live_receiver_process,
    monitor_handoff_agent_session,
    update_meta,
    write_monitor_done,
    write_receiver_launch_receipt,
)

FOLLOWUP = "monitor-lane--1"


def build_index(tmp_path: Path) -> WaitDependencyIndex:
    return build_wait_dependency_index(
        "proj",
        projects_root=tmp_path / ".sase/projects",
    )


def write_live_receipt(
    monitor_dir: Path,
    *,
    identity: str = FOLLOWUP,
    receiver_artifacts_dir: str | None = None,
    **kwargs: Any,
) -> Path:
    pid, token = live_receiver_process()
    return write_receiver_launch_receipt(
        monitor_dir,
        identity=identity,
        pid=pid,
        process_identity=token,
        receiver_artifacts_dir=receiver_artifacts_dir,
        **kwargs,
    )


def write_dead_receipt(
    monitor_dir: Path,
    *,
    identity: str = FOLLOWUP,
    receiver_artifacts_dir: str | None = None,
    **kwargs: Any,
) -> Path:
    return write_receiver_launch_receipt(
        monitor_dir,
        identity=identity,
        pid=DEAD_PID,
        process_identity="boot:1",
        receiver_artifacts_dir=receiver_artifacts_dir,
        **kwargs,
    )


def failed_handoff(
    tmp_path: Path,
    *,
    followup_outcome: str = "launched",
    identity_in_done: bool = False,
) -> tuple[Path, Path]:
    root_dir, monitor_dir, _ = monitor_handoff_agent_session(
        tmp_path,
        followup_outcome=followup_outcome,
        successor_outcome=None,
    )
    if identity_in_done:
        update_meta(monitor_dir, monitor_followup_agent=None)
        meta_path = monitor_dir / "agent_meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta.pop("monitor_followup_agent", None)
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        write_monitor_done(
            monitor_dir,
            monitor_state="timeout",
            followup_outcome=followup_outcome,
            followup_agent=FOLLOWUP,
        )
    return root_dir, monitor_dir
