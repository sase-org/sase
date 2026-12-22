"""Single-turn anchors: advisory, evidence, and settlement for one agent run.

Covers a committing or clean run, agreement between the live advisory and the
settled record, the never-stamped roles, relaunches and in-process retries, and
the fallback when the feature itself errors.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from sase.ace.tui.models.agent_commit_expectation import (
    COMMIT_EXPECTATION_LOUD_STYLE,
    COMMIT_EXPECTATION_QUIET_STYLE,
    load_agent_commit_expectation,
)
from sase.agent.launch_types import AgentLaunchResult
from sase.axe.commit_expectation_stamp import (
    MODE_REQUIRED,
    NO_COMMIT_REASON_ARCHIVE_FILENAME,
    SOURCE_ROLE_CODE,
    SOURCE_WORK_PHASE_BEAD,
    relaunch_commit_expectation_env,
)
from sase.axe.run_agent_exec_attempts import snapshot_attempt
from sase.finalizers import _commit_expectation_settle as settle_engine
from sase.finalizers.commit_expectation_settlement import (
    COMMIT_EXPECTATION_ERROR_FILENAME,
    COMMIT_EXPECTATION_STATUS_FILENAME,
    latest_commit_expectation_record,
)
from sase.finalizers.commit_expectation_surfaces import commit_expectation_line
from tests._commit_expectation_acceptance_helpers import (
    advise,
    commit_marker,
    epic_envs,
    finalize,
    launch_stamp,
    make_turn,
    notes_fixture,  # noqa: F401 (registers the ``notes`` fixture)
    open_assigned_beads,  # noqa: F401 (registers the autouse fixture)
    our_notifications,
    read_meta,
    settled_line,
    settled_status,
    write_meta,
)

ALREADY_DONE = "already_done: the parser fix landed in commit 4f2c9e1 earlier"
BLOCKED = "blocked: the migration needs sudo to install the system package"


def _direct_approval_env(tmp_path: Path) -> dict[str, str]:
    """Return the child env the direct-approval coder ladder launches with."""
    from sase.main.plan_direct_approval_launch import launch_coder_once

    seen: list[dict[str, str]] = []

    def _fake_launch(_prompt: str, extra_env: Any = None, **_kwargs: Any) -> Any:
        seen.append(dict(extra_env or {}))
        return [
            AgentLaunchResult(
                pid=1,
                workspace_num=1,
                workspace_dir="/tmp/ws",
                output_path="/tmp/out",
                artifacts_dir="/tmp/art",
                agent_name="coder",
            )
        ]

    with patch(
        "sase.agent.launch_cwd.launch_agents_from_cwd", side_effect=_fake_launch
    ):
        launch_coder_once("+demo #coder(plan:202612/work.md)", tmp_path / "work.md")
    [env] = seen
    return env


def _deferral_result() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "status": "deferred",
        "instances": [
            {
                "instance_id": "commit",
                "status": "deferred",
                "deferral": {"reason": "generated_output", "paths": ["a"]},
                "evidence": [{"kind": "deferred_repo", "value": "chezmoi:generated:a"}],
            }
        ],
    }


def _set_reason(turn: Path, reason: str) -> None:
    """Record ``NO_COMMIT_REASON`` the way ``sase var set`` leaves it."""
    meta = read_meta(turn)
    meta.setdefault("output_variables", {})["NO_COMMIT_REASON"] = reason
    write_meta(turn, meta)


def test_committing_fallback_coder_sees_no_advisory_and_no_chip(
    tmp_path: Path, notes: list[tuple[str, str, str]]
) -> None:
    stamp = launch_stamp(_direct_approval_env(tmp_path))
    assert stamp is not None and stamp["source"] == SOURCE_ROLE_CODE
    turn = make_turn("20261215100000", stamp, name="coder", markers=[commit_marker()])

    assert advise(turn) is None
    finalize(turn)

    assert settled_status(turn) == "met"
    assert settled_line(turn) == "met · 1 commit"
    view = load_agent_commit_expectation(str(turn))
    assert view is not None and view.chip_label is None and view.detail_line is None
    assert our_notifications() == [] and notes == []


@pytest.mark.parametrize(
    ("reason", "status", "loud", "kind"),
    [
        (ALREADY_DONE, "explained", False, "already_done"),
        (BLOCKED, "explained", True, "blocked"),
        (None, "unexplained", True, "unexplained"),
    ],
)
def test_clean_phase_worker_gets_the_ladder_and_settles_with_the_right_loudness(
    notes: list[tuple[str, str, str]],
    reason: str | None,
    status: str,
    loud: bool,
    kind: str,
) -> None:
    phase_env, _land = epic_envs(True)
    stamp = launch_stamp(phase_env)
    assert stamp is not None and stamp["source"] == SOURCE_WORK_PHASE_BEAD
    turn = make_turn("20261215100000", stamp, phase_bead_id="e1.1")

    advisory = advise(turn)
    assert advisory is not None and advisory["satisfied"] is False
    assert "NO_COMMIT_REASON" in advisory["ladder"][-1]
    if reason is not None:
        _set_reason(turn, reason)
        advisory = advise(turn)
        assert advisory is not None and advisory["satisfied"] is True
    finalize(turn)

    found = latest_commit_expectation_record(turn)
    assert found is not None
    record = found[1]
    assert record.status.status == status and record.status.loud is loud
    line = commit_expectation_line(record)
    assert line.startswith(f"NO COMMIT ({kind}): ")
    if reason is not None:
        assert line.startswith(f"NO COMMIT ({kind}):{reason.split(':', 1)[1]}")
    # Light adjudication: ``already_done`` with the bead still open warns.
    assert ("is still open" in line) is (kind == "already_done")
    view = load_agent_commit_expectation(str(turn))
    assert view is not None and view.chip_label is not None
    assert view.style == (
        COMMIT_EXPECTATION_LOUD_STYLE if loud else COMMIT_EXPECTATION_QUIET_STYLE
    )
    assert len(our_notifications()) == (1 if loud else 0)
    [(_project, bead_id, text)] = notes
    assert bead_id == "e1.1" and text.startswith(f"{line} (agent e1.1)")


@pytest.mark.parametrize(
    ("markers", "finalizer_result", "status"),
    [
        pytest.param(
            [commit_marker("sdd_commit", repo_name="beads")],
            None,
            "unexplained",
            id="sdd",
        ),
        pytest.param(
            [
                commit_marker(
                    cwd="/ws/sase/repos/linked/sase-core", repo_name="sase-core"
                )
            ],
            None,
            "met",
            id="linked-only",
        ),
        pytest.param([commit_marker()], _deferral_result(), "met", id="mixed"),
        pytest.param(None, _deferral_result(), "met", id="deferral-only"),
        pytest.param(None, None, "unexplained", id="final-none"),
    ],
)
def test_live_advisory_and_settled_record_agree_on_the_evidence(
    markers: list[dict[str, Any]] | None,
    finalizer_result: dict[str, Any] | None,
    status: str,
) -> None:
    # ``final-none`` is a ``%final:none`` or finalizers-disabled run: no
    # commit receipt and no finalizer result, yet the stamp still decides.
    stamp = launch_stamp(role="code")
    assert stamp is not None
    turn = make_turn(
        "20261215100000",
        stamp,
        name="coder",
        workspace_dir="/ws",
        markers=markers,
        finalizer_result=finalizer_result,
    )

    advisory = advise(turn)
    finalize(turn)

    assert settled_status(turn) == status
    assert (advisory is None) is (status == "met")


@pytest.mark.parametrize("role", ["plan", "research", None])
def test_landers_planners_and_researchers_are_never_stamped(
    notes: list[tuple[str, str, str]], role: str | None
) -> None:
    (_phase_env, land_env) = epic_envs(True)
    env = land_env if role is None else {}
    stamp = launch_stamp(env, role=role)
    assert stamp is None
    turn = make_turn("20261215100000", stamp, name="e1.land")

    assert advise(turn) is None
    finalize(turn)

    assert not (turn / COMMIT_EXPECTATION_STATUS_FILENAME).exists()
    assert load_agent_commit_expectation(str(turn)) is None
    assert our_notifications() == [] and notes == []


def test_phase_relaunched_by_bead_id_starts_a_fresh_assignment(
    notes: list[tuple[str, str, str]],
) -> None:
    (env,) = epic_envs(True, launch_names=frozenset({"e1.1"}))
    first = launch_stamp(env)
    assert first is not None and first["mode"] == MODE_REQUIRED
    failed = make_turn("20261215100000", first, phase_bead_id="e1.1", reason=BLOCKED)
    finalize(failed)
    assert settled_status(failed) == "explained" and len(notes) == 1

    relaunched = launch_stamp(relaunch_commit_expectation_env(read_meta(failed)))
    assert relaunched is not None
    assert relaunched["source"] == SOURCE_WORK_PHASE_BEAD
    assert relaunched["assignment_id"] != first["assignment_id"]
    retry = make_turn(
        "20261215100100",
        relaunched,
        parent_timestamp=failed.name,
        phase_bead_id="e1.1",
    )

    # The old run's reason never satisfies the new assignment.
    advisory = advise(retry)
    assert advisory is not None and advisory["satisfied"] is False
    finalize(retry)

    assert settled_status(retry) == "unexplained"
    assert settled_status(failed) == "explained"
    assert len(notes) == 2 and len(our_notifications()) == 2


def test_in_process_retry_archives_a_stale_reason(
    notes: list[tuple[str, str, str]],
) -> None:
    stamp = launch_stamp(role="code")
    turn = make_turn("20261215100000", stamp, name="coder", reason=ALREADY_DONE)
    advisory = advise(turn)
    assert advisory is not None and advisory["satisfied"] is True

    snapshot_attempt(
        str(turn),
        1,
        status="failed",
        start_epoch=1.0,
        end_epoch=2.0,
        error_full="boom",
        error_snippet="boom",
        model="opus",
        used_fallback=False,
    )

    archived = turn / "attempts" / "01" / NO_COMMIT_REASON_ARCHIVE_FILENAME
    assert json.loads(archived.read_text()) == {"NO_COMMIT_REASON": ALREADY_DONE}
    advisory = advise(turn)
    assert advisory is not None and advisory["satisfied"] is False
    finalize(turn)
    assert settled_status(turn) == "unexplained"


def test_feature_errors_fall_back_with_a_diagnostic(
    monkeypatch: pytest.MonkeyPatch, notes: list[tuple[str, str, str]]
) -> None:
    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("core unavailable")

    monkeypatch.setattr(settle_engine, "project_session_commit_status", _boom)
    monkeypatch.setattr(
        "sase.finalizers.commit_expectation_advisory.gather_assignment_facts", _boom
    )
    stamp = launch_stamp(role="code")
    turn = make_turn("20261215100000", stamp, name="coder")

    assert advise(turn) is None
    finalize(turn)

    assert not (turn / COMMIT_EXPECTATION_STATUS_FILENAME).exists()
    error = json.loads((turn / COMMIT_EXPECTATION_ERROR_FILENAME).read_text())
    assert "core unavailable" in error["error"]
    assert load_agent_commit_expectation(str(turn)) is None
    assert our_notifications() == [] and notes == []
