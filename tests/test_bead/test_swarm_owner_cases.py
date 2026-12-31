"""Allowed-caller regression tests for swarm-owner return and close checks.

Covers every caller required to keep working when planned task swarms enforce
recorded ``swarm_owner`` ownership on returns and closes:
1. A person (no run metadata)
2. The owner's later turns
3. A retried owner
4. The coder of the owner's plan (session and standalone)
5. A child epic's land agent
6. An agent that takes over a failed run
7. Every member of ``#research_swarm``
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sase.agent.bead_binding import bind_turn_bead
from sase.agent.launch_bead import (
    LAUNCH_BEAD_CLOSE_EVENT_FIELD,
    LAUNCH_BEAD_ID_FIELD,
    SASE_LAUNCH_BEAD_CLOSE_EVENT_ENV,
    SASE_LAUNCH_BEAD_ID_ENV,
    SWARM_OWNER_FIELD,
    continued_launch_bead_env,
)
from sase.axe.agent_meta import overlay_live_auto_keys
from sase.bead import cli as bead_cli
from sase.bead.close_provenance import (
    ARTIFACTS_DIR_ENV_VAR,
    RECOVERY_ARTIFACTS_DIR_ENV_VAR,
)
from sase.bead.model import BeadTier, Issue, IssueType, PhaseSize, Status
from sase.bead.project import BeadProject
from sase.bead.swarm_owner import swarm_owner_refusal
from sase.bead.work import research_task_work_segment_env
from sase.main.parser import create_parser
from sase.main.plan_direct_approval_launch import _host_composed_attach_env
from sase.main.plan_direct_approval_types import CoderPlacement


def _write_meta(directory: Path, meta: dict[str, Any]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return directory


def _create_task(project_dir: Path, title: str = "Swarm task") -> Issue:
    with BeadProject(project_dir) as project:
        return project.create(
            title,
            IssueType.TASK,
            size=PhaseSize.SMALL,
            task_type="bug",
            creation_reason="Swarm owner allowed-caller test",
        )


def _run_return(issue_id: str) -> None:
    args = create_parser().parse_args(
        [
            "bead",
            "return",
            issue_id,
            "-o",
            "done",
            "-s",
            "Completed the task",
            "-v",
            "Run the targeted tests",
            "-e",
            "abcdef1",
        ]
    )
    bead_cli.handle_bead_return(args)


def _run_close(argv: list[str]) -> None:
    args = create_parser().parse_args(["bead", "close", *argv])
    bead_cli.handle_bead_close(args)


def test_person_keeps_working(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Case 1: A person (no agent artifacts dir) can return and close."""
    monkeypatch.delenv(ARTIFACTS_DIR_ENV_VAR, raising=False)
    monkeypatch.delenv(RECOVERY_ARTIFACTS_DIR_ENV_VAR, raising=False)
    issue = _create_task(project_dir)

    assert swarm_owner_refusal(issue.id) is None
    _run_return(issue.id)
    _run_close([issue.id])
    with BeadProject(project_dir) as project:
        stored = project.show(issue.id)
        assert stored.return_record is not None
        assert stored.status is Status.CLOSED


@pytest.mark.parametrize(
    "turn_suffix",
    ["", "--plan", "--feedback_1", "--mon_1", "--g1", "--q1", "--h1"],
)
def test_owner_and_owners_later_turns_keep_working(
    project_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    turn_suffix: str,
) -> None:
    """Case 2: The owner and every later turn of its session can return and close."""
    issue = _create_task(project_dir)
    owner = f"{issue.id}.land"
    meta_dir = _write_meta(
        tmp_path / f"turn{turn_suffix}",
        {
            "name": f"{owner}{turn_suffix}",
            "workflow_name": owner,
            LAUNCH_BEAD_ID_FIELD: issue.id,
            SWARM_OWNER_FIELD: owner,
        },
    )
    monkeypatch.setenv(ARTIFACTS_DIR_ENV_VAR, str(meta_dir))

    assert swarm_owner_refusal(issue.id) is None
    _run_return(issue.id)
    _run_close([issue.id])
    with BeadProject(project_dir) as project:
        stored = project.show(issue.id)
        assert stored.return_record is not None
        assert stored.status is Status.CLOSED


@pytest.mark.parametrize(
    "retry_suffix",
    [".r0", ".r1", ".r0.r0", ".r0--mon_1", ".r0--code"],
)
def test_retried_owner_keeps_working(
    project_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    retry_suffix: str,
) -> None:
    """Case 3: A retried owner (and its later turns) can return and close."""
    issue = _create_task(project_dir)
    owner = f"{issue.id}.land"
    meta_dir = _write_meta(
        tmp_path / f"retry_{retry_suffix.strip('.')}",
        {
            "name": f"{owner}{retry_suffix}",
            LAUNCH_BEAD_ID_FIELD: issue.id,
            SWARM_OWNER_FIELD: owner,
        },
    )
    monkeypatch.setenv(ARTIFACTS_DIR_ENV_VAR, str(meta_dir))

    assert swarm_owner_refusal(issue.id) is None
    _run_return(issue.id)
    _run_close([issue.id])
    with BeadProject(project_dir) as project:
        stored = project.show(issue.id)
        assert stored.return_record is not None
        assert stored.status is Status.CLOSED


