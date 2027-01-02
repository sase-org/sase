"""Turns with real metadata, real scans, and the real admission engine."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import patch

from sase.agent._agent_session_attach_types import AgentSessionAttachLaunchPlan
from sase.axe import run_agent_wait_slots
from sase.axe.commit_expectation_plan import phase_commit_expectation_env
from sase.axe.commit_expectation_stamp import (
    COMMIT_EXPECTATION_FIELD,
    CommitExpectationRequest,
    consume_commit_expectation_request,
)
from sase.axe.run_agent_directive_metadata import (
    AgentMetadataInputs,
    preserved_agent_metadata,
)
from sase.axe.run_agent_directive_metadata_build import build_agent_meta
from sase.core.process_identity import process_identity_token
from sase.core.runner_slots import collect_runner_slot_records
from sase.macro.directives import extract_prompt_directives

ROLE_WEIGHTS = {"worker": 4.0}
STARTED = "2026-12-29T12:00:00+00:00"
PHASE = {"epic_bead_id": "sase-9", "phase_bead_id": "sase-9.1"}
LANDER = {"epic_bead_id": "sase-9"}
STAMP = {
    COMMIT_EXPECTATION_FIELD: {
        "mode": "required",
        "source": "tag:work_phase_bead",
        "assignment_id": "a1",
    }
}
_LATER_TURN = {"parent_timestamp": "20261229120000"}

#: What an agent recorded, and the role that a new attempt at its work starts.
RELAUNCHED_ROLES: dict[str, tuple[dict[str, Any], str | None]] = {
    "phase": ({**PHASE, **STAMP, "agent_role": "worker"}, "worker"),
    "custom": ({"agent_role": "review_2"}, "review_2"),
    "old-phase": ({**PHASE, **STAMP}, "worker"),
    "phase-planner": (PHASE, None),
    "lander": ({**LANDER, "agent_role": "worker"}, "worker"),
    "old-lander": (LANDER, "worker"),
    "coder": (
        {**PHASE, **_LATER_TURN, "agent_session_role": "code", "agent_role": "worker"},
        "worker",
    ),
    "old-coder": ({**PHASE, **_LATER_TURN, "agent_session_role": "code"}, "worker"),
    **{
        f"legacy-{role}": ({"queue_weight_role": role}, "worker")
        for role in ("coder", "epic_land", "epic_phase")
    },
    "old-later-turn": ({**PHASE, **STAMP, **_LATER_TURN}, None),
    "plain": ({"queue_weight": 4.0}, None),
}


def direct_phase_request(*, expect_commit: bool = True) -> CommitExpectationRequest:
    """Return what ``sase bead work`` asks of a phase that implements directly."""
    request = consume_commit_expectation_request(
        phase_commit_expectation_env(
            expect_commit=expect_commit, plan_ref="plan:202612/x.md", phase_id="one"
        )
    )
    assert request is not None
    return request


@contextmanager
def role_weights(weights: Mapping[str, object]) -> Iterator[None]:
    """Configure just the weight of each given role."""
    with patch(
        "sase.core.runner_slots._queue_weight._role_config",
        return_value={role: {"weight": weight} for role, weight in weights.items()},
    ):
        yield


@contextmanager
def machine(limit: int) -> Iterator[None]:
    """Admit against *limit* units, with a fresh scan and every pid alive."""
    with (
        patch.object(
            run_agent_wait_slots,
            "_scan_runner_slot_records",
            side_effect=collect_runner_slot_records,
        ),
        patch.object(run_agent_wait_slots, "is_process_alive", return_value=True),
        patch.object(
            run_agent_wait_slots, "get_max_running_agents", return_value=limit
        ),
    ):
        yield


def turn_dir(home: Path, timestamp: str) -> Path:
    return home / "projects" / "proj" / "artifacts" / "ace-run" / timestamp


def write_turn(home: Path, timestamp: str, meta: Mapping[str, Any]) -> Path:
    path = turn_dir(home, timestamp)
    path.mkdir(parents=True, exist_ok=True)
    (path / "agent_meta.json").write_text(json.dumps(dict(meta)), encoding="utf-8")
    return path


def read_turn(path: Path | str) -> dict[str, Any]:
    return json.loads((Path(path) / "agent_meta.json").read_text(encoding="utf-8"))


def planner(home: Path, timestamp: str = "20261229120000", **meta: Any) -> Path:
    """Write a running planner that holds one unit on its own claim."""
    return write_turn(
        home,
        timestamp,
        {
            "name": "s--plan",
            "agent_session": "s",
            "agent_session_role": "plan",
            # A real pid: the capacity scan leaves out turns of dead processes.
            "pid": os.getpid(),
            "queue_weight": 1.0,
            "queue_weight_explicit": False,
            "runner_claim_owner_key": timestamp,
            "run_started_at": STARTED,
            **meta,
        },
    )


def attach_plan(
    parent: Path, predecessor: Path | None = None, *, role: str, **overrides: Any
) -> AgentSessionAttachLaunchPlan:
    values: dict[str, Any] = {
        "parent_arg": "s",
        "suffix_arg": "@",
        "parent_name": "s--plan",
        "parent_base": "s",
        "parent_timestamp": parent.name,
        "parent_artifacts_dir": str(parent),
        "role_suffix": f"--{role}",
        "agent_name": f"s--{role}",
        "agent_session_role": role,
        "parent_agent_session_member_name": "s--plan",
        "parent_agent_session_role_suffix": "--plan",
        "parent_needs_rename": False,
        "parent_project_name": "proj",
        "host_composed": True,
        "predecessor_artifacts_dir": str(predecessor) if predecessor else None,
    }
    return AgentSessionAttachLaunchPlan(**{**values, **overrides})


def boot_turn(
    home: Path,
    timestamp: str,
    *,
    prompt: str = "Do work",
    plan: AgentSessionAttachLaunchPlan | None = None,
    epic_work: dict[str, Any] | None = None,
    role: str | None = None,
    role_grant: dict[str, Any] | None = None,
    queue_roles: dict[str, Any] | None = None,
    urgency: dict[str, Any] | None = None,
    commit_request: CommitExpectationRequest | None = None,
) -> Path:
    """Build and write one turn's metadata as its own process would.

    A second boot of the same *timestamp* is a refresh re-exec.
    """
    path = turn_dir(home, timestamp)
    preserved = preserved_agent_metadata(str(path))
    _, directives = extract_prompt_directives(prompt)
    inputs = AgentMetadataInputs(
        workspace_dir="/workspace",
        workspace_num=7,
        output_path=None,
        bead_id=None,
        wait_names=[],
        wait_identity_deps=[],
        wait_fork_sources=[],
        wait_beads=[],
        wait_hoods=[],
        model=None,
        llm_provider=None,
        reasoning_effort=None,
        model_alias=None,
        model_alias_trail=[],
        model_alias_origin=None,
        model_alias_reservation=None,
        model_alias_overrides={},
        vcs_provider=None,
        auto_dismiss=None,
        preserved=preserved,
        epic_work=epic_work or {},
        cl_name=None,
        agent_role=role,
        role_grant=role_grant,
        queue_roles=queue_roles,
        urgency=urgency,
        project_name="proj",
        commit_expectation_request=commit_request,
        artifacts_timestamp=timestamp,
    )
    with patch(
        "sase.agent.agent_session_attach.promote_agent_session_parent_for_attach"
    ):
        meta = build_agent_meta(
            inputs,
            directives=directives,
            agent_name="worker",
            agent_tribe=None,
            agent_session_attach_plan=plan,
            clan_membership_plan=None,
        )
    meta["pid"] = os.getpid()
    meta.pop("process_identity", None)
    return write_turn(home, timestamp, meta)


def try_admit(path: Path, *, capacity: int | None = None) -> bool:
    """Ask the engine once for a turn's slot, as its runner does."""
    from sase.axe.run_agent_markers import record_run_started_at

    meta = read_turn(path)
    started, _parked = run_agent_wait_slots._try_claim_runner_slot(
        artifacts_dir=str(path),
        cl_name="cl",
        timestamp=path.name,
        directive_threshold=capacity,
        directive_queue_weight=meta["queue_weight"],
        directive_queue_weight_explicit=meta["queue_weight_explicit"],
        agent_meta=meta,
        claim=lambda: record_run_started_at(str(path), meta),
    )
    return started is not None


def finish(path: Path) -> None:
    (path / "done.json").write_text('{"outcome": "completed"}', encoding="utf-8")


def occupied(limit: float = 100.0) -> dict[str, float]:
    """Return each claim's units by owner key, from a real snapshot."""
    from sase.core.runner_slots import runner_capacity_snapshot

    snapshot = runner_capacity_snapshot(
        collect_runner_slot_records(), lambda _record: True, effective_limit=limit
    )
    return {
        claim["lineage_key"]: claim["occupied_capacity"]
        for claim in snapshot["claims"]
        if claim["occupied_capacity"]
    }


def own_process_fields() -> dict[str, Any]:
    return {"pid": os.getpid(), "process_identity": process_identity_token(os.getpid())}
