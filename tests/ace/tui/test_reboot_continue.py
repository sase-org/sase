"""One key that continues every agent a restart paused on this machine."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui._app_action_availability import check_app_action
from sase.ace.tui.actions.event_refresh import _reboot
from sase.ace.tui.actions.event_refresh._reboot import continuable_pauses
from sase.ace.tui.app import AceApp
from sase.ace.tui.commands import CommandContext, is_command_available
from sase.ace.tui.commands.context import extract_command_context
from sase.ace.tui.durable_submit import DurableSubmitHandle
from sase.ace.tui.keymaps import load_keymap_registry
from sase.ace.tui.proc_observer import ProcCompletionRecord
from sase.ace.tui.widgets import KeybindingFooter
from sase.ace.tui.widgets.reboot_line import RebootLine
from sase.main.parser import create_parser
from sase.main.reboot_handler import handle_reboot_command
from sase.ops.io import read_operation_result, write_operation_request
from sase.ops.models import (
    OPERATION_ENV,
    PROC_ID_ENV,
    REQUEST_ENV,
    RESULT_ENV,
    DurableOperationRequest,
    DurableOperationResult,
)
from sase.reboot import successor
from sase.reboot.presentation import format_resume_outcomes
from sase.reboot.readiness import Readiness
from sase.reboot.returns import ReturnResult
from sase.reboot.status import AgentStatus
from sase.reboot.store import RebootStore
from sase.reboot.summary import RestartSummary, read_restart_summary
from tests._command_availability_helpers import catalog_by_id, make_agent
from tests.test_reboot_successor import Paused

from ._reboot_fixtures import status, summary
from .test_artifacts_relation_key_resolution import (
    _available_for_key,
    _KeyResolutionApp,
)


def paused(name: str, **kwargs: Any) -> AgentStatus:
    return status(
        name,
        "paused",
        "was cut off while working",
        action="resume",
        command=f"sase reboot resume {name}",
        **kwargs,
    )


def settled(*agents: AgentStatus) -> RestartSummary:
    return summary("settled", *agents, seen=True)


def test_warned_waiting_and_returned_agents_are_not_counted() -> None:
    view = settled(
        paused("one"),
        paused("two", save_state="verified"),
        paused("half-commit", finishing=True),
        paused("unsaved", save_state="failed"),
        status("later", "paused", action="wait"),
        status("gone", "needs_you", action="inspect"),
        status("home", "back"),
    )
    assert view.continuable == 2 and view.paused == 5
    for nothing in (None, RestartSummary("none"), RestartSummary("error"), Mock()):
        assert continuable_pauses(SimpleNamespace(_reboot_summary=nothing)) == 0
    assert continuable_pauses(SimpleNamespace()) == 0


@pytest.mark.parametrize("count", [0, 1, 3])
def test_footer_names_the_count_whatever_is_selected(count: int) -> None:
    footer = KeybindingFooter()
    remote = make_agent()
    remote.fleet_origin_alias = "apollo"
    monitor = make_agent()
    monitor.agent_session_role, monitor.role_suffix = "monitor", "--mon"
    clan = make_agent()
    clan.is_clan_container = True
    entry = ("b", f"bring back {count}")
    for agent in (None, make_agent(), remote, monitor, clan):
        shown = footer._compute_agent_bindings(agent, continuable_pause_count=count)
        assert shown.count(entry) == (count > 0)
        assert any("bring back" in label for _, label in shown) == (count > 0)
    archive = footer._compute_archive_bindings(continuable_pause_count=count)
    assert (entry in archive) == (count > 0)
    unbound = {"keymaps": {"app": {"continue_paused_agents": "unbound"}}}
    footer.set_keymap_registry(load_keymap_registry(unbound))
    archive = footer._compute_archive_bindings(continuable_pause_count=count)
    assert not any("bring back" in label for _, label in archive)


def test_b_has_one_owner_per_tab_and_rebase_stays_on_artifacts() -> None:
    for view, owners in (
        (settled(), ()),
        (settled(paused("one")), ("continue_paused_agents",)),
    ):
        apps = {
            "agents": _KeyResolutionApp(tab="agents"),
            "services": _KeyResolutionApp(tab="services"),
            "patches": _KeyResolutionApp(tab="artifacts", pane_key="patches"),
            "beads": _KeyResolutionApp(tab="artifacts", pane_key="beads"),
        }
        for app in apps.values():
            app._reboot_summary = view  # type: ignore[attr-defined]
        assert _available_for_key(apps["agents"], "b") == owners
        assert _available_for_key(apps["services"], "b") == ()
        assert _available_for_key(apps["patches"], "b") == ("rebase",)
        assert _available_for_key(apps["beads"], "b") == ("start_bead_issue_mode",)


def test_key_works_beside_a_remote_row_but_not_in_a_prompt() -> None:
    app = _KeyResolutionApp(tab="agents")
    app._reboot_summary = settled(paused("one"))  # type: ignore[attr-defined]
    app._get_selected_agent = lambda: SimpleNamespace(  # type: ignore[attr-defined]
        fleet_origin_alias="apollo"
    )

    def available() -> bool | None:
        return check_app_action(app, "continue_paused_agents", (), lambda *_: True)

    assert available() is True
    app._screen_stack = (object(),)  # type: ignore[assignment]
    app._prompt_input_active = lambda: True  # type: ignore[method-assign]
    assert available() is False


def test_palette_offers_it_only_while_something_is_paused() -> None:
    spec = catalog_by_id()["app.continue_paused_agents"]
    assert spec.key_display == "b" and spec.tabs == ("agents",)
    remote = CommandContext(
        tab="agents", selected_agent_remote=True, continuable_pause_count=1
    )
    assert is_command_available(spec, remote)
    assert not is_command_available(spec, CommandContext(tab="agents"))
    elsewhere = CommandContext(tab="artifacts", continuable_pause_count=1)
    assert not is_command_available(spec, elsewhere)
    app = AceApp(auto_start_axe=False, initial_tab="agents")
    app._reboot_summary = settled(paused("one"), paused("two"))
    assert extract_command_context(app).continuable_pause_count == 2


def test_the_key_may_share_a_custom_binding_only_across_tabs() -> None:
    for partner in ("rebase", "start_bead_issue_mode"):
        keys = {"continue_paused_agents": "f8", partner: "f8"}
        app = load_keymap_registry({"keymaps": {"app": keys}}).app
        assert app.continue_paused_agents == "f8"
    clash = {"keymaps": {"app": {"continue_paused_agents": "q"}}}
    assert load_keymap_registry(clash).app.continue_paused_agents == "b"


def test_outcomes_fit_in_one_sentence() -> None:
    assert format_resume_outcomes([]) == "No paused agent can be continued now."
    assert (
        format_resume_outcomes(
            [
                ("back", "ignored"),
                ("back", None),
                ("starting", None),
                ("deferred", "the network is down"),
                ("not_started", "the network is down"),
                ("deferred", "claude has no login"),
                ("left", "the hold has changed"),
                ("failed", None),
            ]
        )
        == "2 continued · 1 starting · 3 waiting (the network is down; "
        "claude has no login) · 1 refused · 1 failed"
    )


# --- The real app ------------------------------------------------------------


async def _until(page: AcePage, ready: Callable[[], bool]) -> None:
    await page.wait_for(lambda _state: ready())


def _footer(page: AcePage) -> str:
    footer = page.app.query_one("#keybinding-footer", KeybindingFooter)
    content = footer._resolve_content_widget()
    assert content is not None
    return str(content.content).replace("\N{NO-BREAK SPACE}", " ")


class Procs:
    """The proc service. It runs nothing until the test says how that went."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.requests: list[dict[str, Any]] = []
        self.accepting = threading.Event()
        self.accepting.set()
        monkeypatch.setattr(
            "sase.ace.tui.durable_submit.submit_durable_proc_request", self._submit
        )

    def _submit(self, **request: Any) -> DurableSubmitHandle:
        self.requests.append(request)
        assert self.accepting.wait(timeout=30)
        name = f"proc-{len(self.requests)}"
        return DurableSubmitHandle(name, request["operation"], f"/tmp/{name}.json")

    async def finish(self, page: AcePage, result: DurableOperationResult) -> None:
        app = page.app
        await _until(page, lambda: result.proc_id in app._proc_completion_callbacks)
        app._deliver_observed_completion(
            ProcCompletionRecord(result.proc_id, result.operation, result),
            app._proc_projection,
        )


