"""The shell dimension of the gate conformance matrix.

A shell-backed gate answered from every answering surface must settle its
gate shell identically: same terminal ``gate_state``, a written decision
chat, a ``gate.log`` with the executed command's live output, and the same
follow-up disposition -- whether or not the follow-up actually launches in
this sandbox. Every surface funnels through the same
:func:`~sase.notification_gates.executor.execute_gate_selection` plus
:func:`~sase.gate_turn.settlement.settle_gate_turn` pair; this test is what
would have caught the mobile bridge never calling either gate-shell hook at
all -- it answered the gate but left the shell pending forever.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from sase.agent.launch_types import AgentLaunchResult
from sase.gate_turn.member import create_gate_turn_member
from sase.gate_turn.models import GateTurnRecord
from sase.gate_turn.store import read_gate_turn_marker
from sase.notification_gates.model_turn import GateTurnSpec
from sase.notification_gates.models import GateSpec
from sase.notification_gates.service import create_gate
from tests.gate_conformance._cases import Submission
from tests.gate_conformance._surfaces import SURFACES, SurfaceTarget
from tests.monitor._fixtures import make_starter_agent, write_project_file

_ECHO_COMMAND = (
    "#!/usr/bin/env python3\n"
    "import json, sys\n"
    "print(json.dumps({'status': 'ok', 'input': json.load(sys.stdin)}))\n"
)

_FAILING_COMMAND = "#!/usr/bin/env python3\nimport sys\nsys.exit(7)\n"

_SHELL_BLOCK: dict[str, Any] = {
    "pending_status": "GATE",
    "settled_status": "GATED",
    "next": {
        "prompt": "Verify the cleanup landed.",
        "fork": "session",
        "output": ["results"],
    },
}

_FAILED_BRANCH_SHELL_BLOCK: dict[str, Any] = {
    **_SHELL_BLOCK,
    "branches": {"failed": {"status": "FAILED", "prompt": "Repair the cleanup."}},
}


def _spec(
    request_id: str,
    *,
    shell: dict[str, Any] = _SHELL_BLOCK,
    command: str = _ECHO_COMMAND,
) -> dict[str, Any]:
    return {
        "schema_version": 3,
        "request_id": request_id,
        "kind": "custom",
        "producer": {"agent": "conformance"},
        "payload": {},
        "presentation": {
            "icon": "🧪",
            "title": "Reclaim disk space",
            "notes": ["Conformance shell dimension"],
        },
        "query": "cleanup",
        "primary_branch": ["cleanup"],
        "options": [
            {
                "id": "cleanup",
                "label": "Clean up",
                "command": {"argv": ["commands/cleanup"]},
            }
        ],
        "resources": [
            {"path": "commands/cleanup", "role": "command", "content": command}
        ],
        "shell": shell,
    }


def _build_gate_turn(
    project: str,
    request_id: str,
    *,
    shell: dict[str, Any] = _SHELL_BLOCK,
    command: str = _ECHO_COMMAND,
) -> GateTurnRecord:
    """Create a real gate bundle plus its gate-shell member, no live creator.

    Mirrors ``tests/test_gate_cli_answer_detach.py``'s ``_make_gate_turn_member``:
    the creation *transaction* (creator resolution, claim transfer) belongs to
    ``gate-shell``'s own tests; this only needs a durable member for every
    surface to answer identically.
    """
    write_project_file(project)
    creator_timestamp = "20260812120000"
    creator_dir = make_starter_agent(
        project,
        creator_timestamp,
        "lane",
        agent_session="lane",
        agent_session_role="root",
    )
    (Path(creator_dir) / "done.json").write_text("{}", encoding="utf-8")

    # This helper establishes the gate-shell row itself below: mark the spec
    # the way the production transaction does so the shell-row guard accepts
    # the setup.
    gate = create_gate(
        replace(
            GateSpec.from_mapping(_spec(request_id, shell=shell, command=command)),
            turn_row_managed=True,
        )
    )
    turn = GateTurnSpec.from_mapping(shell, branches=(("cleanup",),))
    artifacts_dir = create_gate_turn_member(
        project,
        {"name": "lane", "agent_session": "lane", "model": "gpt-5"},
        lane="lane",
        suffix="--gate",
        prev_artifacts_timestamp=creator_timestamp,
        workspace_num=None,
        gate_id=request_id,
        gate_kind="custom",
        label="Reclaim disk space",
        reason="wait for reviewer",
        creator_agent="lane",
        timeout_seconds=86400.0,
        request_fingerprint=None,
        turn=turn,
    )
    from sase.axe.run_agent_helpers_artifacts import update_meta_fields

    update_meta_fields(
        artifacts_dir,
        {
            "gate_bundle_path": str(gate.bundle_path),
            "gate_notification_id": gate.notification_id,
        },
    )
    record = read_gate_turn_marker(project, artifacts_dir)
    assert record is not None
    return record


def _fake_launch(**kwargs: Any) -> AgentLaunchResult:
    del kwargs
    return AgentLaunchResult(
        pid=999_999,
        workspace_num=3,
        workspace_dir="/tmp/conformance-followup",
        output_path="/tmp/conformance-followup.txt",
        agent_name="lane--code",
    )


def test_shell_gate_settles_identically_across_every_surface(
    gate_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Answer the same shell gate from cli, ace, and mobile; compare outcomes."""
    del gate_home
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.setattr("sase.gate_turn.followup.spawn_agent_subprocess", _fake_launch)

    outcomes: dict[str, dict[str, Any]] = {}
    for surface in SURFACES:
        project = f"proj-{surface.name}"
        request_id = f"conf-shell-{surface.name}"
        record = _build_gate_turn(project, request_id)
        assert record.bundle_path is not None
        target = SurfaceTarget(
            bundle_path=Path(record.bundle_path),
            kind=record.kind,
            request_id=record.gate_id,
            notification_id=record.notification_id,
        )

        result = surface.submit(target, Submission(selected=("cleanup",)))
        assert result.answered, result.message

        meta = json.loads((Path(record.artifacts_dir) / "agent_meta.json").read_text())
        log_path = Path(record.artifacts_dir) / "gate.log"
        outcomes[surface.name] = {
            "gate_state": meta.get("gate_state"),
            "chat_path_written": bool(meta.get("chat_path")),
            "gate_log_has_command_header": (
                "$ commands/cleanup" in log_path.read_text(encoding="utf-8")
                if log_path.is_file()
                else False
            ),
            "followup_outcome": meta.get("gate_followup_outcome"),
        }

    assert outcomes["cli"]["gate_state"] == "answered"
    for surface_name, outcome in outcomes.items():
        assert outcome == outcomes["cli"], (
            f"{surface_name} settled a shell gate differently than cli: {outcome} "
            f"!= {outcomes['cli']}"
        )


