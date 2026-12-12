"""Live and unit coverage for TUI keys that used to be lost or misfiled."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from textual.app import App
from textual.events import Key
from textual.widgets import Button, Input, OptionList

from sase.ace.query_record import QueryRecord
from sase.ace.testing import AcePage
from sase.ace.tui._app_watchers_footprint import (
    FootprintTuiMixin,
    note_scoped_key,
)
from sase.ace.tui.actions._base_workflow import BaseWorkflowActionsMixin
from sase.ace.tui.actions._event_widgets import EventWidgetHandlersMixin
from sase.ace.tui.actions.agents import _archive_column_nav as archive_nav
from sase.ace.tui.actions.agents import _archive_shelf as archive_shelf
from sase.ace.tui.actions.agents._agent_enter_action import AgentEnterActionMixin
from sase.ace.tui.actions.agents._deck_layout_actions import (
    AgentDeckLayoutActionsMixin,
)
from sase.ace.tui.actions.agents._filter_bar_session import (
    AgentsFilterBarSessionMixin,
)
from sase.ace.tui.actions.agents._panel_detail import AgentPanelDetailMixin
from sase.ace.tui.actions.patch._query import PatchQueryMixin
from sase.ace.tui.actions.proposal_rebase import ProposalRebaseMixin
from sase.ace.tui.modals.command_palette_modal import CommandPaletteModal
from sase.ace.tui.modals.config_center_modal import ConfigCenterModal
from sase.ace.tui.modals.gate_input_panel import GateInputPanel
from sase.ace.tui.modals.machines_pane import MachinesPane
from sase.ace.tui.modals.memory_pane import MemoryPane, _TimeStripLink
from sase.ace.tui.modals.plan_approval_modal import PlanApprovalModal
from sase.ace.tui.modals.project_inventory_panes import RepoInventoryPane
from sase.ace.tui.modals.project_select_modal import ProjectSelectModal
from sase.ace.tui.modals.projects_pane import ProjectsPane
from sase.ace.tui.modals.tool_runs_pane import ToolRunsPane
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.models.agent_archive_view import (
    ARCHIVE_SECTION_PULSE,
    ARCHIVE_STATUS_ALREADY_INBOX,
    ARCHIVE_STATUS_RETURNED,
)
from sase.ace.tui.widgets.agent_archive_shelf import AgentArchiveShelf
from sase.ace.tui.widgets.agent_load_indicator import AgentLoadIndicator
from sase.ace.tui.widgets.artifacts.agents_pane import ArtifactsAgentsPane
from sase.ace.tui.widgets.artifacts.beads_pane import ArtifactsBeadsPane
from sase.ace.tui.widgets.artifacts.commits_pane import CommitsPane
from sase.ace.tui.widgets.artifacts.files_pane import ArtifactsFilesPane
from sase.ace.tui.widgets.artifacts.patches_pane import ArtifactsPatchesPane
from sase.ace.tui.widgets.artifacts.plans_pane import ArtifactsDocumentsPane
from sase.ace.tui.widgets.artifacts.view import ArtifactsView
from sase.ace.tui.widgets.filter_bar import FilterBarInput
from tests.ace.tui._projects_pane_test_helpers import (
    focus_projects_filter,
    patch_panes,
)
from tests.ace.tui.command_line._transcript_blocks_shared import (
    open_seeded_panel,
    to_normal,
)
from tests.footprint._tui_recorder import TuiRecorder, bundled_registry

Hits = Counter[tuple[str, str]]


@pytest.fixture()
def hits(monkeypatch: pytest.MonkeyPatch) -> Hits:
    """Count every ``tui:`` hit the running app records."""
    counted: Hits = Counter()

    def count(_self: object, feature_id: str, via: str) -> None:
        if feature_id.startswith("tui:"):
            counted[(feature_id, via)] += 1

    monkeypatch.setattr(FootprintTuiMixin, "_footprint_bump", count)
    return counted


def _agent(name: str) -> Agent:
    agent = Agent(
        agent_type=AgentType.RUNNING,
        cl_name=name,
        project_file="/tmp/footprint.sase",
        status="DONE",
        start_time=None,
        response_path=f"/workspace/chats/{name}.md",
        project_display_name="SASE",
    )
    agent.presented_agent_name = name
    return agent


# ---------------------------------------------------------------------------
# Gate dialogs
# ---------------------------------------------------------------------------


async def test_plan_approval_key_records_one_gate_hit(
    hits: Hits, tmp_path: Path
) -> None:
    plan = tmp_path / "plan.md"
    plan.write_text("# Plan\n", encoding="utf-8")
    async with AcePage() as page:
        page.app.push_screen(PlanApprovalModal(str(plan), plan_content="# Plan\n"))
        await page.expect_modal("PlanApprovalModal")
        hits.clear()

        await page.press("j")
        await page.pause()

        assert hits == {("tui:gate.next_control", "key"): 1}


# ---------------------------------------------------------------------------
# Copy as
# ---------------------------------------------------------------------------


async def test_copy_as_picks_record_the_group_that_was_open(
    hits: Hits, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with AcePage(initial_tab="agents") as page:
        app = page.app
        monkeypatch.setattr(app, "_get_selected_agent", lambda: _agent("copied"))
        handled: list[str] = []
        original = app._handle_copy_key

        def handle(key: str) -> bool:
            handled.append(key)
            app._copy_mode_active = False
            app._restore_copy_footer()
            return True

        monkeypatch.setattr(app, "_handle_copy_key", handle)

        # ``s`` is the snapshot key in every copy group.
        await page.press("%")
        await page.expect_modal("CopyAsModal")
        hits.clear()
        await page.press("s")
        await page.expect_no_modal()
        await page.pause()
        assert handled == ["s"]
        assert hits == {("tui:copy.agents.snapshot", "mode"): 1}

        # Cancelling picks nothing.
        monkeypatch.setattr(app, "_handle_copy_key", original)
        await page.press("%")
        await page.expect_modal("CopyAsModal")
        hits.clear()
        await page.press("escape")
        await page.expect_no_modal()
        await page.pause()
        assert hits == {}


async def test_copy_key_reaching_the_app_does_not_count_the_pick_again(
    hits: Hits, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A snapshot pick waits for a refresh with copy mode still active."""
    async with AcePage(initial_tab="agents") as page:
        monkeypatch.setattr(page.app, "_handle_copy_key", lambda _key: True)
        page.app._copy_mode_active = True
        page.app.on_key(Key("s", "s"))
        assert hits == {}