def _done(message: str, *, success: bool = True) -> DurableOperationResult:
    return DurableOperationResult("reboot.resume", "proc-1", success, message)


async def _agents_tab(page: AcePage, ready: Callable[[], bool]) -> None:
    await page.expect_state("tab", "agents")
    page.app._schedule_reboot_refresh()
    await _until(page, ready)


@pytest.mark.parametrize("opener", ["tab", "details"])
async def test_two_presses_start_one_proc_and_end_in_one_toast(
    monkeypatch: pytest.MonkeyPatch, opener: str
) -> None:
    view = settled(paused("one"), paused("two"), paused("half", finishing=True))
    monkeypatch.setattr(_reboot, "read_restart_summary", lambda: view)
    procs = Procs(monkeypatch)
    async with AcePage(initial_tab="agents") as page:
        app = page.app
        notify = Mock()
        monkeypatch.setattr(app, "notify", notify)
        await _agents_tab(page, lambda: continuable_pauses(app) == 2)
        assert "b bring back 2" in _footer(page)
        if opener == "details":
            await page.press("comma", "b")
            await page.expect_modal("RebootDetailsModal")
            text = page.app.screen.query_one("#reboot-help").content.plain
            assert "b Bring back 2" in text
        # The first request is still on its way at the second press.
        procs.accepting.clear()
        await page.press("b", "b")
        procs.accepting.set()
        await _until(page, lambda: len(procs.requests) == 1)
        (request,) = procs.requests
        assert request["argv"][-3:] == ["reboot", "resume", "--all"]
        assert request["request"].payload == {"leave_warned": True}
        assert "already being continued" in notify.call_args.args[0]
        notify.reset_mock()

        view = settled(status("one", "back"), paused("two"))
        RebootStore().mark_seen("moved")
        await procs.finish(page, _done("1 continued · 1 refused", success=False))
        notify.assert_called_once_with(
            "1 continued · 1 refused · ,b Details",
            title="Paused agents",
            severity="warning",
        )
        await _until(page, lambda: continuable_pauses(app) == 1)
        assert "b bring back 1" in _footer(page)
        assert len(procs.requests) == 1