def test_failed_shell_gate_takes_its_failed_branch_on_every_surface(
    gate_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed command with ``branches.failed`` settles alike on every surface.

    Each surface still reports the failure to its caller, and the gate turn
    settles ``failed`` with the failed branch's follow-up, leaving exactly one
    failure notification.
    """
    from sase.notification_gates.failure_notifications import (
        GATE_EXECUTION_FAILED_ACTION,
    )
    from sase.notifications.store import load_notifications

    del gate_home
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.setattr("sase.gate_turn.followup.spawn_agent_subprocess", _fake_launch)

    outcomes: dict[str, dict[str, Any]] = {}
    for surface in SURFACES:
        request_id = f"conf-failed-{surface.name}"
        record = _build_gate_turn(
            f"proj-failed-{surface.name}",
            request_id,
            shell=_FAILED_BRANCH_SHELL_BLOCK,
            command=_FAILING_COMMAND,
        )
        assert record.bundle_path is not None
        target = SurfaceTarget(
            bundle_path=Path(record.bundle_path),
            kind=record.kind,
            request_id=record.gate_id,
            notification_id=record.notification_id,
        )

        result = surface.submit(target, Submission(selected=("cleanup",)))

        meta = json.loads((Path(record.artifacts_dir) / "agent_meta.json").read_text())
        failure_rows = [
            row
            for row in load_notifications(include_dismissed=True)
            if row.action == GATE_EXECUTION_FAILED_ACTION
            and row.action_data.get("request_id") == request_id
        ]
        outcomes[surface.name] = {
            "answered": result.answered,
            "gate_state": meta.get("gate_state"),
            "gate_next_action": meta.get("gate_next_action"),
            "followup_outcome": meta.get("gate_followup_outcome"),
            "failure_notifications": len(failure_rows),
        }

    assert outcomes["cli"] == {
        "answered": False,
        "gate_state": "failed",
        "gate_next_action": "Repair the cleanup.",
        "followup_outcome": outcomes["cli"]["followup_outcome"],
        "failure_notifications": 1,
    }
    for surface_name, outcome in outcomes.items():
        assert outcome == outcomes["cli"], (
            f"{surface_name} settled a failed shell gate differently than cli: "
            f"{outcome} != {outcomes['cli']}"
        )
