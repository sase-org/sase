"""One bead ID can move between a single worker, its swarm, and an older swarm."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import subprocess
from typing import Any

import pytest

from sase.agent.multi_prompt import split_segments_protecting_fences
from sase.bead.cli_work_task import TaskBeadWorkError
from sase.bead.model import Status
from sase.macro.directives import extract_prompt_directives
from tests.test_bead._epic_rearm_helpers import BOOT_OLD, pin_boot
from tests.test_bead._hijack_hold_helpers import hold_agent
from tests.test_bead._restart_helpers import Restart
from tests.test_bead._task_shape_helpers import (
    ROLES,
    SWARM_BLOCK,
    WORKER_BLOCK,
    ShapeCli,
    shape_cli_fixture,  # noqa: F401 (registers the shape_cli fixture)
)
from tests.test_bead._work_sase_swarm_helpers import (
    install_swarm_fixture,  # noqa: F401 (registers the install_swarm fixture)
    swarm_cli_fixture,  # noqa: F401 (registers the swarm_cli fixture)
)

type _Factory = Callable[[str], ShapeCli]


def _directives(cli: ShapeCli) -> dict[str, Any]:
    [call] = cli.calls
    parsed = [
        extract_prompt_directives(segment)[1]
        for segment in split_segments_protecting_fences(call["query"])
    ]
    return {str(item.name): item for item in parsed}


def _assert_untouched(cli: ShapeCli, kept: list[Path], assignee: str) -> None:
    """Nothing was stopped, wiped, reassigned, or started."""
    assert all((path / "agent_meta.json").exists() for path in kept)
    assert cli.saved()[1] == assignee
    assert cli.calls == []


# --- A single worker becomes a swarm ---------------------------------------


@pytest.mark.parametrize("assigned", [True, False])
@pytest.mark.parametrize("session", [True, False])
def test_a_swarm_replaces_the_finished_worker_of_its_bead(
    shape_cli: _Factory,
    capsys: pytest.CaptureFixture[str],
    session: bool,
    assigned: bool,
) -> None:
    cli = shape_cli(SWARM_BLOCK)
    task = cli.task_id
    epic = cli.epic()
    names = [f"{task}--plan", f"{task}--code"] if session else [task]
    worker = [
        cli.agent(name, bead_id=task, agent_session=task if session else None)
        for name in names
    ]
    if assigned:
        cli.assign(task)

    assert cli.launch().launched
    listed = capsys.readouterr().err
    assert all(f"REMOVE   (COMPLETED) {name}" in listed for name in names)
    assert not any(path.exists() for path in worker)
    assert cli.saved() == (Status.IN_PROGRESS, f"{task}.final")
    members = _directives(cli)
    assert set(members) == {f"{task}.{role}" for role in ROLES}
    assert members[f"{task}.final"].clan_declared
    assert all(path.exists() for path in epic)
    assert ".1." not in listed


@pytest.mark.parametrize("state", ["live", "waiting", "gate", "held"])
def test_a_swarm_never_starts_beside_its_beads_running_worker(
    shape_cli: _Factory, capsys: pytest.CaptureFixture[str], state: str
) -> None:
    cli = shape_cli(SWARM_BLOCK)
    task = cli.task_id
    kept = [
        *cli.epic(),
        cli.agent(f"{task}--plan", bead_id=task, agent_session=task),
        cli.agent(
            f"{task}--next",
            state="done" if state == "held" else state,
            bead_id=task,
            agent_session=task,
        ),
    ]
    if state == "held":
        hold_agent(kept[-1], f"{task}--next", session=task)
    cli.assign(task)

    for dry_run, expected in ((True, "dry_run"), (False, "already_running")):
        result = cli.launch(dry_run=dry_run)
        assert (result.launch_state, result.agent_name) == (expected, task)
        out = capsys.readouterr().out
        assert "is already running as" in out or "held for recovery" in out
        _assert_untouched(cli, kept, task)


def test_a_worker_that_failed_before_it_had_a_bead_blocks_the_swarm(
    shape_cli: _Factory,
) -> None:
    cli = shape_cli(SWARM_BLOCK)
    kept = [cli.agent(cli.task_id, launch_bead=None)]
    with pytest.raises(TaskBeadWorkError, match="does not say that it was launched"):
        cli.launch()
    _assert_untouched(cli, kept, "")


# --- A swarm becomes a single worker ---------------------------------------


@pytest.mark.parametrize("assignee", ["final", ""])
def test_a_worker_replaces_every_member_of_the_finished_swarm(
    shape_cli: _Factory, capsys: pytest.CaptureFixture[str], assignee: str
) -> None:
    cli = shape_cli(WORKER_BLOCK)
    task = cli.task_id
    epic = cli.epic()
    members = cli.swarm(task)
    # A follow-up turn that its session created does not repeat the clan.
    follow_up = cli.agent(
        f"{task}.linker--next", agent_session=f"{task}.linker", launch_bead=None
    )
    cli.amend(members[-1], name=f"{task}.linker--0", agent_session=f"{task}.linker")
    if assignee:
        cli.assign(f"{task}.{assignee}")

    result = cli.launch()
    assert result.launched and result.agent_name == task
    listed = capsys.readouterr().err
    for name in ("alpha", "final", "linker--0", "linker--next"):
        assert f"REMOVE   (COMPLETED) {task}.{name}" in listed
    assert f"RELEASE  (finished) {task} " in listed
    assert not any(path.exists() for path in (*members, follow_up))
    assert cli.registered(task) is None
    assert cli.saved() == (Status.IN_PROGRESS, task)
    assert all(path.exists() for path in epic)
    assert f"{task}.1" not in listed


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("state", ["live", "waiting", "gate", "held"])
def test_a_worker_never_replaces_a_swarm_with_a_running_member(
    shape_cli: _Factory,
    capsys: pytest.CaptureFixture[str],
    role: str,
    state: str,
) -> None:
    cli = shape_cli(WORKER_BLOCK)
    task = cli.task_id
    members = cli.swarm(task, live={} if state == "held" else {role: state})
    if state == "held":
        hold_agent(members[ROLES.index(role)], f"{task}.{role}")
    kept = [*cli.epic(), *members]
    cli.assign(f"{task}.final")

    result = cli.launch()
    assert result.launch_state == "already_running"
    assert result.agent_name == f"{task}.final"
    assert f"{task}.{role}" in capsys.readouterr().out
    _assert_untouched(cli, kept, f"{task}.final")


def test_replacing_a_swarm_still_needs_confirmation(
    shape_cli: _Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli = shape_cli(WORKER_BLOCK)
    kept = cli.swarm(cli.task_id)
    monkeypatch.setattr("sase.bead.cli_work_task.confirm_cleanup", lambda: None)
    with pytest.raises(TaskBeadWorkError, match="--yes-to-all"):
        cli.launch(yes_to_all=False)
    _assert_untouched(cli, kept, "")


# --- A restart brings its agents back ---------------------------------------


@pytest.mark.parametrize(
    ("block", "clan"),
    [(SWARM_BLOCK, None), (WORKER_BLOCK, ""), (WORKER_BLOCK, "research.")],
    ids=["worker", "swarm", "older swarm"],
)
def test_no_other_shape_starts_beside_an_agent_that_comes_back(
    shape_cli: _Factory,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    block: str,
    clan: str | None,
) -> None:
    cli = shape_cli(block)
    task = cli.task_id
    if clan is None:
        kept = [cli.agent(task, state="waiting", bead_id=task)]
        owner = task
    else:
        kept = cli.swarm(f"{clan}{task}", live={"final": "waiting"})
        owner = f"{clan}{task}.final"
    returning = kept[ROLES.index("final") if clan is not None else 0]
    cli.assign(owner)
    # Its process went down with the machine, so it looks dead until it is back.
    cli.amend(returning, process_identity=f"{BOOT_OLD}:1")
    pin_boot(monkeypatch)
    Restart(monkeypatch)

    result = cli.launch()
    assert (result.launch_state, result.agent_name) == ("already_running", owner)
    assert owner in capsys.readouterr().out
    _assert_untouched(cli, kept, owner)


# --- The swarm runs again ---------------------------------------------------


def test_a_full_rerun_declares_the_clan_again(shape_cli: _Factory) -> None:
    cli = shape_cli(SWARM_BLOCK)
    task = cli.task_id
    epic, old = cli.epic(), cli.swarm(task)
    cli.assign(f"{task}.final")

    assert cli.launch().launched
    lead = _directives(cli)[f"{task}.final"]
    assert (lead.clan_declared, lead.clan_tribe) == (True, "research")
    assert not any(path.exists() for path in old)
    assert all(path.exists() for path in epic)


def test_a_partial_rerun_keeps_running_members_and_joins_their_clan(
    shape_cli: _Factory,
) -> None:
    cli = shape_cli(SWARM_BLOCK)
    task = cli.task_id
    epic = cli.epic()
    alpha, final, linker = cli.swarm(task, live={"alpha": "live", "linker": "waiting"})
    cli.assign(f"{task}.final")

    # The rerun really stops this member, so it needs a process of its own.
    with subprocess.Popen(["sleep", "60"], start_new_session=True) as waiter:
        cli.amend(linker, pid=waiter.pid)
        try:
            assert cli.launch(dry_run=True).launch_state == "dry_run"
            assert waiter.poll() is None
            assert cli.launch().launched
            assert waiter.wait(timeout=10) != 0
        finally:
            waiter.kill()
    members = _directives(cli)
    # A waiting owner is replaced once confirmed, as in any same-name retry.
    assert set(members) == {f"{task}.final", f"{task}.linker"}
    lead = members[f"{task}.final"]
    assert (lead.clan, lead.clan_declared, lead.bead_id) == (task, False, task)
    assert alpha.exists() and not final.exists() and not linker.exists()
    assert all(path.exists() for path in epic)


def test_a_running_swarm_is_recognized_without_a_full_scan(
    shape_cli: _Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli = shape_cli(SWARM_BLOCK)
    task = cli.task_id
    kept = cli.swarm(task, live=dict.fromkeys(ROLES, "live"))
    cli.assign(f"{task}.final")
    monkeypatch.setattr(
        "sase.bead.cli_work_cleanup_selection.load_agent_owner_view",
        lambda: pytest.fail("a running swarm must not scan the whole history"),
    )
    assert cli.launch().launch_state == "already_running"
    _assert_untouched(cli, kept, f"{task}.final")


# --- A swarm with another name ran first ------------------------------------


@pytest.mark.parametrize("block", [SWARM_BLOCK, WORKER_BLOCK])
def test_an_older_finished_swarm_keeps_its_agents(
    shape_cli: _Factory, block: str
) -> None:
    cli = shape_cli(block)
    old = cli.swarm(f"research.{cli.task_id}")
    cli.assign(f"research.{cli.task_id}.final")

    assert cli.launch().launched
    assert all(path.exists() for path in old)
    owner = f"{cli.task_id}.final" if block == SWARM_BLOCK else cli.task_id
    assert cli.saved() == (Status.IN_PROGRESS, owner)


@pytest.mark.parametrize("block", [SWARM_BLOCK, WORKER_BLOCK])
@pytest.mark.parametrize("assigned", [True, False])
@pytest.mark.parametrize("state", ["live", "waiting", "held"])
def test_an_older_running_swarm_keeps_the_bead(
    shape_cli: _Factory,
    capsys: pytest.CaptureFixture[str],
    block: str,
    assigned: bool,
    state: str,
) -> None:
    cli = shape_cli(block)
    clan = f"research.{cli.task_id}"
    # This member is in no current recipe, and only its clan says it is ours.
    extra = cli.agent(
        f"{clan}.grk",
        state="done" if state == "held" else state,
        launch_bead=None,
        agent_clan=clan,
        agent_clan_generation=f"g-{clan}",
    )
    if state == "held":
        hold_agent(extra, f"{clan}.grk")
    kept = [extra, *cli.swarm(clan)]
    assignee = f"{clan}.final" if assigned else ""
    if assigned:
        cli.assign(assignee)

    result = cli.launch()
    assert result.launch_state == "already_running"
    assert result.agent_name == (assignee or f"{clan}.grk")
    out = capsys.readouterr().out
    assert f"already running as {clan}.grk;" in out or (
        f"held for recovery: {clan}.grk" in out
    )
    _assert_untouched(cli, kept, assignee)


# --- Agents that belong to somebody else ------------------------------------


@pytest.mark.parametrize("block", [SWARM_BLOCK, WORKER_BLOCK])
@pytest.mark.parametrize("bead", ["other-9", None])
def test_an_unrelated_clan_with_the_beads_name_blocks_the_launch(
    shape_cli: _Factory, block: str, bead: str | None
) -> None:
    cli = shape_cli(block)
    kept = [
        cli.agent(f"{cli.task_id}.helper", launch_bead=bead, agent_clan=cli.task_id)
    ]
    with pytest.raises(TaskBeadWorkError, match="does not belong to bead"):
        cli.launch()
    _assert_untouched(cli, kept, "")


@pytest.mark.parametrize("block", [SWARM_BLOCK, WORKER_BLOCK])
@pytest.mark.parametrize("clan", ["other", None])
def test_an_unproven_assignee_blocks_the_launch(
    shape_cli: _Factory, block: str, clan: str | None
) -> None:
    cli = shape_cli(block)
    kept = [cli.agent("other.plan", launch_bead=None, agent_clan=clan)]
    cli.assign("other.plan")
    with pytest.raises(TaskBeadWorkError, match="nothing proves"):
        cli.launch()
    _assert_untouched(cli, kept, "other.plan")


@pytest.mark.parametrize("block", [SWARM_BLOCK, WORKER_BLOCK])
def test_an_agent_of_the_epic_below_is_never_replaced_as_assignee(
    shape_cli: _Factory, block: str
) -> None:
    cli = shape_cli(block)
    epic = cli.epic()
    done = f"{cli.task_id}.1.2"
    cli.assign(done)
    with pytest.raises(TaskBeadWorkError, match="nothing proves"):
        cli.launch()
    _assert_untouched(cli, epic, done)


def test_a_foreign_assignee_blocks_replacing_the_swarm(shape_cli: _Factory) -> None:
    cli = shape_cli(WORKER_BLOCK)
    kept = cli.swarm(cli.task_id)
    cli.assign("someone-else")
    with pytest.raises(TaskBeadWorkError, match="does not match"):
        cli.launch()
    _assert_untouched(cli, kept, "someone-else")


# --- Changes between the preview and the cleanup ----------------------------


@pytest.mark.parametrize("step", ["revalidate", "prepare"])
@pytest.mark.parametrize("block", [SWARM_BLOCK, WORKER_BLOCK])
def test_a_change_of_ownership_after_the_preview_stops_the_cleanup(
    shape_cli: _Factory, monkeypatch: pytest.MonkeyPatch, block: str, step: str
) -> None:
    cli = shape_cli(block)
    kept = (
        cli.swarm(cli.task_id)
        if block == WORKER_BLOCK
        else [cli.agent(cli.task_id, bead_id=cli.task_id)]
    )
    target = f"sase.bead.cli_work_task.{_STEPS[step]}"
    real = _resolve(target)

    def _changed(*args: Any, **kwargs: Any) -> Any:
        cli.amend(kept[0], launch_bead_id="other-9")
        return real(*args, **kwargs)

    monkeypatch.setattr(target, _changed)
    with pytest.raises(TaskBeadWorkError):
        cli.launch()
    _assert_untouched(cli, kept, "")


_STEPS = {
    "revalidate": "revalidate_bead_work_launch_selection",
    "prepare": "prepare_selected_bead_work_force_reuse",
}


def _resolve(target: str) -> Callable[..., Any]:
    import importlib

    module, _, name = target.rpartition(".")
    return getattr(importlib.import_module(module), name)


def test_a_worker_that_starts_waiting_work_after_the_preview_keeps_the_bead(
    shape_cli: _Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli = shape_cli(SWARM_BLOCK)
    kept = [cli.agent(cli.task_id, bead_id=cli.task_id)]
    real = _resolve(f"sase.bead.cli_work_task.{_STEPS['revalidate']}")

    def _restarted(*args: Any, **kwargs: Any) -> Any:
        (kept[0] / "done.json").unlink()
        return real(*args, **kwargs)

    monkeypatch.setattr(f"sase.bead.cli_work_task.{_STEPS['revalidate']}", _restarted)
    assert cli.launch().launch_state == "already_running"
    _assert_untouched(cli, kept, "")


@pytest.mark.parametrize("link", ["retry_of_timestamp", "parent_timestamp"])
def test_the_wipe_stops_at_a_turn_that_was_not_listed(
    shape_cli: _Factory, link: str
) -> None:
    cli = shape_cli(WORKER_BLOCK)
    members = cli.swarm(cli.task_id)
    linked = cli.agent(
        "someones-follow-up", launch_bead=None, extra_meta={link: members[0].name}
    )
    with pytest.raises(TaskBeadWorkError, match="did not list"):
        cli.launch()
    _assert_untouched(cli, [*members, linked], "")