def test_copy_pick_normalizes_its_group() -> None:
    recorder = TuiRecorder()
    recorder._footprint_record_copy_pick("artifacts_files", "path")
    recorder._footprint_record_copy_pick("artifacts_ref:plan", "title")
    recorder._footprint_record_copy_pick("patches", "cl_number")
    recorder._footprint_record_copy_pick("patches", "no_such_target")
    assert recorder.hits == [
        ("tui:copy.artifacts_other.path", "mode"),
        ("tui:copy.artifacts_plans.title", "mode"),
        ("tui:copy.patches.pr_number", "mode"),
    ]


# ---------------------------------------------------------------------------
# Fold mode
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tab", "expected"),
    [
        ("artifacts", "tui:fold.set_level_1"),
        ("agents", "tui:fold.agents.set_level_1"),
    ],
)
async def test_shared_fold_key_records_the_field_the_tab_uses(
    hits: Hits, tab: Any, expected: str
) -> None:
    async with AcePage(initial_tab=tab) as page:
        hits.clear()
        page.app._fold_mode_active = True
        page.app.on_key(Key("1", "1"))
        assert hits == {(expected, "mode"): 1}


async def test_fold_key_the_tab_ignores_records_nothing(hits: Hits) -> None:
    """``c`` cycles stitches on Artifacts and means nothing on Agents."""
    async with AcePage(initial_tab="agents") as page:
        hits.clear()
        page.app._fold_mode_active = True
        page.app.on_key(Key("c", "c"))
        assert hits == {}


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


