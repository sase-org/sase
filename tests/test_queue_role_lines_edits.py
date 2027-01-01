"""Role lines through queue edits, and a typed limit that an edit removed."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from sase.ace.tui.modals import WaitModalResult
from sase.axe.run_agent_wait_slot_state import (
    marker_queue_capacity_multiplier_state,
    marker_runner_condition_state,
)
from sase.axe.run_agent_wait_slots import _try_claim_runner_slot
from sase.macro.directive_edit import (
    PromptWaitDirective,
    set_prompt_queue,
    set_prompt_queue_capacity,
    set_prompt_wait_and_queue,
)
from sase.macro.directives import extract_prompt_directives
from sase.monitor.continuation_delivery import launch_wire_extra, queue_launch_prefix
from tests._queue_role_weight_helpers import attach_plan, boot_turn, read_turn
from tests._role_request_helpers import other_agent, worker_machine
from tests.ace.tui._agent_wait_resume_helpers import (
    FakeWaitResumeApp,
    make_waiting_agent,
)

ROOT = "20261229120000"
OTHER = "20261229120100"
CODER = "20261229120200"
LINE = "%q(6, p=20, role=worker)"
CONFIGURED = {"worker": {"weight": 4, "capacity": 7}}


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / ".sase"
    monkeypatch.setenv("SASE_HOME", str(path))
    return path


# -- rewriting the prompt ------------------------------------------------------


@pytest.mark.parametrize(
    ("edit", "plain"),
    [
        (PromptWaitDirective(capacity=3), "%queue(capacity=3, priority=5)\n"),
        (
            PromptWaitDirective(capacity=3, priority=1),
            "%queue(capacity=3, priority=1)\n",
        ),
        (PromptWaitDirective(capacity=3, clear_priority=True), "%queue(capacity=3)\n"),
        (PromptWaitDirective(clear_capacity=True), "%queue(priority=5)\n"),
        (PromptWaitDirective(), "%queue(capacity=10, priority=5)\n"),
        (None, ""),
    ],
)
def test_a_wait_edit_rewrites_only_the_plain_lines(
    edit: PromptWaitDirective | None, plain: str
) -> None:
    edited = set_prompt_wait_and_queue(f"%q:10 %q(p=5) {LINE}\n%wait:old\nGo", edit)
    assert edited == f"{LINE}\n{plain}Go"


def test_the_other_queue_edits_keep_the_role_lines() -> None:
    prompt = f"%q:10 %q(p=5) {LINE}\nGo"
    assert set_prompt_queue_capacity(prompt, 3) == (
        f"{LINE}\n%queue(capacity=3, priority=5)\nGo"
    )
    assert set_prompt_queue(prompt, capacity=3, priority=1) == (
        f"{LINE}\n%queue(capacity=3, priority=1)\nGo"
    )


# -- an edit of a queued agent -------------------------------------------------


def _claim(path: Path, prompt: str) -> bool:
    meta = read_turn(path)
    _, own = extract_prompt_directives(prompt)
    started, _parked = _try_claim_runner_slot(
        artifacts_dir=str(path),
        cl_name="cl",
        timestamp=path.name,
        directive_threshold=own.queue_capacity,
        directive_queue_capacity_multiplier=own.queue_capacity_multiplier,
        directive_priority=own.wait_priority,
        directive_queue_weight=meta["queue_weight"],
        directive_queue_weight_explicit=meta["queue_weight_explicit"],
        agent_meta=meta,
        claim=lambda: "started",
    )
    return started is not None


def _marker(path: Path) -> dict[str, Any]:
    marker: dict[str, Any] = json.loads((path / "waiting.json").read_text("utf-8"))
    return marker


def _limit(path: Path) -> tuple[object, object]:
    """Return the limit that a queued turn waits for, and who set it."""
    marker = _marker(path)
    if marker.get("queue_capacity_explicit") is False:
        return None, None
    return (
        marker.get("queue_capacity", marker.get("queue_capacity_multiplier")),
        "config" if marker.get("queue_capacity_from_role") else "typed",
    )


def _save(path: Path, **result: Any) -> None:
    """Save the edit panel of the queued agent in *path*."""
    marker = _marker(path)
    agent = make_waiting_agent(
        artifacts_dir=str(path),
        waiting_for=[],
        wait_duration=None,
        wait_until=None,
        slot_requested_at=marker["slot_requested_at"],
        wait_priority=marker["wait_priority"],
        wait_priority_explicit=marker["wait_priority_explicit"],
    )
    with patch(
        "sase.ace.tui.actions.agents._directive_persistence_update."
        "update_agent_artifact_index_for_marker_mutation"
    ):
        FakeWaitResumeApp()._apply_wait(
            str(path), agent, WaitModalResult(agents=[], time_token=None, **result)
        )


def _queued(home: Path, prompt: str, *, coder: bool) -> Path:
    """Queue a planner launched with *prompt*, or its coder, behind other work."""
    root = boot_turn(home, ROOT, prompt=f"%role:planner {prompt}")
    (root / "raw_prompt.md").write_text(f"{prompt}\nPlan", encoding="utf-8")
    if not coder:
        return root
    path = boot_turn(home, CODER, plan=attach_plan(root, role="code"))
    (path / "raw_prompt.md").write_text("Implement", encoding="utf-8")
    return path


def test_a_capacity_edit_of_a_planner_keeps_its_line_and_priority(home: Path) -> None:
    other_agent(home, 20.0, OTHER)
    own = "%q:10 %q(p=5)"
    with worker_machine(20):
        root = _queued(home, f"{own} {LINE}", coder=False)
        assert not _claim(root, own)
        _save(root, capacity=3)
        assert not _claim(root, own)
        assert _limit(root) == (3, "typed")
        assert _marker(root)["wait_priority"] == 5
        assert (root / "raw_prompt.md").read_text("utf-8") == (
            f"{LINE}\n%queue(capacity=3, priority=5)\nPlan"
        )
        coder = boot_turn(home, CODER, plan=attach_plan(root, role="code"))
        assert not _claim(coder, "")
    assert _limit(coder) == (6, "typed")


def test_an_edited_worker_goes_back_to_the_line_in_its_later_turns(home: Path) -> None:
    other_agent(home, 20.0, OTHER)
    with worker_machine(20):
        coder = _queued(home, LINE, coder=True)
        assert not _claim(coder, "")
        # This is what the edit panel opens with.
        assert (_limit(coder), _marker(coder)["wait_priority"]) == ((6, "typed"), 20)
        _save(coder, capacity=3, priority=20)
        assert not _claim(coder, "")
        assert _limit(coder) == (3, "typed")
        later = boot_turn(
            home, "20261229120300", plan=attach_plan(_root(home), coder, role="code")
        )
        assert not _claim(later, "")
        assert _limit(later) == (6, "typed")
        meta = read_turn(coder)
        assert meta["queue_capacity"] == 3
        follow_up = extract_prompt_directives(
            f"{queue_launch_prefix(meta, 'proj')}Go on"
        )[1]
    assert follow_up.queue_capacity is follow_up.wait_priority is None
    assert dict(follow_up.queue_roles) == {
        "worker": {"queue_capacity": 6, "priority": 20}
    }
    assert "queue_capacity" not in launch_wire_extra(meta)


def _root(home: Path) -> Path:
    return home / "projects" / "proj" / "artifacts" / "ace-run" / ROOT


def test_a_planners_follow_up_keeps_its_plain_limit() -> None:
    meta = {
        "agent_role": "planner",
        "queue_capacity": 10,
        "queue_capacity_explicit": True,
        "queue_roles": {"worker": {"queue_capacity": 20}},
    }
    with worker_machine(20):
        prefix = queue_launch_prefix(meta, "proj")
    own = extract_prompt_directives(f"{prefix}Go on")[1]
    assert own.queue_capacity == 10
    assert launch_wire_extra(meta)["queue_capacity"] == 10


# -- removing a limit ----------------------------------------------------------


@pytest.mark.parametrize("configured", [True, False])
@pytest.mark.parametrize(
    ("own", "line"),
    [("%q:3", "%q(w=4, role=worker)"), ("%q(0.5x)", ""), ("", LINE), ("%q:3", LINE)],
)
def test_a_removed_limit_stays_removed(
    home: Path, own: str, line: str, configured: bool
) -> None:
    other_agent(home, 20.0, OTHER)
    settings = CONFIGURED if configured else {"worker": {"weight": 4}}
    expected = (7, "config") if configured else (None, None)
    with (
        worker_machine(20),
        patch(
            "sase.core.runner_slots._queue_weight._role_config", return_value=settings
        ),
    ):
        coder = _queued(home, line, coder=True)
        assert not _claim(coder, own)
        assert _limit(coder)[1] == "typed"
        _save(coder, priority=4)
        for _poll in range(3):
            assert not _claim(coder, own)
            assert _limit(coder) == expected
        # A new limit after that is an edit like any other.
        _save(coder, capacity=5)
        for _poll in range(2):
            assert not _claim(coder, own)
            assert _limit(coder) == (5, "typed")
        _save(coder, capacity_multiplier=0.25)
        assert not _claim(coder, own)
        assert _limit(coder) == (0.25, "typed")


def test_a_removed_limit_leaves_the_prompt_but_not_the_priority(home: Path) -> None:
    other_agent(home, 20.0, OTHER)
    own = "%q:3 %q(p=5)"
    with worker_machine(20):
        root = _queued(home, f"{own} {LINE}", coder=False)
        assert not _claim(root, own)
        _save(root)
        assert not _claim(root, own)
    assert _limit(root) == (None, None)
    assert (root / "raw_prompt.md").read_text("utf-8") == (
        f"{LINE}\n%queue(priority=5)\nPlan"
    )
    assert "queue_capacity" not in read_turn(root)


@pytest.mark.parametrize(
    ("marker", "cleared"),
    [
        # The edit leaves no number.
        ({"queue_capacity_explicit": False}, True),
        # A poll of a turn that never had a limit.
        ({"queue_capacity_explicit": False, "queue_capacity": 0}, False),
        ({"queue_capacity_explicit": False, "wait_runners": 0}, False),
        ({}, False),
        # A poll after the edit, with and without a configured limit.
        (
            {
                "queue_capacity_explicit": False,
                "queue_capacity": 0,
                "queue_capacity_cleared": True,
            },
            True,
        ),
        (
            {
                "queue_capacity_explicit": True,
                "queue_capacity": 7,
                "queue_capacity_from_role": True,
                "queue_capacity_cleared": True,
            },
            True,
        ),
    ],
)
def test_only_an_edit_reads_as_a_removed_limit(
    marker: dict[str, Any], cleared: bool
) -> None:
    marker = {"slot_requested_at": "x", **marker}
    assert marker_runner_condition_state(marker, 3) == (
        (None, False) if cleared else (3, True)
    )
    assert marker_queue_capacity_multiplier_state(
        marker, 0.5, integer_capacity=None
    ) == (None if cleared else 0.5)


def test_a_number_from_an_older_tui_beats_a_stale_mark() -> None:
    marker = {
        "slot_requested_at": "x",
        "queue_capacity_explicit": True,
        "queue_capacity": 5,
        "queue_capacity_cleared": True,
    }
    assert marker_runner_condition_state(marker, 3) == (5, True)
