"""``sase bead work`` never relaunches a phase that is held for recovery.

A hijacked agent has a ``done.json``, so without the hijack ledger it reads as
finished: bead work would delete it and run its phase again.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sase.agent.names import rebuild_name_registry
from sase.bead import cli as bead_cli
from sase.bead._recovery_submit_rearm import _rearm_proc_request
from sase.bead.cli_work_cleanup_apply import (
    prepare_selected_bead_work_force_reuse,
    revalidate_bead_work_launch_selection,
)
from sase.bead.cli_work_cleanup_selection import select_bead_work_launch
from sase.bead.cli_work_cleanup_types import BeadWorkLaunchSelection, BeadWorkSlot
from sase.bead.cli_work_name_cleanup import ForcedReuseCleanupError
from sase.bead.model import Status

from ._cli_work_task_helpers import (
    task_vcs_context,  # noqa: F401 (registers the autouse fixture)
)
from ._epic_rearm_helpers import BOOT_NOW, PROJECT, land_name, write_slot
from ._hijack_hold_helpers import hold_agent, settle_hold
from .cli_work_helpers import (
    make_args,
    seed_diamond,
    seed_task,
    write_bead_agent_meta,
)
from .test_recovery_cli_launch import (  # noqa: F401 (registers the fixtures)
    _run_proc,
    _Spawns,
    home,
    spawns,
)

pytestmark = pytest.mark.usefixtures("fake_cli_work_macros")

PHASE = "sase-x7.1"
WAITER = "sase-x7.2"


def _launch(
    launcher: str, monkeypatch: pytest.MonkeyPatch, epic_id: str, **kwargs: Any
) -> None:
    """Run bead work by hand, or exactly as the ``epic_rearm`` proc does."""
    if launcher == "by-hand":
        bead_cli.handle_bead_work(make_args(epic_id, yes_to_all=True, **kwargs))
        return
    _run_proc(
        monkeypatch,
        _rearm_proc_request(project=PROJECT, epic_id=epic_id, boot_id=BOOT_NOW),
    )


def _write_waiters(home: Path, epic_id: str, names: list[str]) -> list[Path]:  # noqa: F811
    return [
        write_slot(
            home,
            name,
            epic_id=epic_id,
            phase_bead_id=None if name == land_name(epic_id) else name,
        )
        for name in names
    ]


@pytest.mark.parametrize("launcher", ["by-hand", "epic-rearm"])
@pytest.mark.parametrize("held_role", ["phase", "land"])
def test_only_the_dead_waiters_of_an_epic_launch(
    project_dir: Path,
    home: Path,  # noqa: F811
    spawns: _Spawns,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    launcher: str,
    held_role: str,
) -> None:
    epic_id, phase_ids = seed_diamond(project_dir)
    names = [*phase_ids, land_name(epic_id)]
    held_name = names[0] if held_role == "phase" else names[-1]
    waiting = [name for name in names if name != held_name]
    waiting_dirs = _write_waiters(home, epic_id, waiting)
    (held_dir,) = _write_waiters(home, epic_id, [held_name])
    record = hold_agent(held_dir, held_name)

    _launch(launcher, monkeypatch, epic_id)

    assert spawns.names == set(waiting)
    assert json.loads((held_dir / "done.json").read_text())["outcome"] == "hijacked"
    assert not any(path.exists() for path in waiting_dirs)
    assert record["state"] == "held"
    err = capsys.readouterr().err
    assert f"PRESERVE (HELD) {held_name}" in err
    assert f"sase agent recover -a continue {held_name}" in err


def test_the_dry_run_names_the_held_phase_and_leaves_it_out(
    project_dir: Path,
    home: Path,  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    epic_id, phase_ids = seed_diamond(project_dir)
    held, *waiting = phase_ids
    _write_waiters(home, epic_id, waiting)
    (held_dir,) = _write_waiters(home, epic_id, [held])
    hold_agent(held_dir, held)

    bead_cli.handle_bead_work(make_args(epic_id, dry_run=True))

    captured = capsys.readouterr()
    assert f"PRESERVE (HELD) {held}" in captured.err
    prompt = captured.out.split("--- Multi-prompt (dry run) ---\n", 1)[1]
    assert f"#bd/work_phase_bead:{held}" not in prompt
    assert all(f"#bd/work_phase_bead:{name}" in prompt for name in waiting)


def test_an_epic_with_only_held_agents_launches_nothing(
    project_dir: Path,
    home: Path,  # noqa: F811
    spawns: _Spawns,  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    epic_id, phase_ids = seed_diamond(project_dir)
    names = [*phase_ids, land_name(epic_id)]
    for path, name in zip(_write_waiters(home, epic_id, names), names, strict=True):
        hold_agent(path, name)

    bead_cli.handle_bead_work(make_args(epic_id, yes=True))

    assert spawns.names == set()
    captured = capsys.readouterr()
    assert f"held for recovery: {', '.join(names)}" in captured.out
    assert f"sase agent recover -a continue {phase_ids[0]}" in captured.err


def test_a_held_task_worker_is_not_replaced(
    project_dir: Path,
    home: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    task_id = seed_task(project_dir, status=Status.IN_PROGRESS, assignee="worker")
    hold_agent(write_bead_agent_meta(home, "worker", bead_id=task_id), "worker")
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.launch_bead_work_agents",
        lambda *_args, **_kwargs: pytest.fail("a held task must not relaunch"),
    )

    bead_cli.handle_bead_work(make_args(task_id, yes_to_all=True))

    captured = capsys.readouterr()
    assert "held for recovery: worker" in captured.out
    assert "sase agent recover -a continue worker" in captured.err


def _slot(name: str) -> BeadWorkSlot:
    return BeadWorkSlot(
        slot_id=name, owner_name=name, expected_bead_id=name, launch_name=name
    )


@pytest.fixture
def agents(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    fake_home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    monkeypatch.setenv("SASE_HOME", str(fake_home / ".sase"))
    return fake_home


def _select(assignees: dict[str, str] | None = None) -> BeadWorkLaunchSelection:
    rebuild_name_registry()
    return select_bead_work_launch(
        slots=(_slot(PHASE), _slot(WAITER)), bead_assignees=assignees or {}
    )


def _waiter_and_phase(agents: Path) -> Path:
    write_bead_agent_meta(agents, WAITER, bead_id=WAITER, done=True)
    return write_bead_agent_meta(agents, PHASE, bead_id=PHASE)


@pytest.mark.parametrize(
    ("state", "advice"),
    [
        ("requested", f"sase agent recover {PHASE}"),
        ("latched", f"sase agent hijack -c {PHASE}"),
        ("stopping", f"sase agent recover {PHASE}"),
        ("stop_blocked", f"sase agent hijack {PHASE}"),
        ("held", f"sase agent recover -a continue {PHASE}"),
        ("resolving", "its recovery has started"),
    ],
)
def test_every_active_hijack_state_is_preserved(
    agents: Path, state: str, advice: str
) -> None:
    hold_agent(_waiter_and_phase(agents), PHASE, state=state)

    selection = _select()

    assert selection.launch_names == {WAITER}
    (held,) = selection.held_targets
    assert (held.name, held.action) == (PHASE, "PRESERVE")
    assert held.current_state == state.replace("_", " ").upper()
    assert advice in held.detail


def test_a_hold_whose_artifacts_are_gone_still_keeps_its_name(agents: Path) -> None:
    write_bead_agent_meta(agents, WAITER, bead_id=WAITER, done=True)
    gone = agents / "gone"
    gone.mkdir(parents=True)
    hold_agent(gone, PHASE)
    (gone / "done.json").unlink()
    gone.rmdir()

    assert _select().launch_names == {WAITER}


@pytest.mark.parametrize("action", ["continue", "dismiss"])
def test_a_settled_hold_behaves_as_before(agents: Path, action: str) -> None:
    settle_hold(hold_agent(_waiter_and_phase(agents), PHASE), action)

    selection = _select()

    assert selection.held_targets == ()
    assert selection.launch_names == {PHASE, WAITER}


@pytest.mark.parametrize("recorded_session", [PHASE, None])
def test_a_held_session_member_keeps_the_whole_session(
    agents: Path, recorded_session: str | None
) -> None:
    write_bead_agent_meta(agents, WAITER, bead_id=WAITER, done=True)
    members = {
        suffix: write_bead_agent_meta(
            agents,
            f"{PHASE}--{suffix}",
            bead_id=PHASE,
            done=True,
            outcome="completed",
            agent_session=PHASE,
            agent_session_role=suffix,
        )
        for suffix in ("plan", "code")
    }
    hold_agent(members["code"], f"{PHASE}--code", session=recorded_session)

    selection = _select()

    assert selection.launch_names == {WAITER}
    assert {target.name for target in selection.destructive_targets} == {WAITER}
    (held,) = selection.held_targets
    assert held.name == PHASE
    assert f"sase agent recover -a continue {PHASE}--code" in held.detail


def test_a_held_retry_keeps_the_phase_it_works_on(agents: Path) -> None:
    write_bead_agent_meta(agents, WAITER, bead_id=WAITER, done=True)
    write_bead_agent_meta(agents, PHASE, bead_id=PHASE, done=True)
    retry = f"{PHASE}.r0"
    hold_agent(write_bead_agent_meta(agents, retry, bead_id=PHASE), retry)

    selection = _select({PHASE: retry})

    assert selection.launch_names == {WAITER}
    (held,) = selection.held_targets
    assert held.name == PHASE
    assert held.detail.startswith(f"retry {retry} held for recovery")


def _forbid_wipes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "sase.bead.cli_work_cleanup_apply.wipe_force_reuse_owners",
        lambda *_args, **_kwargs: pytest.fail("nothing may be wiped"),
    )


def test_a_hold_continued_during_the_launch_still_launches_the_waiters(
    agents: Path,
) -> None:
    phase_dir = _waiter_and_phase(agents)
    record = hold_agent(phase_dir, PHASE)
    preview = _select()

    # Continuing turns the held agent into the first turn of a session.
    settle_hold(record, "continue")
    meta = json.loads((phase_dir / "agent_meta.json").read_text())
    meta |= {"name": f"{PHASE}--0", "agent_session": PHASE, "agent_session_role": "0"}
    (phase_dir / "agent_meta.json").write_text(json.dumps(meta))
    write_bead_agent_meta(
        agents,
        f"{PHASE}--1",
        bead_id=PHASE,
        agent_session=PHASE,
        agent_session_role="1",
    )
    rebuild_name_registry()
    current = revalidate_bead_work_launch_selection(preview, bead_assignees={})

    assert current.launch_names == preview.launch_names == {WAITER}
    assert {target.name for target in current.destructive_targets} == {WAITER}
    assert current.preserved_names == (PHASE,)
    assert current.held_targets == ()


def test_a_hold_dismissed_during_the_launch_stops_for_a_new_preview(
    agents: Path,
) -> None:
    record = hold_agent(_waiter_and_phase(agents), PHASE)
    preview = _select()

    settle_hold(record, "dismiss")

    with pytest.raises(ForcedReuseCleanupError, match="rerun to review"):
        revalidate_bead_work_launch_selection(preview, bead_assignees={})


@pytest.mark.parametrize("before", ["revalidation", "cleanup"])
def test_a_hold_that_starts_during_the_launch_is_not_wiped(
    agents: Path, monkeypatch: pytest.MonkeyPatch, before: str
) -> None:
    phase_dir = _waiter_and_phase(agents)
    (phase_dir / "waiting.json").write_text(json.dumps({"waiting_for": ["upstream"]}))
    preview = _select()
    assert preview.launch_names == {PHASE, WAITER}
    _forbid_wipes(monkeypatch)
    hold_agent(phase_dir, PHASE, state="requested")

    if before == "revalidation":
        current = revalidate_bead_work_launch_selection(preview, bead_assignees={})
        assert current.launch_names == {WAITER}
        return
    with pytest.raises(ForcedReuseCleanupError, match="no longer eligible"):
        prepare_selected_bead_work_force_reuse(
            f"%id(!{PHASE})\n---\n%id(!{WAITER})",
            selection=preview,
            bead_assignees={},
        )
