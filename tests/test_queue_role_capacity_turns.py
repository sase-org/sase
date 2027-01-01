"""The role limit that a turn records, through the real admission engine."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from sase.axe import run_agent_wait_slots
from sase.axe.run_agent_helpers import create_followup_artifacts
from sase.axe.run_agent_markers import record_run_started_at
from sase.axe.run_agent_successor_admission import (
    admit_inprocess_successor,
    prompt_types_capacity,
)
from sase.axe.run_agent_wait_slots import try_claim_runner_slot_without_parking
from sase.core.runner_slots.role_capacity import read_role_capacity
from sase.core.runner_slots.role_grant import GRANT_QUEUED, new_role_grant
from sase.monitor.continuation_delivery import queue_launch_prefix
from sase.turns.member import create_agent_session_turn_member
from tests._queue_role_weight_helpers import (
    PHASE,
    boot_turn,
    direct_phase_request,
    finish,
    machine,
    own_process_fields,
    planner,
    read_turn,
    try_admit,
)

CODER = "20261229120100"
SHARE = {"role": "worker", "queue_capacity_multiplier": 0.75}
UNITS = {"role": "worker", "queue_capacity": 16}
_TYPED_KEYS = {"queue_capacity", "queue_capacity_explicit", "queue_capacity_multiplier"}


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    return tmp_path / ".sase"


@contextmanager
def _worker(capacity: object = "0.75x") -> Iterator[dict[str, Any]]:
    """Configure the worker role, and yield its settings for a later edit."""
    settings: dict[str, Any] = {"weight": 4, "capacity": capacity}
    with patch(
        "sase.core.runner_slots._queue_weight._role_config",
        return_value={"worker": settings},
    ):
        yield settings


def _phase(home: Path, prompt: str = "Do work", **kwargs: Any) -> Path:
    return boot_turn(
        home,
        CODER,
        prompt=prompt,
        epic_work=dict(PHASE),
        commit_request=direct_phase_request(),
        **kwargs,
    )


def _typed(path: Path | str) -> dict[str, Any]:
    return {key: value for key, value in read_turn(path).items() if key in _TYPED_KEYS}


class _Runner:
    """One runner's polls, which all share its in-memory metadata."""

    def __init__(self, path: Path, **directives: Any) -> None:
        self.path = path
        self.meta = read_turn(path)
        self.directives = directives

    def poll(self) -> bool:
        started, _parked = run_agent_wait_slots._try_claim_runner_slot(
            artifacts_dir=str(self.path),
            cl_name="cl",
            timestamp=self.path.name,
            **{"directive_threshold": None, **self.directives},
            directive_queue_weight=self.meta["queue_weight"],
            directive_queue_weight_explicit=self.meta["queue_weight_explicit"],
            agent_meta=self.meta,
            claim=lambda: record_run_started_at(str(self.path), self.meta),
        )
        return started is not None

    def edit_marker(self, **fields: Any) -> None:
        """Type another limit for the parked turn, as the wait modal does."""
        marker = self.path / "waiting.json"
        waiting = json.loads(marker.read_text("utf-8"))
        for key in (*_TYPED_KEYS, "queue_capacity_from_role"):
            waiting.pop(key, None)
        marker.write_text(json.dumps({**waiting, **fields}), "utf-8")


def _busy(home: Path) -> Path:
    """Write another agent that leaves no room under any limit of this machine."""
    return planner(
        home,
        "20261229120200",
        name="other",
        agent_session="other",
        queue_weight=30.0,
        runner_claim_owner_key="20261229120200",
    )


# -- the claim ----------------------------------------------------------------


@pytest.mark.parametrize(("capacity", "record"), [("0.75x", SHARE), (16, UNITS)])
@pytest.mark.parametrize("parks", [False, True])
def test_a_started_worker_keeps_the_limit_it_was_admitted_under(
    home: Path, capacity: object, record: dict[str, Any], parks: bool
) -> None:
    with _worker(capacity) as settings:
        worker = _phase(home)
        assert read_turn(worker)["role_capacity"] == record
        runner = _Runner(worker)
        if parks:
            with machine(2):
                assert not runner.poll()
        with machine(32):
            assert runner.poll()
        settings["capacity"] = 2
    assert read_turn(worker)["run_started_at"]
    assert not (worker / "waiting.json").exists()
    assert read_turn(worker)["role_capacity"] == record
    assert runner.meta["role_capacity"] == record
    assert _typed(worker) == {}


