"""Bead and recovery goal bindings for host-composed attach children."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sase.agent._agent_session_attach_types import AgentSessionAttachLaunchPlan
from sase.agent.hijack.recovery_successor import RECOVERY_LINEAGE_ENV
from sase.axe.run_agent_directive_metadata import (
    AgentMetadataInputs,
    build_agent_meta,
)
from sase.bead.assigned_bead import resolve_assigned_bead_id
from sase.macro.directives import extract_prompt_directives
from tests.agent._recovery_bootstrap_shared import lineage


def _inputs(
    workdir: Path,
    *,
    bead_id: str | None = None,
    preserved: dict[str, Any] | None = None,
    epic_work: dict[str, Any] | None = None,
) -> AgentMetadataInputs:
    return AgentMetadataInputs(
        workspace_dir=str(workdir),
        workspace_num=0,
        output_path=None,
        bead_id=bead_id,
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
        preserved=dict(preserved or {}),
        epic_work=dict(epic_work or {}),
        cl_name=None,
    )


def _build(
    workdir: Path,
    *,
    bead_id: str | None = None,
    preserved: dict[str, Any] | None = None,
    epic_work: dict[str, Any] | None = None,
    attach_plan: AgentSessionAttachLaunchPlan | None = None,
    agent_name: str = "worker",
) -> dict[str, Any]:
    _, directives = extract_prompt_directives("Do the work")
    return build_agent_meta(
        _inputs(workdir, bead_id=bead_id, preserved=preserved, epic_work=epic_work),
        directives=directives,
        agent_name=agent_name,
        agent_tribe=None,
        agent_session_attach_plan=attach_plan,
        clan_membership_plan=None,
    )


def _write_meta(artifacts_dir: Path, meta: dict[str, Any]) -> Path:
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    (artifacts_dir / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return artifacts_dir


def _attach_plan(
    parent_dir: Path,
    *,
    role: str,
    host_composed: bool,
    predecessor_dir: Path | None = None,
) -> AgentSessionAttachLaunchPlan:
    return AgentSessionAttachLaunchPlan(
        parent_arg="sess",
        suffix_arg="@",
        parent_name="sess",
        parent_base="sess",
        parent_timestamp="20261215120000",
        parent_artifacts_dir=str(parent_dir),
        role_suffix=f"--{role}",
        agent_name=f"sess--{role}",
        agent_session_role=role,
        parent_agent_session_member_name="sess",
        parent_agent_session_role_suffix="--0",
        parent_needs_rename=False,
        parent_project_name="proj",
        host_composed=host_composed,
        predecessor_artifacts_dir=(
            str(predecessor_dir) if predecessor_dir is not None else None
        ),
    )


def test_host_composed_code_child_inherits_predecessor_bead_id(
    tmp_path: Path,
) -> None:
    parent = _write_meta(tmp_path / "planner", {"name": "sess--plan"})
    predecessor = _write_meta(tmp_path / "gate", {"bead_id": "sase-21q"})
    child_dir = tmp_path / "code"

    meta = _build(
        tmp_path,
        attach_plan=_attach_plan(
            parent, role="code", host_composed=True, predecessor_dir=predecessor
        ),
        agent_name="sess--code",
    )
    _write_meta(child_dir, meta)

    assert meta["bead_id"] == "sase-21q"
    assert resolve_assigned_bead_id(env={}, artifacts_dir=child_dir) == "sase-21q"


def test_launch_time_bead_id_is_kept(tmp_path: Path) -> None:
    parent = _write_meta(tmp_path / "parent", {"name": "sess"})
    predecessor = _write_meta(
        tmp_path / "gate", {"name": "sess--gate", "bead_id": "sase-21q"}
    )

    meta = _build(
        tmp_path,
        bead_id="sase-launch",
        attach_plan=_attach_plan(
            parent, role="code", host_composed=True, predecessor_dir=predecessor
        ),
        agent_name="sess--code",
    )

    assert meta["bead_id"] == "sase-launch"


def test_only_recovery_inherits_the_interrupted_members_goal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent = _write_meta(tmp_path / "parent", {"goal_id": "root"})
    predecessor = _write_meta(tmp_path / "worker", {"goal": "original"})
    plan = _attach_plan(
        parent, role="code", host_composed=True, predecessor_dir=predecessor
    )
    monkeypatch.delenv(RECOVERY_LINEAGE_ENV, raising=False)
    assert "goal_id" not in _build(tmp_path, attach_plan=plan)

    monkeypatch.setenv(
        RECOVERY_LINEAGE_ENV, json.dumps(lineage(predecessor="sess--worker"))
    )
    child = _build(tmp_path, bead_id="sase-launch", attach_plan=plan)
    assert child["goal_id"] == "original" and child["bead_id"] == "sase-launch"
    _write_meta(predecessor, {})
    assert "goal_id" not in _build(tmp_path, attach_plan=plan)


def test_launch_time_phase_bead_id_blocks_inheritance(tmp_path: Path) -> None:
    parent = _write_meta(tmp_path / "parent", {"name": "sess"})
    predecessor = _write_meta(
        tmp_path / "gate", {"name": "sess--gate", "bead_id": "sase-21q"}
    )

    meta = _build(
        tmp_path,
        epic_work={"phase_bead_id": "sase-phase"},
        attach_plan=_attach_plan(
            parent, role="code", host_composed=True, predecessor_dir=predecessor
        ),
        agent_name="sess--code",
    )

    assert meta["phase_bead_id"] == "sase-phase"
    assert "bead_id" not in meta


def test_human_attach_does_not_inherit(tmp_path: Path) -> None:
    parent = _write_meta(tmp_path / "parent", {"name": "sess", "bead_id": "sase-21q"})
    predecessor = _write_meta(
        tmp_path / "gate", {"name": "sess--gate", "bead_id": "sase-21q"}
    )

    meta = _build(
        tmp_path,
        attach_plan=_attach_plan(
            parent, role="code", host_composed=False, predecessor_dir=predecessor
        ),
        agent_name="sess--code",
    )

    assert "bead_id" not in meta


def test_parent_bead_used_when_predecessor_has_none(tmp_path: Path) -> None:
    parent = _write_meta(
        tmp_path / "parent", {"name": "sess", "bead_id": "sase-parent"}
    )
    predecessor = _write_meta(tmp_path / "gate", {"name": "sess--gate"})

    meta = _build(
        tmp_path,
        attach_plan=_attach_plan(
            parent, role="code", host_composed=True, predecessor_dir=predecessor
        ),
        agent_name="sess--code",
    )

    assert meta["bead_id"] == "sase-parent"


def test_phase_and_epic_ids_copy_and_invalid_values_are_ignored(
    tmp_path: Path,
) -> None:
    parent = _write_meta(tmp_path / "parent", {"name": "sess"})
    predecessor = _write_meta(
        tmp_path / "gate",
        {
            "name": "sess--gate",
            "bead_id": "  sase-21q  ",
            "phase_bead_id": "sase-21q.1",
            "epic_bead_id": "sase-21q.e",
        },
    )

    meta = _build(
        tmp_path,
        attach_plan=_attach_plan(
            parent, role="code", host_composed=True, predecessor_dir=predecessor
        ),
        agent_name="sess--code",
    )

    assert meta["bead_id"] == "sase-21q"
    assert meta["phase_bead_id"] == "sase-21q.1"
    assert meta["epic_bead_id"] == "sase-21q.e"

    junk = _write_meta(
        tmp_path / "junk",
        {
            "name": "sess--gate",
            "bead_id": "  ",
            "phase_bead_id": 123,
            "epic_bead_id": None,
        },
    )
    ignored = _build(
        tmp_path,
        attach_plan=_attach_plan(
            parent, role="code", host_composed=True, predecessor_dir=junk
        ),
        agent_name="sess--code",
    )

    assert "bead_id" not in ignored
    assert "phase_bead_id" not in ignored
    assert "epic_bead_id" not in ignored


def test_missing_or_corrupt_predecessor_metadata_is_ignored(
    tmp_path: Path,
) -> None:
    parent = _write_meta(tmp_path / "parent", {"name": "sess"})
    missing = tmp_path / "missing"

    meta = _build(
        tmp_path,
        attach_plan=_attach_plan(
            parent, role="code", host_composed=True, predecessor_dir=missing
        ),
        agent_name="sess--code",
    )

    assert "bead_id" not in meta
    assert "phase_bead_id" not in meta
    assert "epic_bead_id" not in meta

    corrupt = tmp_path / "corrupt"
    corrupt.mkdir()
    (corrupt / "agent_meta.json").write_text("{not json", encoding="utf-8")
    from_corrupt = _build(
        tmp_path,
        attach_plan=_attach_plan(
            parent, role="code", host_composed=True, predecessor_dir=corrupt
        ),
        agent_name="sess--code",
    )

    assert "bead_id" not in from_corrupt
    assert "phase_bead_id" not in from_corrupt
    assert "epic_bead_id" not in from_corrupt