def test_coder_of_owners_plan_session_and_standalone_keep_working(
    project_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Case 4: Both session and standalone coders of the owner's plan keep working."""
    # Session coder (<owner>--code)
    issue_session = _create_task(project_dir, title="Session coder task")
    owner_session = f"{issue_session.id}.land"
    coder_dir = _write_meta(
        tmp_path / "session_coder",
        {
            "name": f"{owner_session}--code",
            "workflow_name": owner_session,
            LAUNCH_BEAD_ID_FIELD: issue_session.id,
            SWARM_OWNER_FIELD: owner_session,
        },
    )
    monkeypatch.setenv(ARTIFACTS_DIR_ENV_VAR, str(coder_dir))
    assert swarm_owner_refusal(issue_session.id) is None
    _run_return(issue_session.id)
    _run_close([issue_session.id])
    with BeadProject(project_dir) as project:
        assert project.show(issue_session.id).status is Status.CLOSED

    # Standalone coder launched from the owner's planner metadata via
    # plan_direct_approval_launch._host_composed_attach_env
    issue_standalone = _create_task(project_dir, title="Standalone coder task")
    owner_standalone = f"{issue_standalone.id}.land"
    planner_dir = _write_meta(
        tmp_path / "owner_planner",
        {
            "name": f"{owner_standalone}--plan",
            LAUNCH_BEAD_ID_FIELD: issue_standalone.id,
            LAUNCH_BEAD_CLOSE_EVENT_FIELD: "close-ev-1",
            SWARM_OWNER_FIELD: owner_standalone,
        },
    )
    standalone_env = _host_composed_attach_env(
        f"+sase %id(bead={issue_standalone.id}) #coder(plan:202612/p.md)",
        project_name="sase",
        placement=CoderPlacement(
            mode="standalone",
            parent=owner_standalone,
            reason="session unavailable",
            planner_artifacts_dir=str(planner_dir),
        ),
    )
    assert standalone_env == {
        SASE_LAUNCH_BEAD_ID_ENV: issue_standalone.id,
        SASE_LAUNCH_BEAD_CLOSE_EVENT_ENV: "close-ev-1",
    }
    standalone_coder_dir = _write_meta(
        tmp_path / "standalone_coder",
        {
            "name": "a",
            "bead_id": issue_standalone.id,
            LAUNCH_BEAD_ID_FIELD: standalone_env[SASE_LAUNCH_BEAD_ID_ENV],
            LAUNCH_BEAD_CLOSE_EVENT_FIELD: standalone_env[
                SASE_LAUNCH_BEAD_CLOSE_EVENT_ENV
            ],
        },
    )
    monkeypatch.setenv(ARTIFACTS_DIR_ENV_VAR, str(standalone_coder_dir))
    assert swarm_owner_refusal(issue_standalone.id) is None
    _run_return(issue_standalone.id)
    _run_close([issue_standalone.id])
    with BeadProject(project_dir) as project:
        assert project.show(issue_standalone.id).status is Status.CLOSED

    # Safety check: a non-owner's standalone coder would still inherit swarm_owner.
    non_owner_planner_dir = _write_meta(
        tmp_path / "non_owner_planner",
        {
            "name": f"{issue_standalone.id}.opus",
            LAUNCH_BEAD_ID_FIELD: issue_standalone.id,
            SWARM_OWNER_FIELD: owner_standalone,
        },
    )
    non_owner_env = _host_composed_attach_env(
        f"+sase %id(bead={issue_standalone.id}) #coder(plan:202612/p.md)",
        project_name="sase",
        placement=CoderPlacement(
            mode="standalone",
            parent=f"{issue_standalone.id}.opus",
            reason="session unavailable",
            planner_artifacts_dir=str(non_owner_planner_dir),
        ),
    )
    assert non_owner_env["SASE_SWARM_OWNER"] == owner_standalone
    assert continued_launch_bead_env(
        {
            LAUNCH_BEAD_ID_FIELD: issue_standalone.id,
            SWARM_OWNER_FIELD: owner_standalone,
        },
        include_swarm_owner=False,
    ) == {SASE_LAUNCH_BEAD_ID_ENV: issue_standalone.id}


def test_child_epic_land_agent_keeps_working(
    project_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Case 5: A child epic's land agent (<task>.1.land) can return the sponsor task."""
    with BeadProject(project_dir) as project:
        sponsor = project.create(
            "Sponsor task",
            IssueType.TASK,
            size=PhaseSize.LARGE,
            task_type="bug",
            creation_reason="Child epic land agent test",
        )
        epic = project.create(
            "Child epic",
            IssueType.PLAN,
            parent_id=sponsor.id,
            tier=BeadTier.EPIC,
            creation_reason="Child epic land agent test",
        )
    land_name = f"{epic.id}.land"
    assert land_name.startswith(f"{sponsor.id}.")
    land_dir = _write_meta(
        tmp_path / "epic_land",
        {
            "name": land_name,
            "bead_id": epic.id,
            "epic_bead_id": epic.id,
            LAUNCH_BEAD_ID_FIELD: epic.id,
        },
    )
    monkeypatch.setenv(ARTIFACTS_DIR_ENV_VAR, str(land_dir))

    assert swarm_owner_refusal(sponsor.id) is None
    assert swarm_owner_refusal(epic.id) is None
    _run_return(sponsor.id)
    _run_close([epic.id])
    _run_close([sponsor.id])
    with BeadProject(project_dir) as project:
        assert project.show(sponsor.id).return_record is not None
        assert project.show(epic.id).status is Status.CLOSED
        assert project.show(sponsor.id).status is Status.CLOSED


def test_takeover_agent_keeps_working(
    project_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Case 6: An agent that takes over a failed run can return and close the task."""
    # Fresh takeover worker launched for the bead without swarm_owner.
    issue_fresh = _create_task(project_dir, title="Fresh takeover")
    takeover_dir = _write_meta(
        tmp_path / "fresh_takeover",
        {
            "name": "takeover_worker",
            "bead_id": issue_fresh.id,
            LAUNCH_BEAD_ID_FIELD: issue_fresh.id,
        },
    )
    monkeypatch.setenv(ARTIFACTS_DIR_ENV_VAR, str(takeover_dir))
    assert swarm_owner_refusal(issue_fresh.id) is None
    _run_return(issue_fresh.id)
    _run_close([issue_fresh.id])
    with BeadProject(project_dir) as project:
        assert project.show(issue_fresh.id).status is Status.CLOSED

    # Running agent claiming another bead via bind_turn_bead drops stale swarm_owner
    # from a prior unrelated launch bead, and overlay_live_auto_keys preserves that.
    issue_claim = _create_task(project_dir, title="Claimed takeover")
    prior_meta = {
        "name": "dev-old.opus",
        LAUNCH_BEAD_ID_FIELD: "dev-old",
        LAUNCH_BEAD_CLOSE_EVENT_FIELD: "old-ev",
        SWARM_OWNER_FIELD: "dev-old.land",
    }
    claim_dir = _write_meta(tmp_path / "claim_takeover", dict(prior_meta))
    result = bind_turn_bead(claim_dir, issue_claim.id, env={})
    assert result.changed is True
    on_disk = json.loads((claim_dir / "agent_meta.json").read_text(encoding="utf-8"))
    assert on_disk[LAUNCH_BEAD_ID_FIELD] == issue_claim.id
    assert SWARM_OWNER_FIELD not in on_disk

    stale_in_memory = dict(prior_meta)
    overlay_live_auto_keys(claim_dir, stale_in_memory)
    assert stale_in_memory[LAUNCH_BEAD_ID_FIELD] == issue_claim.id
    assert SWARM_OWNER_FIELD not in stale_in_memory

    monkeypatch.setenv(ARTIFACTS_DIR_ENV_VAR, str(claim_dir))
    assert swarm_owner_refusal(issue_claim.id) is None
    _run_return(issue_claim.id)
    _run_close([issue_claim.id])
    with BeadProject(project_dir) as project:
        assert project.show(issue_claim.id).status is Status.CLOSED


@pytest.mark.parametrize(
    "role",
    ["cdx", "cld", "gem", "grk", "final", "linker", "plan", "image"],
)
def test_every_research_swarm_member_keeps_working(
    project_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    role: str,
) -> None:
    """Case 7: Declared #research_swarm records no swarm_owner, so every member works."""
    issue = _create_task(project_dir, title=f"Research swarm {role}")
    roles = ["cdx", "cld", "gem", "grk", "final", "linker", "plan", "image"]
    names = [f"{issue.id}.{item}" for item in roles]
    envs = research_task_work_segment_env(
        issue.id,
        names,
        lead_name=f"{issue.id}.plan",
        declared=True,
    )
    env_by_name = dict(zip(names, envs, strict=True))
    member_name = f"{issue.id}.{role}"
    member_env = env_by_name[member_name]
    assert "SASE_SWARM_OWNER" not in member_env
    meta_dir = _write_meta(
        tmp_path / f"research_{role}",
        {
            "name": member_name,
            LAUNCH_BEAD_ID_FIELD: member_env[SASE_LAUNCH_BEAD_ID_ENV],
        },
    )
    monkeypatch.setenv(ARTIFACTS_DIR_ENV_VAR, str(meta_dir))

    assert swarm_owner_refusal(issue.id) is None
    _run_return(issue.id)
    _run_close([issue.id])
    with BeadProject(project_dir) as project:
        stored = project.show(issue.id)
        assert stored.return_record is not None
        assert stored.status is Status.CLOSED