def test_a_role_edit_while_queued_is_what_the_turn_records(home: Path) -> None:
    with _worker() as settings:
        worker = _phase(home)
        runner = _Runner(worker)
        with machine(2):
            assert not runner.poll()
            settings["capacity"] = 16
            assert not runner.poll()
        # The stamp says what the turn was launched with until it is admitted.
        assert read_turn(worker)["role_capacity"] == SHARE
        with machine(32):
            assert runner.poll()
    assert read_turn(worker)["role_capacity"] == UNITS
    assert runner.meta["role_capacity"] == UNITS


def test_a_limit_removed_from_the_role_leaves_no_record(home: Path) -> None:
    with _worker() as settings:
        worker = _phase(home)
        runner = _Runner(worker)
        with machine(2):
            assert not runner.poll()
            del settings["capacity"]
            assert not runner.poll()
        marker = json.loads((worker / "waiting.json").read_text("utf-8"))
        assert (marker["queue_capacity"], marker["queue_capacity_explicit"]) == (
            0,
            False,
        )
        with machine(32):
            assert runner.poll()
    assert "role_capacity" not in read_turn(worker)
    assert "role_capacity" not in runner.meta
    assert _typed(worker) == {}


def test_a_typed_edit_replaces_the_role_and_then_its_own_older_form(
    home: Path,
) -> None:
    busy = _busy(home)
    with _worker():
        worker = _phase(home)
        runner = _Runner(worker)
        with machine(32):
            assert not runner.poll()
            runner.edit_marker(queue_capacity=8, queue_capacity_explicit=True)
            assert not runner.poll()
            runner.edit_marker(queue_capacity_multiplier=0.5)
            assert not runner.poll()
            finish(busy)
            assert runner.poll()
    for meta in (read_turn(worker), runner.meta):
        assert meta["queue_capacity_multiplier"] == 0.5
        assert not {"queue_capacity", "queue_capacity_explicit"} & meta.keys()
        assert "role_capacity" not in meta


def test_a_typed_share_edited_to_units_leaves_only_the_units(home: Path) -> None:
    busy = _busy(home)
    with _worker():
        worker = _phase(home, "%q:0.5x\nDo work")
        assert "role_capacity" not in read_turn(worker)
        runner = _Runner(worker, directive_queue_capacity_multiplier=0.5)
        with machine(32):
            assert not runner.poll()
            runner.edit_marker(queue_capacity=8, queue_capacity_explicit=True)
            finish(busy)
            assert runner.poll()
    for meta in (read_turn(worker), runner.meta):
        assert (meta["queue_capacity"], meta["queue_capacity_explicit"]) == (8, True)
        assert not {"queue_capacity_multiplier", "role_capacity"} & meta.keys()


@pytest.mark.parametrize("parks", [False, True])
def test_a_role_line_limit_stays_in_its_own_record(home: Path, parks: bool) -> None:
    with _worker():
        worker = _phase(home, "%q(0.5x, role=worker)\nDo work")
        assert "role_capacity" not in read_turn(worker)
        runner = _Runner(worker)
        with machine(32):
            if parks:
                # A line's limit may pass a small machine limit, so fill it instead.
                busy = _busy(home)
                assert not runner.poll()
                finish(busy)
            assert runner.poll()
    for meta in (read_turn(worker), runner.meta):
        assert meta["queue_roles"] == {"worker": {"queue_capacity_multiplier": 0.5}}
        assert not {*_TYPED_KEYS, "role_capacity"} & meta.keys()


def test_an_edit_of_a_role_line_limit_is_recorded_as_typed(home: Path) -> None:
    busy = _busy(home)
    with _worker():
        worker = _phase(home, "%q(0.5x, role=worker)\nDo work")
        runner = _Runner(worker)
        with machine(32):
            assert not runner.poll()
            runner.edit_marker(queue_capacity=8, queue_capacity_explicit=True)
            finish(busy)
            assert runner.poll()
    for meta in (read_turn(worker), runner.meta):
        assert (meta["queue_capacity"], meta["queue_capacity_explicit"]) == (8, True)
        assert "role_capacity" not in meta


