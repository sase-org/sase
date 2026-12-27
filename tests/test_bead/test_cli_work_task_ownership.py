"""A task launch replaces an agent only with proof that it is the task's own."""

from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
import shutil
from typing import Any

import pytest

from sase.bead.cli_work_task import TaskBeadWorkError
from sase.bead.model import Status
from tests.test_bead._hijack_hold_helpers import hold_agent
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

_CLAN_FIELDS = ("agent_clan", "agent_clan_generation")
_REVALIDATE = "revalidate_bead_work_launch_selection"
_PREPARE = "prepare_selected_bead_work_force_reuse"


@pytest.fixture(name="stops", autouse=True)
def stops_fixture(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Record every wipe that gets as far as stopping agents, and stop none."""
    stops: list[Any] = []

    def _record(plan: Any, _monitors: Any) -> tuple[int, tuple[str, ...]]:
        stops.append(sorted(plan.names))
        return 0, ()

    monkeypatch.setattr(
        "sase.agent.names._wipe_execute._terminate_live_artifacts", _record
    )
    return stops


def _without(artifact_dir: Path, *fields: str) -> None:
    path = artifact_dir / "agent_meta.json"
    meta = json.loads(path.read_text("utf-8"))
    kept = {key: value for key, value in meta.items() if key not in fields}
    path.write_text(json.dumps(kept), "utf-8")


def _snapshot(cli: ShapeCli) -> dict[str, str]:
    return {
        str(path): path.read_text("utf-8")
        for path in sorted(cli.home.rglob("agent_meta.json"))
    }


def _untouched(
    cli: ShapeCli, stops: list[Any], assignee: str, before: dict[str, str]
) -> None:
    """Nothing was stopped, wiped, reassigned, or started."""
    assert _snapshot(cli) == before
    assert cli.saved()[1] == assignee
    assert cli.calls == []
    assert stops == []


def _refused(cli: ShapeCli, stops: list[Any], assignee: str, *, match: str) -> None:
    before = _snapshot(cli)
    with pytest.raises(TaskBeadWorkError, match=match):
        cli.launch()
    _untouched(cli, stops, assignee, before)


def _refused_after(
    cli: ShapeCli,
    stops: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    step: str,
    change: Callable[[], None],
    *,
    match: str | None = None,
) -> None:
    """The launch fails when *change* happens after the preview, before *step*."""
    import sase.bead.cli_work_task as module

    real = getattr(module, step)
    changed: list[dict[str, str]] = []

    def _changed(*args: Any, **kwargs: Any) -> Any:
        change()
        changed.append(_snapshot(cli))
        return real(*args, **kwargs)

    monkeypatch.setattr(module, step, _changed)
    with pytest.raises(TaskBeadWorkError, match=match):
        cli.launch()
    _untouched(cli, stops, "", changed[0])


# --- What a wipe reaches through links --------------------------------------


@pytest.mark.parametrize("link", ["parent_timestamp", "retry_of_timestamp"])
def test_a_partial_rerun_never_reaches_the_epic_below(
    shape_cli: _Factory, stops: list[Any], link: str
) -> None:
    cli = shape_cli(SWARM_BLOCK)
    epic = cli.epic()
    members = cli.swarm(cli.task_id, live={"alpha": "live"})
    cli.amend(epic[1], **{link: members[1].name})
    _refused(cli, stops, "", match="did not list")


@pytest.mark.parametrize("step", [_REVALIDATE, _PREPARE])
def test_a_link_that_appears_after_the_preview_stops_the_partial_rerun(
    shape_cli: _Factory,
    monkeypatch: pytest.MonkeyPatch,
    stops: list[Any],
    step: str,
) -> None:
    cli = shape_cli(SWARM_BLOCK)
    epic = cli.epic()
    members = cli.swarm(cli.task_id, live={"alpha": "live", "linker": "waiting"})
    _refused_after(
        cli,
        stops,
        monkeypatch,
        step,
        lambda: cli.amend(epic[1], parent_timestamp=members[1].name),
        match="did not list",
    )


def test_a_rerun_stops_at_a_running_member_that_a_link_reaches(
    shape_cli: _Factory, stops: list[Any]
) -> None:
    cli = shape_cli(SWARM_BLOCK)
    alpha, final, _linker = cli.swarm(cli.task_id, live={"alpha": "live"})
    cli.amend(alpha, parent_timestamp=final.name)
    _refused(cli, stops, "", match="still in use")


@pytest.mark.parametrize("block", [SWARM_BLOCK, WORKER_BLOCK])
def test_a_finished_retry_goes_with_its_agent_and_is_listed(
    shape_cli: _Factory, capsys: pytest.CaptureFixture[str], block: str
) -> None:
    cli = shape_cli(block)
    task = cli.task_id
    epic = cli.epic()
    clan: dict[str, Any] = {}
    if block == SWARM_BLOCK:
        name = f"{task}.final"
        first = cli.swarm(task, live={"alpha": "live"})[1]
        clan = {"agent_clan": task, "agent_clan_generation": f"g-{task}"}
    else:
        name = task
        first = cli.agent(task, bead_id=task)
    retry = cli.agent(
        f"{name}.r0", extra_meta={"retry_of_timestamp": first.name}, **clan
    )

    assert cli.launch().launched
    assert f"REMOVE   (COMPLETED) {name}.r0" in capsys.readouterr().err
    assert not first.exists() and not retry.exists()
    assert all(path.exists() for path in epic)


# --- Who holds a member's or the assignee's name ------------------------------


@pytest.mark.parametrize("block", [SWARM_BLOCK, WORKER_BLOCK])
@pytest.mark.parametrize("state", ["done", "live"])
def test_a_phase_without_its_clan_is_still_not_this_tasks_assignee(
    shape_cli: _Factory, stops: list[Any], block: str, state: str
) -> None:
    cli = shape_cli(block)
    phase = cli.epic()[1 if state == "done" else 0]
    name = json.loads((phase / "agent_meta.json").read_text("utf-8"))["name"]
    _without(phase, *_CLAN_FIELDS)
    cli.assign(name)
    _refused(cli, stops, name, match="nothing proves")


@pytest.mark.parametrize("state", ["done", "live", "waiting", "held"])
def test_an_independent_agent_with_a_members_name_blocks_the_swarm(
    shape_cli: _Factory, stops: list[Any], state: str
) -> None:
    cli = shape_cli(SWARM_BLOCK)
    name = f"{cli.task_id}.final"
    other = cli.agent(
        name, launch_bead="other-9", state="done" if state == "held" else state
    )
    if state == "held":
        hold_agent(other, name)
    _refused(cli, stops, "", match="does not say that it was launched")


@pytest.mark.parametrize("child", ["1.2", "1"])
def test_a_launch_bead_does_not_outweigh_a_conflicting_assignment(
    shape_cli: _Factory, stops: list[Any], child: str
) -> None:
    cli = shape_cli(SWARM_BLOCK)
    members = cli.swarm(cli.task_id)
    cli.amend(members[0], bead_id=f"{cli.task_id}.{child}")
    _refused(cli, stops, "", match="does not belong to bead")


def test_an_independent_member_name_with_both_beads_blocks_the_swarm(
    shape_cli: _Factory, stops: list[Any]
) -> None:
    cli = shape_cli(SWARM_BLOCK)
    cli.agent(f"{cli.task_id}.final", bead_id=f"{cli.task_id}.1.2")
    _refused(cli, stops, "", match="does not say that it was launched")


@pytest.mark.parametrize("step", [_REVALIDATE, _PREPARE])
@pytest.mark.parametrize("role", ["alpha", "final"])
def test_a_member_that_changes_hands_after_the_preview_stops_the_rerun(
    shape_cli: _Factory,
    monkeypatch: pytest.MonkeyPatch,
    stops: list[Any],
    step: str,
    role: str,
) -> None:
    """Also when it is the running member that the rerun keeps and joins."""
    cli = shape_cli(SWARM_BLOCK)
    members = cli.swarm(cli.task_id, live={"alpha": "live"})
    changed = members[ROLES.index(role)]
    _refused_after(
        cli,
        stops,
        monkeypatch,
        step,
        lambda: cli.amend(changed, launch_bead_id="other-9"),
    )


@pytest.mark.parametrize("step", [_REVALIDATE, _PREPARE])
def test_a_generation_that_changes_after_the_preview_stops_the_rerun(
    shape_cli: _Factory,
    monkeypatch: pytest.MonkeyPatch,
    stops: list[Any],
    step: str,
) -> None:
    cli = shape_cli(SWARM_BLOCK)
    members = cli.swarm(cli.task_id)
    _refused_after(
        cli,
        stops,
        monkeypatch,
        step,
        lambda: cli.amend(members[1], agent_clan_generation="g-newer"),
        match="changed",
    )


# --- Members that only their clan ties to the task ----------------------------


def _older_swarm(cli: ShapeCli, *, generation: bool) -> list[Path]:
    """Write a swarm in which only the lead names the bead."""
    members = cli.swarm(cli.task_id)
    dropped = () if generation else ("agent_clan_generation",)
    for member in members:
        _without(member, "launch_bead_id", *dropped)
    return members


def test_members_without_a_generation_do_not_vouch_for_each_other(
    shape_cli: _Factory, stops: list[Any]
) -> None:
    cli = shape_cli(WORKER_BLOCK)
    _older_swarm(cli, generation=False)
    _refused(cli, stops, "", match="does not belong to bead")


@pytest.mark.parametrize("block", [SWARM_BLOCK, WORKER_BLOCK])
def test_an_older_generation_with_an_exact_owner_is_replaced(
    shape_cli: _Factory, block: str
) -> None:
    cli = shape_cli(block)
    members = _older_swarm(cli, generation=True)
    assert cli.launch().launched
    assert not any(path.exists() for path in members)


def test_an_owner_that_stops_vouching_after_the_preview_stops_the_cleanup(
    shape_cli: _Factory, monkeypatch: pytest.MonkeyPatch, stops: list[Any]
) -> None:
    cli = shape_cli(SWARM_BLOCK)
    members = _older_swarm(cli, generation=True)
    # The lead runs, so the rerun keeps it and it is no target of the cleanup.
    (members[1] / "done.json").unlink()
    _refused_after(
        cli,
        stops,
        monkeypatch,
        _PREPARE,
        lambda: _without(members[1], "bead_id", "epic_bead_id", "phase_bead_id"),
        match="changed after",
    )


@pytest.mark.parametrize("block", [SWARM_BLOCK, WORKER_BLOCK])
def test_older_history_without_a_generation_stays_and_lets_the_task_run(
    shape_cli: _Factory, block: str
) -> None:
    cli = shape_cli(block)
    clan = f"research.{cli.task_id}"
    old = cli.swarm(clan)
    for member in old:
        _without(member, "launch_bead_id", "agent_clan_generation")
    cli.assign(f"{clan}.final")
    assert cli.launch().launched
    assert all(path.exists() for path in old)


# --- Work that still runs, with no assignee to lead to it ---------------------


@pytest.mark.parametrize("block", [SWARM_BLOCK, WORKER_BLOCK])
@pytest.mark.parametrize("finished_worker", [True, False])
@pytest.mark.parametrize("state", ["live", "waiting", "held"])
def test_a_running_retry_of_the_worker_keeps_the_bead(
    shape_cli: _Factory,
    capsys: pytest.CaptureFixture[str],
    stops: list[Any],
    block: str,
    finished_worker: bool,
    state: str,
) -> None:
    cli = shape_cli(block)
    name = f"{cli.task_id}.r0"
    retry = cli.agent(name, state="done" if state == "held" else state)
    if state == "held":
        hold_agent(retry, name)
    if finished_worker:
        cli.agent(cli.task_id, bead_id=cli.task_id)
    before = _snapshot(cli)

    result = cli.launch()
    assert (result.launch_state, result.agent_name) == ("already_running", name)
    assert name in capsys.readouterr().out
    _untouched(cli, stops, "", before)


@pytest.mark.parametrize("block", [SWARM_BLOCK, WORKER_BLOCK])
def test_a_running_owner_in_a_mixed_clan_is_ambiguous(
    shape_cli: _Factory, stops: list[Any], block: str
) -> None:
    cli = shape_cli(block)
    clan = f"research.{cli.task_id}"
    members = cli.swarm(clan, live={"final": "live"})
    cli.amend(members[0], launch_bead_id="other-9")
    _refused(cli, stops, "", match="also has agents of other beads")


def test_a_running_retry_of_a_member_keeps_only_its_slot(
    shape_cli: _Factory,
) -> None:
    cli = shape_cli(SWARM_BLOCK)
    task = cli.task_id
    alpha, final, linker = cli.swarm(task)
    retry = cli.agent(
        f"{task}.alpha.r0",
        state="live",
        agent_clan=task,
        agent_clan_generation=f"g-{task}",
    )
    assert cli.launch().launched
    [call] = cli.calls
    assert call["expected_names"] == {f"{task}.final", f"{task}.linker"}
    assert retry.exists() and alpha.exists()
    assert not final.exists() and not linker.exists()


@pytest.mark.parametrize("assigned", [True, False])
def test_a_running_retry_of_the_lead_keeps_the_whole_swarm(
    shape_cli: _Factory, stops: list[Any], assigned: bool
) -> None:
    cli = shape_cli(SWARM_BLOCK)
    task = cli.task_id
    cli.swarm(task)
    name = f"{task}.final.r0"
    cli.agent(
        name,
        state="live",
        bead_id=task,
        agent_clan=task,
        agent_clan_generation=f"g-{task}",
    )
    assignee = name if assigned else ""
    if assigned:
        cli.assign(name)
    before = _snapshot(cli)

    result = cli.launch()
    assert (result.launch_state, result.agent_name) == ("already_running", name)
    _untouched(cli, stops, assignee, before)


def test_a_running_planner_that_the_recipe_leaves_out_keeps_the_bead(
    shape_cli: _Factory, stops: list[Any]
) -> None:
    cli = shape_cli(SWARM_BLOCK)
    task = cli.task_id
    cli.swarm(task)
    cli.agent(
        f"{task}.plan",
        state="live",
        bead_id=task,
        agent_clan=task,
        agent_clan_generation=f"g-{task}",
    )
    before = _snapshot(cli)
    result = cli.launch()
    assert result.launch_state == "already_running"
    assert result.agent_name == f"{task}.plan"
    _untouched(cli, stops, "", before)


# --- A former owner's name is no proof ----------------------------------------


@pytest.mark.parametrize("assignee", ["other.plan", "other.final"])
@pytest.mark.parametrize("block", [SWARM_BLOCK, WORKER_BLOCK])
def test_a_missing_former_owner_needs_more_than_its_suffix(
    shape_cli: _Factory, stops: list[Any], assignee: str, block: str
) -> None:
    cli = shape_cli(block)
    cli.swarm(cli.task_id)
    cli.assign(assignee)
    _refused(cli, stops, assignee, match="does not match")


def test_the_missing_lead_of_the_tasks_own_swarm_does_not_block_a_worker(
    shape_cli: _Factory,
) -> None:
    cli = shape_cli(WORKER_BLOCK)
    members = cli.swarm(cli.task_id)
    shutil.rmtree(members[1])
    cli.assign(f"{cli.task_id}.final")
    assert cli.launch().launched
    assert cli.saved() == (Status.IN_PROGRESS, cli.task_id)


# --- A dismissed agent that is only stored as a copy ---------------------------


def _dismissed(cli: ShapeCli, name: str) -> Path:
    path = cli.home / ".sase/dismissed_bundles/202605/20260501010101.json"
    path.parent.mkdir(parents=True)
    stored = {"raw_suffix": path.stem, "agent_name": name, "workflow_name": name}
    path.write_text(json.dumps(stored), "utf-8")
    return path


def test_a_stored_member_cannot_prove_whose_it_was(
    shape_cli: _Factory, stops: list[Any]
) -> None:
    cli = shape_cli(SWARM_BLOCK)
    stored = _dismissed(cli, f"{cli.task_id}.final")
    _refused(cli, stops, "", match="only stored as a dismissed agent")
    assert stored.exists()


def test_a_worker_still_replaces_the_stored_copy_under_its_own_name(
    shape_cli: _Factory,
) -> None:
    cli = shape_cli(WORKER_BLOCK)
    stored = _dismissed(cli, cli.task_id)
    assert cli.launch().launched
    assert not stored.exists()
