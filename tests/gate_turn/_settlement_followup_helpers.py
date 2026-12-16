"""Shared builders for gate-turn settlement follow-up tests."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from sase.gate_turn.member import create_gate_turn_member
from sase.notification_gates.model_turn import GateTurnSpec, subset_branches_allowed
from sase.notification_gates.models import GateSpec

__all__ = [
    "DEFAULT_TURN",
    "FAILED_BRANCH_TURN",
    "gate_spec",
    "make_gate_turn_member",
    "sandbox_home",
]

_ECHO_COMMAND = (
    "#!/usr/bin/env python3\n"
    "import json, sys\n"
    "print(json.dumps({'status': 'ok', 'input': json.load(sys.stdin)}))\n"
)

_FAILING_COMMAND = (
    "#!/usr/bin/env python3\n"
    "import sys\n"
    "sys.stderr.write('cleanup exploded\\n')\n"
    "sys.exit(7)\n"
)


@pytest.fixture(autouse=True)
def sandbox_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))


DEFAULT_TURN: dict[str, Any] = {
    "pending_status": "GATE",
    "settled_status": "GATED",
    "next": {"prompt": "Verify the cleanup landed."},
}

#: A turn whose author declared what happens when an accepted command fails.
FAILED_BRANCH_TURN: dict[str, Any] = {
    **DEFAULT_TURN,
    "branches": {
        "failed": {"status": "FAILED", "prompt": "Repair the failed cleanup."}
    },
}


def gate_spec(
    request_id: str,
    *,
    turn: dict[str, Any] | None,
    failing_options: tuple[str, ...] = (),
    timeout: float | None = None,
) -> dict[str, object] | GateSpec:
    """Return a two-option custom gate spec.

    Each option named in ``failing_options`` gets a command that exits
    nonzero, so accepting it leaves the gate ``accepted_failed``.
    """
    spec: dict[str, object] = {
        "schema_version": 3,
        "request_id": request_id,
        "kind": "custom",
        "producer": {"agent": "test"},
        "payload": {},
        "presentation": {
            "icon": "🧪",
            "title": "Reclaim disk space",
            "notes": ["Free up disk on the shared volume"],
        },
        "query": "cleanup OR reject",
        "primary_branch": ["cleanup"],
        "options": [
            {
                "id": "cleanup",
                "label": "Clean up",
                "command": {"argv": ["commands/cleanup"]},
            },
            {
                "id": "reject",
                "label": "Reject",
                "command": {"argv": ["commands/reject"]},
            },
        ],
        "resources": [
            {
                "path": f"commands/{option_id}",
                "role": "command",
                "content": (
                    _FAILING_COMMAND if option_id in failing_options else _ECHO_COMMAND
                ),
            }
            for option_id in ("cleanup", "reject")
        ],
    }
    if timeout is not None:
        spec["gate_timeout_seconds"] = timeout
    if turn is not None:
        spec["turn"] = turn
        # These tests establish the gate-turn row themselves with
        # ``make_gate_turn_member``: mark the spec the way the production
        # transaction does so the turn-row guard accepts the setup.
        return replace(GateSpec.from_mapping(spec), turn_row_managed=True)
    return spec


def make_gate_turn_member(
    request_id: str,
    bundle_path: Path,
    *,
    turn: dict[str, Any],
    branches: tuple[tuple[str, ...], ...] = (("cleanup",), ("reject",)),
    gate_kind: str = "custom",
    label: str = "Reclaim disk space",
    workspace_num: int | None = None,
    creator_agent: str = "lane--0",
    creator_meta: Mapping[str, Any] | None = None,
    prev_artifacts_timestamp: str = "20260812120000",
) -> str:
    """Build the gate-turn member from the *same* turn block as the bundle.

    Settlement resolves follow-up policy from the durable bundle envelope
    (the single source of truth), never from the member's own metadata, so a
    test that wants a resolvable policy must give both the same turn block.
    *creator_meta* layers extra creator metadata (a ``commit_expectation``
    stamp, for example) onto the base the member inherits from.
    """
    parsed_turn = GateTurnSpec.from_mapping(
        turn,
        branches=branches,
        allow_branch_subsets=subset_branches_allowed(gate_kind),
    )
    base_meta: dict[str, Any] = {
        "name": creator_agent,
        "agent_session": "lane",
        "model": "gpt-5",
        **dict(creator_meta or {}),
    }
    if workspace_num is not None:
        base_meta["workspace_dir"] = "/work/lane"
    artifacts_dir = create_gate_turn_member(
        "proj",
        base_meta,
        lane="lane",
        suffix="--gate",
        prev_artifacts_timestamp=prev_artifacts_timestamp,
        workspace_num=workspace_num,
        gate_id=request_id,
        gate_kind=gate_kind,
        label=label,
        reason="wait for reviewer",
        creator_agent=creator_agent,
        timeout_seconds=86400.0,
        request_fingerprint=None,
        turn=parsed_turn,
    )
    from sase.axe.run_agent_helpers_artifacts import update_meta_field

    update_meta_field(artifacts_dir, "gate_bundle_path", str(bundle_path))
    if workspace_num is not None:
        update_meta_field(artifacts_dir, "gate_workspace_policy", "inherit")
    return artifacts_dir