def test_removing_a_role_line_limit_records_the_configured_one(home: Path) -> None:
    busy = _busy(home)
    with _worker():
        worker = _phase(home, "%q(0.5x, role=worker)\nDo work")
        runner = _Runner(worker)
        with machine(32):
            assert not runner.poll()
            runner.edit_marker(queue_capacity_explicit=False)
            assert not runner.poll()
            finish(busy)
            assert runner.poll()
    for meta in (read_turn(worker), runner.meta):
        assert meta["role_capacity"] == SHARE
        assert not _TYPED_KEYS & meta.keys()


# -- launch metadata ------------------------------------------------------------


def test_a_re_exec_keeps_the_record_unless_its_prompt_types_a_limit(
    home: Path,
) -> None:
    with _worker() as settings:
        worker = _phase(home)
        settings["capacity"] = 2
        assert _phase(home) == worker
        assert read_turn(worker)["role_capacity"] == SHARE
        _phase(home, "%q:8\nDo work")
    assert "role_capacity" not in read_turn(worker)
    assert _typed(worker) == {"queue_capacity": 8, "queue_capacity_explicit": True}


def test_a_queued_grant_may_use_the_whole_machine(home: Path) -> None:
    with _worker():
        worker = _phase(home)
        grant = new_role_grant(
            {"queue_weight": 1.0, "agent_role": "planner"},
            role="worker",
            weight=4.0,
            reason="Run the tests",
            how=GRANT_QUEUED,
            requested_at="2026-12-29T12:00:00+00:00",
        )
        _phase(home, role_grant=grant)
        assert "role_capacity" not in read_turn(worker)
        with machine(32):
            assert try_admit(worker)
    assert read_turn(worker)["role_grant"]["granted_at"]
    assert "role_capacity" not in read_turn(worker)


def test_a_detached_successor_runs_under_its_role_and_a_member_does_not(
    home: Path,
) -> None:
    root = planner(home)
    with _worker():
        coder = create_followup_artifacts(
            "proj",
            read_turn(root),
            "--code",
            root.name,
            agent_name_override="s--code",
            workflow_name="s",
            stamp_creating_process=False,
            prev_artifacts_dir=str(root),
        )
        assert read_turn(coder)["role_capacity"] == SHARE
        for kind in ("gate", "monitor"):
            member = create_agent_session_turn_member(
                "proj",
                read_turn(coder),
                agent_session="s",
                suffix=f"--{kind}",
                prev_artifacts_timestamp=Path(coder).name,
                workspace_num=None,
                turn_kind=kind,
                agent_session_role=kind,
            )
            assert read_turn(member)["agent_role"] == "worker"
            assert "role_capacity" not in read_turn(member)


@pytest.mark.parametrize("kind", ["gate", "monitor"])
def test_a_member_that_claims_units_still_records_no_limit(
    home: Path, kind: str
) -> None:
    root = planner(home, agent_role="worker")
    with _worker(), machine(32):
        member = create_agent_session_turn_member(
            "proj",
            read_turn(root),
            agent_session="s",
            suffix=f"--{kind}",
            prev_artifacts_timestamp=root.name,
            workspace_num=None,
            turn_kind=kind,
            agent_session_role=kind,
        )
        meta = read_turn(member)
        started = try_claim_runner_slot_without_parking(
            member,
            "cl",
            Path(member).name,
            meta,
            wait_runners=None,
            claim=lambda: "now",
        )
    assert started == "now"
    assert read_turn(member)["runner_claim_owner_key"]
    assert "role_capacity" not in {**read_turn(member), **meta}


def test_a_role_limit_never_becomes_part_of_a_follow_up_prompt(home: Path) -> None:
    with _worker(), machine(32):
        worker = _phase(home)
        assert try_admit(worker)
    prefix = queue_launch_prefix(read_turn(worker))
    assert "0.75" not in prefix and "capacity" not in prefix


# -- successors in the same process -----------------------------------------------


