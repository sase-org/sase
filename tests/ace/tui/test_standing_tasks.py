"""Standing tasks in the Beads detail and preview, their loading, and their keys."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from dataclasses import replace
from functools import partial
from pathlib import Path
from threading import get_ident
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from rich.console import Console, RenderableType

from sase.ace.tui.actions.artifacts_beads import ArtifactsBeadsActionsMixin
from sase.ace.tui.bead_touches import own_bead_ids_for_agent
from sase.ace.tui.modals.bead_preview_render import (
    bead_card_palette,
    build_bead_meta,
    build_bead_related,
)
from sase.ace.tui.modals.confirm_action_modal import ConfirmActionModal
from sase.ace.tui.modals.standing_pause_modal import StandingPauseModal
from sase.ace.tui.models.bead_preview import BeadStoreRef, load_bead_preview
from sase.ace.tui.widgets.artifacts import beads_delivery
from sase.ace.tui.widgets.artifacts.beads_data import BeadsSnapshot, load_beads_snapshot
from sase.ace.tui.widgets.artifacts.beads_delivery import BeadDeliveryLoader
from sase.ace.tui.widgets.artifacts.beads_detail import (
    bead_preview_markdown,
    bead_properties_header,
)
from sase.ace.tui.widgets.artifacts.beads_data_models import (
    ProjectBead,
)
from sase.ace.tui.widgets.artifacts.beads_list import BeadRow, build_bead_options
from sase.ace.tui.widgets.artifacts.beads_navigation_detail import (
    BeadsNavigationDetailMixin,
)
from sase.ace.tui.widgets.artifacts.beads_standing_log import start_standing_read
from sase.ace.tui.widgets.artifacts.beads_standing import (
    group_standing_runs,
)
from sase.ace.tui.widgets.artifacts.plans_data_models import PlansProject
from sase.axe import config, standing_inventory, standing_store, state
from sase.axe.standing_detail import StandingDetail, load_standing_detail
from sase.bead.changes.delivery import BeadDelivery
from sase.bead.model import Issue, IssueType, Status
from sase.bead.project import BeadProject
from sase.core.rust import require_rust_binding
from tests.ace.tui._artifacts_beads_helpers import pinned_clock, snapshot  # noqa: F401
from tests.ace.tui._standing_task_helpers import (
    run_issue,
    standing_issue,
    standing_snapshot,
)
from tests.ace.tui.widgets._agent_display_helpers import make_agent

pytestmark = pytest.mark.usefixtures("pinned_clock")

S1 = ("alpha", "alpha-s1")


def _rows(
    value: BeadsSnapshot,
    *,
    expanded: set[tuple[str, str]] | None = None,
    matched: set[str] | None = None,
) -> list[str]:
    options, _rows = build_bead_options(
        value,
        project_scope="alpha",
        loading=False,
        expanded_epics=expanded or set(),
        matched_option_ids=None if matched is None else frozenset(matched),
    )
    return [str(option.prompt) for option in options]


def _render(renderable: RenderableType) -> str:
    console = Console(width=110, color_system=None)
    with console.capture() as capture:
        console.print(renderable)
    return "\n".join(" ".join(line.split()) for line in capture.get().splitlines())


def _lines_with(rows: list[str], token: str) -> list[str]:
    return [row for row in rows if token in row]


def test_detail_and_preview_show_the_same_facts(tmp_path: Path) -> None:
    value = standing_snapshot(tmp_path)
    issue = next(item.issue for item in value.tasks if item.issue.id == "alpha-s1")
    detail = StandingDetail(
        "running",
        23,
        (),
        (
            ("Last check", "success · 40m ago"),
            ("Today", "4 of 12 runs"),
            ("Set aside", "a.py\nb.py"),
        ),
    )
    shown = _render(
        bead_properties_header(
            issue, value, project="alpha", project_name="Alpha", standing=detail
        )
    )
    assert shown.startswith("⟳ alpha-s1 · Python files stay within 700 lines")
    for line in (
        "State ● running 1d · alpha-s1r22",
        "Last check success · 40m ago",
        "Today 4 of 12 runs",
        "Set aside a.py\nb.py",
        "Runs 23 total, newest 20 shown",
    ):
        assert line in shown
    assert "alpha-s1r2 " not in shown

    markdown = bead_preview_markdown(issue, value, project="alpha", standing=detail)
    assert "**State:** ● running 1d · alpha-s1r22" in markdown
    assert "**Set aside:** a.py, b.py" in markdown
    assert "## Runs\n\n23 total, newest 20 shown\n\n- ● alpha-s1r22" in markdown


def test_the_detail_shows_the_state_of_the_list(tmp_path: Path) -> None:
    value = standing_snapshot(tmp_path)
    group = value.standing[S1]
    waits = "alpha-s1r22 · for 2h · split waits for a free runner slot"
    summary = {**group.facts.summary, "state": "waiting"}
    facts = replace(group.facts, summary=summary)
    value = replace(value, standing={**value.standing, S1: replace(group, facts=facts)})
    # The facts load later, and the state must not change with them.
    detail = StandingDetail("running", 23, (), (("Waiting", waits),))
    shown = _render(
        bead_properties_header(
            group.task, value, project="alpha", project_name="Alpha", standing=detail
        )
    )
    assert "State ◌ waiting 1d · alpha-s1r22" in shown
    assert f"Waiting {waits}" in shown
    markdown = bead_preview_markdown(
        group.task, value, project="alpha", standing=detail
    )
    assert "**State:** ◌ waiting 1d · alpha-s1r22" in markdown
    assert "    ◌ waiting 1d  ✓" in _lines_with(_rows(value), "alpha-s1 ")[0]


def _paused(value: BeadsSnapshot, bead_id: str) -> str:
    issue = next(item.issue for item in value.tasks if item.issue.id == bead_id)
    return _render(
        bead_properties_header(issue, value, project="alpha", project_name="Alpha")
    )


def test_a_paused_task_says_why_before_anything_is_loaded(tmp_path: Path) -> None:
    assert "State ‖ paused since Jul 6 · 3 misses in a row" in _paused(
        standing_snapshot(tmp_path), "alpha-s2"
    )


@pytest.fixture
def store(project_dir: Path) -> Iterator[BeadProject]:
    with BeadProject(project_dir) as project:
        yield project


@pytest.fixture
def project_dir(tmp_path: Path) -> Path:
    with BeadProject.init(tmp_path):
        return tmp_path


def _standing_with_runs(project: BeadProject, verdicts: list[str]) -> Issue:
    """Create a standing task with one ended run a minute, all of them today."""
    from datetime import UTC, datetime, timedelta

    task = project.create(
        "Files stay small",
        IssueType.TASK,
        size="small",
        task_type="standing",
        external_ref="standing:file-size",
    )
    path = str(project.beads_dir)
    start = datetime.now(UTC) - timedelta(seconds=len(verdicts) * 2 + 2)
    for index, verdict in enumerate(verdicts):
        moment = start + timedelta(seconds=index * 2)
        response = require_rust_binding("bead_standing_start")(
            path,
            {
                "standing_id": task.id,
                "external_ref": f"job-run:size/split/{index}",
                "title": "Split big.py",
                "size": "small",
                "item": "big.py",
                "evidence": "737 lines",
                "now": moment.isoformat(),
            },
            origin="host",
        )
        if verdict:
            require_rust_binding("bead_standing_settle")(
                path,
                response["issue"]["id"],
                {
                    "verdict": verdict,
                    "summary": "still 737 lines",
                    "verify": "Count the lines",
                    "evidence": ["abcdef0"],
                    "now": (moment + timedelta(seconds=1)).isoformat(),
                },
                origin="host",
            )
    return project.show(task.id)


def _record_check(run_id: str, *, status: str = "success") -> None:
    minute = int(run_id[-1])
    state.write_chop_run(
        state.ChopRunEntry(
            run_id=run_id,
            lumberjack_name="size",
            chop_name=standing_inventory.load_axe_config()
            .lumberjacks["size"]
            .chops[0]
            .name,
            started_at=f"2026-07-01T11:{minute:02}:00Z",
            finished_at=f"2026-07-01T12:{minute:02}:00Z",
            duration_ms=1,
            status=status,
            result={"findings": []},
        )
    )


def _configure_job(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(standing_store, "local_timezone_name", lambda: "UTC")
    routines = config._parse_lumberjacks(
        {
            "size": {
                "description": "Checks",
                "chops": {
                    "split": {
                        "description": "Split files",
                        "standing": "file-size",
                        "runs": {"per_day": 5},
                        "for_each": [{"project": "alpha"}],
                    }
                },
            }
        }
    )
    monkeypatch.setattr(
        standing_inventory,
        "load_axe_config",
        lambda: config.AxeConfig(lumberjacks=routines),
    )
    _record_check("check1")


def test_the_detail_reads_the_job_its_limit_and_what_is_set_aside(
    store: BeadProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = _standing_with_runs(store, ["missed", "missed"])

    # A machine without the job still knows the runs.
    monkeypatch.setattr(
        standing_inventory, "load_axe_config", lambda: config.AxeConfig()
    )
    monkeypatch.setattr(standing_store, "local_timezone_name", lambda: "UTC")
    facts = dict(load_standing_detail("alpha", store.beads_dir, task).facts)
    assert facts["Last check"] == "No job configured on this machine"
    assert facts["Set aside"].startswith("big.py until ")

    _configure_job(monkeypatch)
    detail = load_standing_detail("alpha", store.beads_dir, task)
    facts = dict(detail.facts)
    assert detail.total == 2 and detail.state == "true"
    assert facts["Last check"].startswith("success")
    assert facts["Today"].endswith("of 5 runs")

    def broken() -> config.AxeConfig:
        raise ValueError("bad config\nmore")

    monkeypatch.setattr(standing_inventory, "load_axe_config", broken)
    facts = dict(load_standing_detail("alpha", store.beads_dir, task).facts)
    assert facts["Last check"] == "Unavailable: bad config"


def test_the_preview_card_shows_state_facts_and_ended_runs(
    store: BeadProject, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure_job(monkeypatch)
    task = _standing_with_runs(store, ["missed", ""])
    preview = load_bead_preview(
        task.id, BeadStoreRef("alpha", "Alpha", store.beads_dir, tmp_path)
    )
    palette = bead_card_palette(SimpleNamespace(background="#000", foreground="#fff"))
    related = build_bead_related(preview, palette=palette)
    assert related is not None
    card = _render(related)
    assert "RUNS · 2 total" in card and "missed" in card and "running" in card
    meta = _render(build_bead_meta(preview))
    assert "State ● running" in meta and "of 5 runs" in meta


def test_the_snapshot_groups_runs_and_does_not_call_the_task_blocked(
    store: BeadProject, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = _standing_with_runs(store, ["fixed", ""])
    require_rust_binding("bead_standing_hold")(
        str(store.beads_dir), "job-run:size/split/1", origin="host"
    )
    module = "sase.ace.tui.widgets.artifacts.beads_data."
    alpha = PlansProject("alpha", "Alpha", str(tmp_path))
    monkeypatch.setattr(f"{module}_resolve_projects", lambda _project: (alpha,))
    monkeypatch.setattr(f"{module}_project_beads_dir", lambda _name: store.beads_dir)
    monkeypatch.setattr(f"{module}_project_document_roots", lambda _item: {})
    monkeypatch.setattr(f"{module}_load_pending_triage", dict)

    _configure_job(monkeypatch)

    value = load_beads_snapshot("alpha", include_external=False)

    group = value.standing[("alpha", task.id)]
    assert group.state == "running" and len(group.runs) == 2
    assert group.facts.summary["today"]["per_day"] == 5
    assert [run["state"] for run in group.facts.runs.values()] == ["running", "fixed"]
    assert ("alpha", task.id) not in value.blocked_ids

    # A later check changes no bead. The log is asked again, but not on every tick.
    def unchanged(_path: Path) -> Any:
        raise AssertionError("the store did not change")

    monkeypatch.setattr(f"{module}_load_project_beads", unchanged)
    again = partial(load_beads_snapshot, "alpha", include_external=False)
    assert again(previous=value) is value
    _record_check("check2", status="check_error")
    later = again(previous=replace(value, standing_read_at=-1000.0))
    assert later.standing[("alpha", task.id)].state == "error"
    assert again(previous=later) is later


def test_a_store_without_jobs_or_a_log_still_has_its_section(
    store: BeadProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = _standing_with_runs(store, ["fixed"])

    def broken() -> config.AxeConfig:
        raise ValueError("bad config")

    monkeypatch.setattr(standing_inventory, "load_axe_config", broken)
    tasks = [ProjectBead("alpha", task)]
    key = ("alpha", task.id)

    def read(beads_dir: Path) -> StandingFactsByTask:
        asked = start_standing_read(tasks, {"alpha": beads_dir}, {"alpha": "Alpha"})
        assert asked is not None
        return asked.result()

    facts = read(store.beads_dir)
    assert facts[key].summary["state"] == "open"

    facts = read(store.beads_dir / "gone")
    group = group_standing_runs(tasks, facts, {})[key]
    assert group.state == "unavailable" and group.facts.error


async def test_the_shown_task_loads_off_the_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    issue = standing_issue("alpha-s1", "Files stay small")
    row = BeadRow("task", "task:alpha-s1", "alpha", issue)
    detail = StandingDetail("true", 0, (), ())
    threads: list[int] = []

    def load(*_args: Any) -> StandingDetail:
        threads.append(get_ident())
        return detail

    monkeypatch.setattr(beads_delivery, "_load", lambda *_args: BeadDelivery())
    monkeypatch.setattr(beads_delivery, "_load_standing", load)
    pane = SimpleNamespace(
        artifacts_active=True,
        is_mounted=True,
        selected_row=lambda: row,
        show_detail_body=Mock(),
        show_detail_properties=Mock(),
    )
    loader = BeadDeliveryLoader(pane)  # type: ignore[arg-type]
    for _ in range(2):
        loader.refresh()
        await asyncio.gather(*pane._beads_delivery_tasks)

    assert loader.known_standing(row) is detail
    pane.show_detail_properties.assert_called_once_with(row)
    pane.show_detail_body.assert_not_called()
    assert len(threads) == 2 and get_ident() not in threads


def _host(issue: Issue) -> Any:
    host = ArtifactsBeadsActionsMixin()
    row = BeadRow("task", f"task:{issue.id}", "alpha", issue)
    host.__dict__.update(
        _selected_bead=lambda: (SimpleNamespace(snapshot=None), row),
        notify=Mock(),
        push_screen=Mock(),
        _submit_bead_mutation=Mock(),
    )
    return host


def test_the_snooze_key_pauses_and_resumes_a_standing_task(store: BeadProject) -> None:
    task = _standing_with_runs(store, [])
    host = _host(task)
    host.action_beads_snooze()
    modal, answered = host.push_screen.call_args.args
    assert isinstance(modal, StandingPauseModal)
    answered(None)
    host._submit_bead_mutation.assert_not_called()
    answered("Release freeze")
    host._submit_bead_mutation.call_args.kwargs["mutation"](store)
    paused = store.show(task.id)
    assert paused.task_type_fields["paused_reason"] == "Release freeze"

    host = _host(paused)
    host.action_beads_snooze()
    modal, answered = host.push_screen.call_args.args
    assert isinstance(modal, ConfirmActionModal)
    answered(False)
    host._submit_bead_mutation.assert_not_called()
    answered(True)
    host._submit_bead_mutation.call_args.kwargs["mutation"](store)
    assert "paused_at" not in store.show(task.id).task_type_fields


@pytest.mark.parametrize(
    ("issue", "actions"),
    [
        (
            standing_issue("alpha-s1", "Docs match"),
            ("beads_launch_work", "beads_cycle_status"),
        ),
        (
            run_issue("alpha-s1", 1),
            ("beads_launch_work", "beads_cycle_status", "beads_snooze"),
        ),
    ],
)
def test_task_actions_say_that_the_scheduler_owns_the_bead(
    issue: Issue, actions: tuple[str, ...]
) -> None:
    host = _host(issue)
    for action in actions:
        call: Callable[[], None] = getattr(host, f"action_{action}")
        call()
        assert "The scheduler manages it" in host.notify.call_args.args[0]
    host.push_screen.assert_not_called()
    host._submit_bead_mutation.assert_not_called()


@pytest.mark.parametrize(
    ("issue", "label"),
    [
        (standing_issue("alpha-s1", "Docs match"), "pause"),
        (standing_issue("alpha-s1", "Docs match", paused_at="2026-07-06"), "resume"),
        (
            replace(standing_issue("alpha-s1", "Docs match"), status=Status.CLOSED),
            None,
        ),
        (run_issue("alpha-s1", 1), None),
    ],
)
def test_the_footer_offers_only_what_the_row_can_do(
    issue: Issue, label: str | None
) -> None:
    row = BeadRow("task", f"task:{issue.id}", "alpha", issue)
    pane = SimpleNamespace(selected_row=lambda: row, _snapshot=None)
    entries = dict(
        BeadsNavigationDetailMixin._conditional_footer_entries(pane)  # type: ignore[arg-type]
    )
    assert entries.get("beads_snooze") == label
    assert "beads_launch_work" not in entries


def test_an_agent_of_a_run_owns_the_run_bead() -> None:
    agent = make_agent(agent_name="chop.split.1", launch_bead_id="sase-r57")
    assert own_bead_ids_for_agent(agent) == ("sase-r57",)
    agent = make_agent(
        agent_name="worker", phase_bead_id="sase-1.4", launch_bead_id="sase-1.4"
    )
    assert own_bead_ids_for_agent(agent) == ("sase-1.4",)