async def test_command_line_keys_record_once_each(
    hits: Hits, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with AcePage() as page:
        screen = await open_seeded_panel(page, monkeypatch, ["bead list", "doctor"])

        async def press(key: str, action: str) -> None:
            hits.clear()
            await page.press(key)
            await page.pause()
            assert hits == {(f"tui:command_line.{action}", "key"): 1}, key

        await press("up", "history_prev")
        await press("down", "history_next")
        await press("ctrl+r", "history_search")
        await page.press("escape")
        await press("ctrl+d", "scroll_transcript_down")
        await press("ctrl+u", "scroll_transcript_up")
        await press("ctrl+t", "toggle_full_height")

        widget = to_normal(screen)
        await press("k", "block_prev")
        await press("g", "block_first")
        await press("j", "block_next")
        await press("G", "block_last")
        await press("o", "block_toggle_expand")
        await press("i", "block_focus_input")

        # Letters typed into the line are text, not panel keys.
        widget._enter_insert_mode()
        hits.clear()
        await page.press("j", "o", "backspace", "backspace")
        await page.pause()
        assert hits == {}

        await press("escape", "hide_panel")
        await page.expect_no_modal()


async def test_command_line_hop_to_palette_records_once(
    hits: Hits, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with AcePage() as page:
        await open_seeded_panel(page, monkeypatch, [])
        hits.clear()
        await page.press("semicolon")
        await page.expect_modal("CommandPaletteModal")
        assert hits == {("tui:command_line.hop_to_palette", "key"): 1}


# ---------------------------------------------------------------------------
# Textual's own actions
# ---------------------------------------------------------------------------


async def test_text_editing_and_focus_keys_record_nothing(hits: Hits) -> None:
    # Artifacts reserves Tab for its own use, so focus cycling runs on Agents.
    async with AcePage(initial_tab="agents") as page:
        hits.clear()
        assert await page.app.run_action("app.focus_next") is True
        assert hits == {}

        page.app.action_open_command_palette()
        await page.expect_modal("CommandPaletteModal")
        modal = page.app.screen
        assert isinstance(modal, CommandPaletteModal)
        assert isinstance(page.app.focused, Input)
        hits.clear()

        await page.press("a", "b", "left", "backspace", "delete")
        await page.pause()
        assert hits == {}


def test_framework_actions_are_skipped_but_configured_keys_are_kept() -> None:
    recorder = TuiRecorder()

    def record(owner: type, action: str) -> list[str]:
        recorder._footprint_record_action(owner.__new__(owner), action, ())
        return recorder.take()

    class _FilterInput(Input):
        """A sase subclass still inherits Textual's editing actions."""

        def action_delete_left(self) -> None: ...

    from sase.ace.tui.app import AceApp
    from sase.ace.tui.modals.statistics_pane import StatisticsPane

    assert record(_FilterInput, "delete_left") == []
    assert record(Button, "press") == []
    assert record(OptionList, "select") == []
    assert record(AceApp, "focus_next") == []
    assert record(PlanApprovalModal, "copy_text") == []
    # Textual defines these names too, but sase's keymap owns the keys.
    assert record(AceApp, "quit") == ["tui:app.quit"]
    assert record(StatisticsPane, "scroll_down") == ["tui:statistics.scroll_down"]


def test_action_prefix_selects_the_target() -> None:
    recorder = TuiRecorder()
    screen, widget = object(), object()
    recorder.screen = screen  # type: ignore[attr-defined]

    resolve = recorder._footprint_resolve_action
    assert resolve("app.focus_next", widget, None) == (recorder, "focus_next", ())
    assert resolve("screen.dismiss(1)", widget, None) == (screen, "dismiss", (1,))
    assert resolve("cancel", widget, None) == (widget, "cancel", ())
    assert resolve("cancel", None, None) == (recorder, "cancel", ())
    assert resolve(("", "jump", (2,)), widget, None) == (widget, "jump", (2,))
    assert resolve("here.jump", widget, {"here": screen}) == (screen, "jump", ())
    assert resolve("bad(", None, None) is not None
    assert resolve(None, None, None) is None


def test_skipped_action_still_consumes_the_mouse_flag() -> None:
    """A click that only moved focus must not mark the next key as a click."""
    recorder = TuiRecorder()
    from sase.ace.tui.app import AceApp

    recorder._footprint_mouse_flag = True
    recorder._footprint_record_action(Button.__new__(Button), "press", ())
    recorder._footprint_record_action(AceApp.__new__(AceApp), "zoom_panel", ())
    assert recorder.hits == [("tui:app.zoom_panel", "key")]


# ---------------------------------------------------------------------------
# Scopes are declared, never guessed
# ---------------------------------------------------------------------------


def test_dialogs_without_a_scope_fall_back_to_app() -> None:
    """``ProjectSelectModal`` is not the Projects pane, whatever its name."""
    recorder = TuiRecorder()
    modal = ProjectSelectModal.__new__(ProjectSelectModal)
    recorder._footprint_record_action(modal, "next_option", ())
    assert recorder.take() == ["tui:app.next_option"]


def test_scoped_key_note_needs_a_declared_scope() -> None:
    recorder = TuiRecorder()
    recorder._footprint_record_scoped_key(SimpleNamespace(), "jump_to_entry")
    assert recorder.hits == []
    # A node with no running app never breaks key handling.
    note_scoped_key(SimpleNamespace(), "jump_to_entry")


# ---------------------------------------------------------------------------
# Panes that handle configured keys before Textual checks bindings
# ---------------------------------------------------------------------------


def _pane_stub(
    owner: type, recorder: TuiRecorder, scope: str, **attributes: Any
) -> Any:
    """Build *owner* without mounting it, with its actions stubbed out."""

    def nothing(_self: object) -> None: ...

    actions = {
        name: nothing
        for name in dir(owner)
        if name.startswith("action_") and callable(getattr(owner, name))
    }
    stub_type = type(
        owner.__name__, (owner,), {**actions, "app": recorder, **attributes}
    )
    pane = stub_type.__new__(stub_type)
    pane.__dict__["_keymaps"] = getattr(bundled_registry(), scope)
    return pane


@pytest.mark.parametrize(
    "field", ["cycle_subtab", "cycle_subtab_reverse", "toggle_scope", "reload"]
)
def test_tools_pane_key_handler_records_its_configured_keys(field: str) -> None:
    recorder = TuiRecorder()
    pane = _pane_stub(ToolRunsPane, recorder, "tool_runs")
    pane.on_key(Key(getattr(bundled_registry().tool_runs, field), None))
    assert recorder.hits == [(f"tui:tool_runs.{field}", "key")]


def test_machines_pane_key_handler_records_the_filter_key() -> None:
    recorder = TuiRecorder()
    pane = _pane_stub(
        MachinesPane, recorder, "machines", _filter_has_focus=lambda _self: False
    )
    pane.on_key(Key(bundled_registry().machines.focus_filter, None))
    assert recorder.hits == [("tui:machines.focus_filter", "key")]


def test_memory_timeline_hidden_key_is_recorded() -> None:
    recorder = TuiRecorder()
    pane = _pane_stub(MemoryPane, recorder, "memory", parent=None, _lens="timeline")
    pane.on_key(Key("full_stop", "."))
    assert recorder.hits == [("tui:memory.history_toggle_hidden", "key")]


async def test_projects_pane_keys_record_once_each(
    hits: Hits, monkeypatch: pytest.MonkeyPatch
) -> None:
    patch_panes(monkeypatch)
    async with AcePage() as page:
        modal = ConfigCenterModal(initial_tab="projects")
        page.app.push_screen(modal)
        await page.expect_modal("ConfigCenterModal")
        await page.wait_for(lambda _s: bool(modal.query("#projects")))
        pane = modal.query_one("#projects", ProjectsPane)
        await page.wait_for(lambda _s: page.app.focused is not None)

        async def press(key: str, field: str) -> None:
            hits.clear()
            await page.press(key)
            await page.pause()
            assert hits == {(f"tui:projects.{field}", "key"): 1}, key

        # Typed into the filter, the bracket keys reach the pane's own handler.
        await focus_projects_filter(page)
        await press("right_square_bracket", "cycle_subtab")
        assert pane._active_subtab == "repos"

        repos = pane.query_one(RepoInventoryPane)
        repos.set_project_filter("alpha")
        repos.focus_default()
        await page.pause()
        await press("R", "reload")
        await press("escape", "clear_project_filter")
        await press("left_square_bracket", "cycle_subtab_reverse")
        await press("R", "reload")


# ---------------------------------------------------------------------------
# Enter on an Artifacts list
# ---------------------------------------------------------------------------


def _commits(pane: Any, event: Any) -> None:
    CommitsPane.on_commits_timeline_open_requested(pane, event)


@pytest.mark.parametrize(
    ("handler", "action"),
    [
        (ArtifactsBeadsPane._on_option_selected, "beads_view_selected"),
        (ArtifactsDocumentsPane._on_option_selected, "plans_view_selected"),
        (ArtifactsFilesPane._on_option_selected, "files_view_selected"),
        (_commits, "stitches_view_selected"),
    ],
)
def test_opening_a_list_entry_records_the_view_key(
    handler: Callable[[Any, Any], None], action: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A focused list consumes Enter, so ``run_action`` never sees the key."""
    recorder: Any = TuiRecorder()
    recorder.action_beads_view_selected = lambda: None
    recorder.action_files_view_selected = lambda: None
    recorder.push_screen = lambda _screen: None
    pane = SimpleNamespace(
        app=recorder,
        open_commit=lambda _index: None,
        selected_preview=lambda: SimpleNamespace(),
    )
    event = SimpleNamespace(stop=lambda: None, commit_index=0)
    monkeypatch.setattr(
        "sase.ace.tui.modals.preview_panel_modal.PreviewPanelModal",
        lambda payload: payload,
    )
    handler(pane, event)
    assert recorder.hits == [(f"tui:app.{action}", "key")]


# ---------------------------------------------------------------------------
# Clicks, buttons, and shared keys that run a command without its own key
# ---------------------------------------------------------------------------


def _event(**attributes: Any) -> Any:
    return SimpleNamespace(stop=lambda: None, **attributes)


def _app(**attributes: Any) -> Any:
    """Return the recorder posing as an app that has *attributes*."""
    recorder: Any = TuiRecorder()
    for name, value in attributes.items():
        setattr(recorder, name, value)
    return recorder


def _nothing(*_args: Any, **_kwargs: Any) -> None: ...


def _remote_agent(**attributes: Any) -> Agent:
    agent = _agent("remote")
    agent.fleet_origin_alias = "apollo"
    agent.fleet_origin_installation_id = "sase_inst_v1_" + "a" * 64
    agent.fleet_exact_locator = {"schema_version": 1}
    agent.fleet_capabilities = {"resource": ["attention.answer_question"]}
    for name, value in attributes.items():
        setattr(agent, name, value)
    return agent


_PENDING_QUESTION = {
    "kind": "question",
    "state": "pending",
    "request_key": {"request_id": "question-0001"},
}


def _filter_bar_click(pane: Any) -> Callable[[], TuiRecorder]:
    def drive() -> TuiRecorder:
        app = _app()
        pane.on_filter_bar_clicked(
            SimpleNamespace(app=app, show_filters=_nothing), _event()
        )
        return app

    return drive


def _info_row_query_click() -> TuiRecorder:
    app = _app(show_agents_filters=_nothing)
    AgentsFilterBarSessionMixin.on_agent_info_panel_filter_clicked(app, _event())
    return app


def _split_badge_click() -> TuiRecorder:
    app = _app(artifacts_split_mode="even")
    view: Any = SimpleNamespace(app=app)
    ArtifactsView._on_split_badge_clicked(view, _event())
    assert app.artifacts_split_mode != "even"
    return app


def _sidebar_chip_click(*, rail: bool = False, zoomed: bool = False) -> TuiRecorder:
    detail = SimpleNamespace(
        is_node_rail=rail, is_deck_zoomed=zoomed, toggle_node_panel=_nothing
    )
    app = _app(_deck_layout_detail=lambda: detail, _refresh_deck_footer=_nothing)
    AgentDeckLayoutActionsMixin.on_agent_info_panel_sidebar_chip_clicked(app, None)
    return app


def _tab_overflow_click(*, opens: bool = True) -> TuiRecorder:
    app = _app(_open_agents_tab_picker=lambda: opens)
    EventWidgetHandlersMixin.on_agent_tab_strip_picker_requested(app, _event())
    return app


def _show_new_project_press(*, pending: str | None = "alpha") -> TuiRecorder:
    recorder = TuiRecorder()
    pane = _pane_stub(
        ProjectsPane, recorder, "projects", _pending_show_project_key=pending
    )
    ProjectsPane._on_show_new_project_pressed(pane, _event())
    return recorder


def _time_strip_click(*, opens: bool = True) -> TuiRecorder:
    recorder = TuiRecorder()
    pane = _pane_stub(MemoryPane, recorder, "memory", _lens="notes")

    def open_timeline(_self: object) -> None:
        if opens:
            type(pane)._lens = "timeline"

    type(pane).action_history_timeline = open_timeline
    link: Any = SimpleNamespace(parent=pane)
    _TimeStripLink.on_click(link, _event())
    return recorder


def _capacity_chip_click(*, button: int = 1) -> TuiRecorder:
    app = _app(action_show_capacity_inspector=_nothing)
    chip: Any = SimpleNamespace(app=app)
    AgentLoadIndicator.on_click(chip, _event(button=button))
    return app


def _archive_shelf_open() -> TuiRecorder:
    app = _app(_activate_agents_archive_shelf=_nothing)
    shelf: Any = SimpleNamespace(app=app)
    AgentArchiveShelf._open_archive(shelf)
    return app


def _gate_panel(recorder: TuiRecorder, *, valid: bool) -> Any:
    return _pane_stub(
        GateInputPanel,
        recorder,
        "gate",
        _sections=[],
        _shows_note=False,
        _submit=lambda _self: valid,
    )


def _gate_form_submit(*, valid: bool = True) -> TuiRecorder:
    recorder = TuiRecorder()
    panel = _gate_panel(recorder, valid=valid)
    panel.on_typed_input_form_submitted(_event(control=None))
    return recorder


def _gate_button_press(
    *, button: str = "gate-input-submit", valid: bool = True
) -> TuiRecorder:
    recorder = TuiRecorder()
    panel = _gate_panel(recorder, valid=valid)
    panel.on_button_pressed(_event(button=SimpleNamespace(id=button)))
    return recorder


def _retry_key_on_remote_row() -> TuiRecorder:
    app = _app(
        _get_selected_agent=_remote_agent,
        action_retry_remote_agent=_nothing,
    )
    BaseWorkflowActionsMixin._retry_selected_agent(app)
    return app


def _chat_key_on_remote_row(*, has_content: bool = True) -> TuiRecorder:
    agent = _remote_agent()
    if has_content:
        agent.fleet_content = {"handles": [{"id": "ch1"}]}
        agent.fleet_row_revision = {"schema_version": 1, "revision": 1}
    app = _app(
        _marked_agents=set(),
        _get_selected_agent=lambda: agent,
        action_view_remote_agent_content=_nothing,
    )
    AgentPanelDetailMixin._open_agent_chat(app)
    return app


def _accept_key_on_remote_row(
    *, attention: dict[str, Any] | None = _PENDING_QUESTION
) -> TuiRecorder:
    app = _app(
        _refocus_existing_hint_bar=lambda: False,
        _agents=[_remote_agent(fleet_attention=attention)],
        current_idx=0,
        action_answer_remote_attention=_nothing,
    )
    ProposalRebaseMixin.action_accept_proposal(app)
    return app


def _enter_key_on_remote_row(
    *, attention: dict[str, Any] | None = _PENDING_QUESTION
) -> TuiRecorder:
    agent = _remote_agent(fleet_attention=attention)
    app = _app(
        _agent_enter_agent=lambda _identity: agent,
        _answer_remote_attention_for=_nothing,
    )
    target: Any = SimpleNamespace(kind="gate", source="remote_attention")
    AgentEnterActionMixin._run_agent_enter_target(app, target, agent_identity=())
    return app


@pytest.mark.parametrize(
    ("drive", "feature_id"),
    [
        (_filter_bar_click(ArtifactsBeadsPane), "app.beads_filters"),
        (_filter_bar_click(ArtifactsFilesPane), "app.files_filters"),
        (_filter_bar_click(ArtifactsPatchesPane), "app.patches_filters"),
        (_filter_bar_click(ArtifactsDocumentsPane), "app.plans_filters"),
        (_filter_bar_click(CommitsPane), "app.stitches_filters"),
        (_filter_bar_click(ArtifactsAgentsPane), "app.edit_query"),
        (_info_row_query_click, "app.agents_filters"),
        (_split_badge_click, "app.cycle_artifacts_split"),
        (lambda: _sidebar_chip_click(rail=True), "app.toggle_node_panel"),
        (lambda: _sidebar_chip_click(zoomed=True), "app.toggle_node_panel"),
        (_tab_overflow_click, "app.pick_agents_tab"),
        (_show_new_project_press, "projects.show_new_project"),
        (_time_strip_click, "memory.history_timeline"),
        (_capacity_chip_click, "leader.capacity_inspector"),
        (_archive_shelf_open, "agents.open_archive"),
        (_gate_form_submit, "gate.submit_branch"),
        (_gate_button_press, "gate.submit_branch"),
        (_retry_key_on_remote_row, "app.retry_remote_agent"),
        (_chat_key_on_remote_row, "app.view_remote_agent_content"),
        (_accept_key_on_remote_row, "app.answer_remote_attention"),
        (_enter_key_on_remote_row, "app.answer_remote_attention"),
    ],
)
def test_handler_records_the_command_it_runs(
    drive: Callable[[], TuiRecorder], feature_id: str
) -> None:
    """These handlers call a command directly, so ``run_action`` misses it."""
    assert drive().hits == [(f"tui:{feature_id}", "key")]


@pytest.mark.parametrize(
    "drive",
    [
        _sidebar_chip_click,
        lambda: _tab_overflow_click(opens=False),
        lambda: _show_new_project_press(pending=None),
        lambda: _time_strip_click(opens=False),
        lambda: _capacity_chip_click(button=3),
        lambda: _gate_form_submit(valid=False),
        lambda: _gate_button_press(valid=False),
        lambda: _gate_button_press(button="gate-input-cancel"),
        lambda: _chat_key_on_remote_row(has_content=False),
        lambda: _accept_key_on_remote_row(attention=None),
        lambda: _enter_key_on_remote_row(attention=None),
    ],
)
def test_handler_that_does_nothing_records_nothing(
    drive: Callable[[], TuiRecorder],
) -> None:
    assert drive().hits == []


@pytest.mark.parametrize(
    "activate",
    [
        archive_nav.archive_activate_pulse,
        # Enter while the pulse has focus still arrives as a list activation.
        lambda owner: archive_nav.archive_activate_key(owner, "row"),
    ],
)
@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (ARCHIVE_STATUS_RETURNED, ["tui:agents.back_to_inbox"]),
        (ARCHIVE_STATUS_ALREADY_INBOX, []),
    ],
)
def test_inbox_pulse_records_only_a_real_return(
    activate: Callable[[Any], None],
    status: str,
    expected: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, value in {
        "archive_detail_owns_panel": True,
        "column_archive": SimpleNamespace(focused_section=ARCHIVE_SECTION_PULSE),
        "close_agents_archive_view": SimpleNamespace(status=status),
    }.items():
        monkeypatch.setattr(archive_nav, name, lambda _owner, value=value: value)
    recorder = TuiRecorder()
    activate(recorder)
    assert recorder.take() == expected


@pytest.mark.parametrize(
    ("matching", "expected"), [(2, ["tui:agents.open_archive"]), (0, [])]
)
def test_enter_on_a_filter_with_no_rows_records_the_archive_it_opens(
    matching: int, expected: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    shelf = SimpleNamespace(query="gone", status="ready", matching=matching)
    monkeypatch.setattr(archive_shelf, "archive_shelf_snapshot", lambda _owner: shelf)
    monkeypatch.setattr(archive_shelf, "activate_archive_shelf", _nothing)
    app = _app(
        _get_selected_agent=lambda: None,
        _agent_search_query="gone",
        _active_tab_empty_state=lambda: SimpleNamespace(kind="query_hides"),
    )
    AgentEnterActionMixin.action_act_on_agent(app)
    assert app.take() == expected


@pytest.mark.parametrize(
    ("key", "action"),
    [("ctrl+j", "artifacts_load_more"), ("ctrl+k", "artifacts_unload")],
)
async def test_paging_key_inside_a_filter_is_recorded(key: str, action: str) -> None:
    ran: list[str] = []
    app = _app(**{f"action_{action}": lambda: ran.append(action)})
    bar = SimpleNamespace(FORWARD_ARTIFACTS_PAGING=True)
    editor: Any = SimpleNamespace(app=app, query_ancestor=lambda _type: bar)
    await FilterBarInput._on_key(editor, Key(key, None))
    assert ran == [action]
    assert app.hits == [(f"tui:app.{action}", "key")]


@pytest.mark.parametrize("archive", [False, True])
@pytest.mark.parametrize(
    ("slot", "expected"), [("3", ["tui:saved_query.3"]), (None, [])]
)
def test_saved_query_picker_records_only_a_picked_slot(
    archive: bool, slot: str | None, expected: list[str]
) -> None:
    """Both pickers, the Archive's and the Artifacts pane's, share one seam."""

    class _Picker(PatchQueryMixin, TuiRecorder):
        canonical_query_string = ""

        def push_screen(self, _modal: Any, callback: Any) -> None:  # type: ignore[override]
            callback(slot)

        def _agents_history_canonical(self, source: str) -> str:
            return source

        def _load_saved_query(self, slot: str) -> None:
            loaded.append(slot)

    loaded: list[str] = []
    picker: Any = _Picker()
    picker._saved_queries = {"agents-live": {}, "patches": {}}
    picker.current_tab = "agents" if archive else "artifacts"
    picker._agents_archive_view = (
        SimpleNamespace(
            active_view="archive", archive=SimpleNamespace(committed_query="")
        )
        if archive
        else None
    )
    picker.action_open_saved_query_picker()
    assert loaded == ([] if slot is None else [slot])
    assert picker.take() == expected


async def test_filter_bar_click_and_paging_key_record_once_each(hits: Hits) -> None:
    async with AcePage(initial_tab="patches") as page:
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        pane = page.query_one_widget("#artifacts-patches-pane", ArtifactsPatchesPane)
        hits.clear()

        await page.click("#patch-filter-bar")
        await page.pause()
        assert pane._patch_filter_session_open
        assert hits == {("tui:app.patches_filters", "mouse"): 1}

        hits.clear()
        await page.press("ctrl+j")
        await page.pause()
        assert hits == {("tui:app.artifacts_load_more", "key"): 1}


async def test_saved_query_pick_records_its_slot(hits: Hits) -> None:
    async with AcePage(query='"feature"') as page:
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        page.app._saved_queries = {
            "patches": {"3": QueryRecord(source='"three"', canonical='"three"')}
        }

        await page.press("asterisk")
        await page.expect_modal("SavedQueryPickerModal")
        hits.clear()
        await page.press("escape")
        await page.expect_no_modal()
        assert not any(hit.startswith("tui:saved_query.") for hit, _via in hits)

        await page.press("asterisk")
        await page.expect_modal("SavedQueryPickerModal")
        hits.clear()
        await page.press("enter")
        await page.expect_no_modal()
        await page.pause()
        assert page.app.canonical_query_string == '"three"'
        assert hits == {("tui:saved_query.3", "key"): 1}


# ---------------------------------------------------------------------------
# Pickers that run a command the palette also lists
# ---------------------------------------------------------------------------


async def test_panel_layout_pick_records_the_palette_command(hits: Hits) -> None:
    async with AcePage(initial_tab="agents") as page:
        await page.press("o")
        await page.expect_modal("AgentGroupingModal")
        hits.clear()
        await page.press("o")
        await page.expect_no_modal()
        await page.pause()
        assert hits == {("tui:agents.toggle_panel_grouping", "key"): 1}


def test_app_is_the_default_scope_only_for_the_app() -> None:
    """Plain Textual apps and widgets never inherit a scope by accident."""
    assert getattr(App, "FOOTPRINT_SCOPE", None) is None
    assert getattr(ProjectSelectModal, "FOOTPRINT_SCOPE", None) is None
