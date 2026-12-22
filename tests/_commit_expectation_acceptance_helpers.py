"""Launch, turn, and settlement drivers for the expected-commit acceptance tests.

Not a conftest so files opt in by importing the helpers directly. Import
``open_assigned_beads`` to give a module the autouse bead-store isolation and
``notes_fixture`` to give it the ``notes`` fixture. Names are public so the
``test_commit_expectation_acceptance_*`` modules can share them without
importing ``_``-prefixed names across files.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.axe.commit_expectation_stamp import (
    COMMIT_EXPECTATION_FIELD,
    apply_launch_commit_expectation,
    consume_commit_expectation_request,
)
from sase.axe.run_agent_exec_finalize import (
    _settle_commit_expectation as finalize_settle,
)
from sase.bead.model import PhaseSize
from sase.bead.work import epic_work_segment_env
from sase.bead.work_plan import EpicWorkPlan, _PhaseAssignment
from sase.core.agent_artifact_paths import canonical_agent_artifact_path
from sase.finalizers import commit_expectation_facts as facts_module
from sase.finalizers import commit_expectation_publish as publish
from sase.finalizers.commit_expectation_advisory import (
    build_commit_expectation_advisory,
)
from sase.finalizers.commit_expectation_facts import _AssignedBeadFact
from sase.finalizers.commit_expectation_publish import NOTIFICATION_SENDER
from sase.finalizers.commit_expectation_settlement import (
    latest_commit_expectation_record,
)
from sase.finalizers.commit_expectation_surfaces import commit_expectation_line
from sase.notifications.store import load_notifications

PROJECT = "proj"
PLAN_REF = "plan:202612/rollout.md"
SHA = "c" * 40


@pytest.fixture(autouse=True)
def open_assigned_beads(monkeypatch: pytest.MonkeyPatch) -> None:
    """Read every assigned bead as open, without touching a bead store."""
    monkeypatch.delenv("SASE_SDD_BEADS_DIR", raising=False)
    monkeypatch.setattr(
        facts_module,
        "_read_assigned_bead",
        lambda bead_id, _dir, _meta: _AssignedBeadFact(bead_id=bead_id, closed=False),
    )


@pytest.fixture(name="notes")
def notes_fixture(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str]]:
    """Collect the bead notes the settlement would have appended."""
    written: list[tuple[str, str, str]] = []

    def _writer(project: str, bead_id: str, text: str) -> None:
        written.append((project, bead_id, text))

    monkeypatch.setattr(publish, "_append_bead_note", _writer)
    return written


def _phase(
    bead_id: str,
    wave: int,
    *,
    expect_commit: bool = True,
    size: PhaseSize = PhaseSize.SMALL,
) -> _PhaseAssignment:
    return _PhaseAssignment(
        bead_id=bead_id,
        agent_name=bead_id,
        waits_on=(),
        blocker_bead_ids=(),
        wave=wave,
        size=size,
        expect_commit=expect_commit,
    )


def epic_envs(
    *expect_commits: bool,
    sizes: tuple[PhaseSize, ...] | None = None,
    **kwargs: Any,
) -> tuple[dict[str, str], ...]:
    """Return ``sase bead work`` segment envs: one per phase, then the lander."""
    waves = tuple(
        (
            _phase(
                f"e1.{index}",
                index - 1,
                expect_commit=expect,
                size=(sizes[index - 1] if sizes is not None else PhaseSize.SMALL),
            ),
        )
        for index, expect in enumerate(expect_commits, start=1)
    )
    plan = EpicWorkPlan(
        epic_id="e1",
        launch_tag_id="e1",
        total_phase_count=len(waves),
        phase_bead_ids=tuple(wave[0].bead_id for wave in waves),
        waves=waves,
        land_agent_name="e1.land",
        land_waits_on=tuple(wave[0].bead_id for wave in waves),
    )
    return epic_work_segment_env(plan, plan_ref=PLAN_REF, **kwargs)


def launch_stamp(
    env: Mapping[str, str] | None = None, *, role: str | None = None
) -> dict[str, Any] | None:
    """Stamp a child's metadata the way the runner does from its launch env."""
    meta: dict[str, Any] = {}
    apply_launch_commit_expectation(
        meta,
        request=consume_commit_expectation_request(dict(env or {})),
        agent_session_role=role,
    )
    return meta.get(COMMIT_EXPECTATION_FIELD)


def commit_marker(method: str = "create_commit", **overrides: Any) -> dict[str, Any]:
    marker: dict[str, Any] = {
        "method": method,
        "run_id": "run",
        "cwd": "/repo",
        "result": SHA,
        "commit_sha": SHA,
        "pushed": True,
    }
    marker.update(overrides)
    return marker


def make_turn(
    timestamp: str,
    stamp: Mapping[str, Any] | None,
    *,
    name: str = "e1.1",
    markers: list[dict[str, Any]] | None = None,
    finalizer_result: Mapping[str, Any] | None = None,
    reason: str | None = None,
    **meta_extra: Any,
) -> Path:
    path = canonical_agent_artifact_path(PROJECT, "ace-run", timestamp)
    path.mkdir(parents=True)
    meta: dict[str, Any] = {"name": name, "cl_name": "gh_org__proj", **meta_extra}
    if stamp is not None:
        meta[COMMIT_EXPECTATION_FIELD] = dict(stamp)
    if reason is not None:
        meta["output_variables"] = {"NO_COMMIT_REASON": reason}
    write_meta(path, meta)
    if markers is not None:
        (path / "commit_results.json").write_text(json.dumps(markers), encoding="utf-8")
    if finalizer_result is not None:
        (path / "finalizer_result.json").write_text(
            json.dumps(finalizer_result), encoding="utf-8"
        )
    return path


def read_meta(turn: Path) -> dict[str, Any]:
    return json.loads((turn / "agent_meta.json").read_text(encoding="utf-8"))


def write_meta(turn: Path, meta: Mapping[str, Any]) -> None:
    (turn / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")


def finalize(turn: Path, loop_outcome: str = "completed") -> None:
    """Run the agent runner's finalize-step settlement hook for *turn*."""
    finalize_settle(
        SimpleNamespace(artifacts_dir=str(turn)),  # type: ignore[arg-type]
        SimpleNamespace(current_artifacts_dir=str(turn), loop_outcome=loop_outcome),  # type: ignore[arg-type]
    )


def advise(
    turn: Path, *, staged_monitor: Mapping[str, Any] | None = None
) -> dict[str, Any] | None:
    """Return the live ``sase final context`` advisory for a clean tree."""
    return build_commit_expectation_advisory(
        turn,
        pending_commit_repo_kinds=(),
        staged_handoff_kind=None if staged_monitor is None else "monitor",
        staged_handoff_payload=staged_monitor,
    )


def settled_status(turn: Path) -> str | None:
    found = latest_commit_expectation_record(turn)
    return None if found is None else found[1].status.status


def settled_line(turn: Path) -> str | None:
    found = latest_commit_expectation_record(turn)
    return None if found is None else commit_expectation_line(found[1])


def our_notifications() -> list[Any]:
    return [n for n in load_notifications() if n.sender == NOTIFICATION_SENDER]