def _inprocess(root: Path, prompt: str) -> tuple[str, Any, Any]:
    kwargs = {"takes_role_capacity": False} if prompt_types_capacity(prompt) else {}
    coder = create_followup_artifacts(
        "proj",
        {"name": "s--plan", "agent_session": "s", "queue_weight": 1.0},
        "--code",
        root.name,
        agent_name_override="s--code",
        workflow_name="s",
        prev_artifacts_dir=str(root),
        **kwargs,  # type: ignore[arg-type]
    )
    ctx = SimpleNamespace(
        artifacts_dir=str(root), cl_name="cl", agent_meta={}, project_name="proj"
    )
    return (
        coder,
        ctx,
        SimpleNamespace(current_artifacts_dir=coder, current_prompt=prompt),
    )


@pytest.mark.parametrize(
    ("prompt", "typed"),
    [
        ("Implement", {}),
        ("%q:8\nImplement", {"queue_capacity": 8, "queue_capacity_explicit": True}),
        ("%q:0.5x\nImplement", {"queue_capacity_multiplier": 0.5}),
    ],
)
def test_a_successor_that_asks_for_its_own_claim_records_what_bound_it(
    home: Path, prompt: str, typed: dict[str, Any]
) -> None:
    root = planner(home, **own_process_fields())
    with _worker(), machine(32):
        coder, ctx, state = _inprocess(root, prompt)
        assert ("role_capacity" in read_turn(coder)) is not bool(typed)
        seen: list[dict[str, Any]] = []
        real = run_agent_wait_slots.wait_for_runner_slot

        def wait(*args: Any, **kwargs: Any) -> str:
            seen.append(_typed(coder))
            return real(*args, **kwargs)

        with patch("sase.axe.run_agent_successor_admission.wait_for_runner_slot", wait):
            admit_inprocess_successor(ctx, state)
    # It says so while it waits, and once it runs.
    assert seen == [typed]
    assert _typed(coder) == typed
    assert read_turn(coder).get("role_capacity") == (None if typed else SHARE)


@pytest.mark.parametrize("prompt", ["Implement", "%q:8\nImplement"])
def test_a_successor_that_shares_a_claim_has_its_roles_limit_unless_typed(
    home: Path, prompt: str
) -> None:
    root = planner(
        home,
        queue_weight=4.0,
        queue_weight_explicit=True,
        agent_role="worker",
        **own_process_fields(),
    )
    with _worker(), machine(32):
        coder, ctx, state = _inprocess(root, prompt)
        admit_inprocess_successor(ctx, state)
    assert read_turn(coder).get("role_capacity") == (
        SHARE if prompt == "Implement" else None
    )


def test_the_loop_tells_a_successor_that_its_prompt_types_a_limit(
    home: Path,
) -> None:
    from sase.axe.run_agent_successor_inprocess import continue_as_inprocess_successor
    from sase.axe.run_agent_successor_types import SuccessorRequest

    root = planner(home)
    for prompt, expected in (("Implement", True), ("%q:8\nImplement", False)):
        calls: list[dict[str, Any]] = []
        state = SimpleNamespace(
            current_artifacts_dir=str(root), agent_step=2, current_role_suffix=None
        )
        continue_as_inprocess_successor(
            SimpleNamespace(  # type: ignore[arg-type]
                artifacts_dir=str(root),
                agent_name="s",
                agent_meta={},
                project_name="proj",
                timestamp="261229_120000",
                workspace_num=None,
                agent_session_attach_plan=None,
            ),
            state,  # type: ignore[arg-type]
            SuccessorRequest(prompt=prompt, base_meta={}, suffix="--code"),
            create_artifacts=lambda *_args, _calls=calls, **kwargs: (
                _calls.append(kwargs) or str(root)
            ),
            store_prompt=lambda *_args, **_kwargs: None,
        )
        assert calls[0].get("takes_role_capacity", True) is expected


# -- the record itself ------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        None,
        "worker",
        {},
        {"role": "worker"},
        {"role": "Not A Role", "queue_capacity": 4},
        {"role": "worker", "queue_capacity": 0},
        {"role": "worker", "queue_capacity": True},
        {"role": "worker", "queue_capacity": "16"},
        {"role": "worker", "queue_capacity_multiplier": -1},
    ],
)
def test_an_unusable_record_is_no_record(value: object) -> None:
    assert read_role_capacity(value) is None