async def test_nothing_happens_without_a_pause_or_on_another_tab(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    view = settled(paused("half", finishing=True))
    monkeypatch.setattr(_reboot, "read_restart_summary", lambda: view)
    rebase = Mock()
    monkeypatch.setattr(AceApp, "action_rebase", lambda self: rebase())
    procs = Procs(monkeypatch)
    async with AcePage(initial_tab="agents") as page:
        app = page.app
        await _agents_tab(page, lambda: app._reboot_summary == view)
        await page.press("b")
        app.action_show_reboot_details()
        await page.expect_modal("RebootDetailsModal")
        entry = app.screen.query_one("#reboot-rows").highlighted_option.prompt.plain
        assert "unfinished commit" in entry and "b leaves this one to you." in entry
        assert "sase reboot resume half" in entry
        await page.press("b", "escape")
        rebase.assert_not_called()

        view = settled(paused("one"))
        RebootStore().mark_seen("moved")
        await _agents_tab(page, lambda: continuable_pauses(app) == 1)
        await page.press("shift+tab")
        await page.expect_state("tab", "services")
        await page.press("b")
        await page.pause()
    assert not procs.requests
    rebase.assert_not_called()


# --- The command and the real store -------------------------------------------


def _run_as_proc(
    monkeypatch: pytest.MonkeyPatch, root: Path, *, payload: dict[str, Any]
) -> DurableOperationResult:
    """Run what the key submitted, as its supervisor would."""
    request, result = root / "request.json", root / "result.json"
    write_operation_request(request, DurableOperationRequest("reboot.resume", payload))
    with monkeypatch.context() as patch:
        for name, value in (
            (OPERATION_ENV, "reboot.resume"),
            (PROC_ID_ENV, "proc-1"),
            (REQUEST_ENV, str(request)),
            (RESULT_ENV, str(result)),
        ):
            patch.setenv(name, value)
        args = create_parser(only="reboot").parse_args(["reboot", "resume", "--all"])
        code = handle_reboot_command(args)
    done = read_operation_result(
        result, expected_operation="reboot.resume", expected_proc_id="proc-1"
    )
    # The supervisor calls a mismatch an error.
    assert done.success == (code == 0)
    return done


def _use_recovery_of(monkeypatch: pytest.MonkeyPatch, *agents: Paused) -> None:
    """Start each successor in the fake provider of its own agent."""
    by_workspace = {str(a.txn.workspace_dir): a.txn for a in agents}
    by_session = {a.txn.session: a.txn for a in agents}
    deps = replace(
        agents[0].txn.deps(),
        load_subject=None,
        spawn_successor=lambda **kw: by_workspace[kw["workspace_dir"]]._spawn(**kw),
        resolve_session_plan=lambda base, project: by_session[base].session_plan(),
    )
    monkeypatch.setattr(successor, "RecoveryDeps", lambda: deps)


@pytest.fixture
def two(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Paused, Paused]:
    """Two agents that were working when the machine crashed."""
    first = Paused(tmp_path, monkeypatch)
    second = Paused(
        tmp_path / "second",
        monkeypatch,
        beside=first,
        session="beta",
        project="proj2",
    )
    _use_recovery_of(monkeypatch, first, second)
    machine = first.machine
    machine.restart("b")
    for agent in (first, second):
        agent.hold_after_boot()
    with machine.store.change("boot-b") as change:
        change.retire_boots()
        change.advance([{"event": "settled"}])
    return first, second


async def test_a_crash_is_undone_with_one_key(
    two: tuple[Paused, Paused], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    procs = Procs(monkeypatch)
    async with AcePage(initial_tab="agents") as page:
        app = page.app
        notify = Mock()
        monkeypatch.setattr(app, "notify", notify)
        await _agents_tab(page, lambda: continuable_pauses(app) == 2)
        line = app.query_one(RebootLine)
        assert line.display
        # A line that was hidden until now has no width before the next layout.
        await _until(page, lambda: "0 of 2 back · 2 paused" in line.render().plain)
        await page.press("b")
        await _until(page, lambda: bool(procs.requests))
        payload = dict(procs.requests[0]["request"].payload)
        done = await asyncio.to_thread(
            _run_as_proc, monkeypatch, tmp_path, payload=payload
        )
        assert done.message == "2 continued"
        await procs.finish(page, done)
        await _until(page, lambda: not line.display)
        assert continuable_pauses(app) == 0
        assert notify.call_args.args == ("2 continued",)
    for agent in two:
        assert agent.row()["state"] == "back"
        (call,) = agent.txn.provider_calls
        assert call["workspace_dir"] == str(agent.txn.workspace_dir)


def test_one_waits_and_one_is_refused(
    two: tuple[Paused, Paused], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = two
    original = successor.continue_turn

    def attempt(store: RebootStore, key: str, **kwargs: Any) -> ReturnResult:
        if key == second.key:
            return ReturnResult(key, "left", "the hold has changed")
        return original(store, key, **kwargs)

    monkeypatch.setattr(successor, "continue_turn", attempt)
    monkeypatch.setattr(Readiness, "of_provider", lambda *_: "the network is down")
    done = _run_as_proc(monkeypatch, tmp_path, payload={"leave_warned": True})
    assert not done.success
    assert done.message == "1 waiting (the network is down) · 1 refused"
    assert first.row()["resume_requested"] and not first.txn.provider_calls


@pytest.mark.parametrize("warned", ["finishing", "work_saved"])
def test_an_agent_with_a_warning_is_left_to_the_person(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, warned: str
) -> None:
    from sase.agent.hijack import ledger
    from tests._reboot_helpers import change_json

    first = Paused(tmp_path, monkeypatch)
    second = Paused(
        tmp_path / "second",
        monkeypatch,
        beside=first,
        session="beta",
        project="proj2",
    )
    if warned == "finishing":
        change_json(
            second.txn.parent / "agent_meta.json",
            lambda row: row.update(lifecycle_phase="finalizing"),
        )
    else:
        (second.txn.parent / "opened_siblings.json").write_text("{}")
    _use_recovery_of(monkeypatch, first, second)
    first.machine.restart("b")
    for agent in (first, second):
        agent.hold_after_boot(saved=agent is first or warned == "finishing")
    with first.machine.store.change("boot-b") as change:
        change.retire_boots()
        change.advance([{"event": "settled"}])

    view = read_restart_summary()
    assert (view.paused, view.continuable) == (2, 1)
    assert dict(view.rows)[second.key].warnings
    done = _run_as_proc(monkeypatch, tmp_path, payload={"leave_warned": True})
    assert done.success and done.message == "1 continued"
    assert first.row()["state"] == "back"
    assert second.row()["state"] == "held" and not second.txn.provider_calls
    held = ledger.load_record(second.txn.hijack_id)
    assert held and held["state"] == "held"
    # Nothing is left for the key. A person can still include it by hand.
    assert read_restart_summary().continuable == 0
    done = _run_as_proc(monkeypatch, tmp_path, payload={"leave_warned": True})
    assert done.success and done.message == "No paused agent can be continued now."


def test_an_unreadable_record_answers_the_key(
    two: tuple[Paused, Paused], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    two[0].machine.store.path.write_text('{"prompt":"private"')
    assert (
        continuable_pauses(SimpleNamespace(_reboot_summary=read_restart_summary())) == 0
    )
    done = _run_as_proc(monkeypatch, tmp_path, payload={"leave_warned": True})
    assert not done.success and "private" not in done.message


def test_another_proc_keeps_its_own_result(
    two: tuple[Paused, Paused], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = tmp_path / "result.json"
    monkeypatch.setenv(OPERATION_ENV, "axe.bgcmd")
    monkeypatch.setenv(RESULT_ENV, str(result))
    args = create_parser(only="reboot").parse_args(["reboot", "resume", "-a"])
    assert handle_reboot_command(args) == 0
    assert not result.exists()
