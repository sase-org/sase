"""Direct click and handler command seam coverage."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from types import SimpleNamespace
from typing import Any

import pytest
from textual.app import App
from textual.events import Key
from textual.geometry import Offset

from sase.ace.query_record import QueryRecord
from sase.ace.testing import AcePage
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
from sase.ace.tui.modals.gate_input_panel import GateInputPanel
from sase.ace.tui.modals.memory_pane import MemoryPane, _TimeStripLink
from sase.ace.tui.modals.project_select_modal import ProjectSelectModal
from sase.ace.tui.modals.projects_pane import ProjectsPane
from sase.ace.tui.models.agent import Agent
from sase.ace.tui.models.agent_archive_view import (
    ARCHIVE_SECTION_PULSE,
    ARCHIVE_STATUS_ALREADY_INBOX,
    ARCHIVE_STATUS_RETURNED,
)
from sase.ace.tui.widgets.agent_archive_shelf import AgentArchiveShelf
from sase.ace.tui.widgets.agent_info_panel import AgentInfoPanel
from sase.ace.tui.widgets.agent_load_indicator import AgentLoadIndicator
from sase.ace.tui.widgets.artifacts.agents_pane import ArtifactsAgentsPane
from sase.ace.tui.widgets.artifacts.beads_pane import ArtifactsBeadsPane
from sase.ace.tui.widgets.artifacts.commits_pane import CommitsPane
from sase.ace.tui.widgets.artifacts.files_pane import ArtifactsFilesPane
from sase.ace.tui.widgets.artifacts.patches_pane import ArtifactsPatchesPane
from sase.ace.tui.widgets.artifacts.plans_pane import ArtifactsDocumentsPane
from sase.ace.tui.widgets.artifacts.view import ArtifactsView
from sase.ace.tui.widgets.filter_bar import FilterBarInput
from tests.footprint._tui_recorder import TuiRecorder
from tests.footprint._tui_key_seams_support import Hits, agent, pane_stub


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
    remote = agent("remote")
    remote.fleet_origin_alias = "apollo"
    remote.fleet_origin_installation_id = "sase_inst_v1_" + "a" * 64
    remote.fleet_exact_locator = {"schema_version": 1}
    remote.fleet_capabilities = {"resource": ["attention.answer_question"]}
    for name, value in attributes.items():
        setattr(remote, name, value)
    return remote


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
    pane = pane_stub(
        ProjectsPane, recorder, "projects", _pending_show_project_key=pending
    )
    ProjectsPane._on_show_new_project_pressed(pane, _event())
    return recorder


def _time_strip_click(*, opens: bool = True) -> TuiRecorder:
    recorder = TuiRecorder()
    pane = pane_stub(MemoryPane, recorder, "memory", _lens="notes")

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


def _queued_count_click(*, button: int = 1) -> TuiRecorder:
    app = _app(action_show_capacity_inspector=lambda **_kwargs: None)
    event = _event(button=button, get_content_offset=lambda _widget: Offset(3, 0))
    panel: Any = SimpleNamespace(
        app=app, _queued_click_span=(3, 4), _sidebar_chip_click_span=None
    )
    panel._search_query_click_span = None
    panel._queued_segment_hit = partial(AgentInfoPanel._queued_segment_hit, panel)
    AgentInfoPanel.on_click(panel, event)
    return app


def _archive_shelf_open() -> TuiRecorder:
    app = _app(_activate_agents_archive_shelf=_nothing)
    shelf: Any = SimpleNamespace(app=app)
    AgentArchiveShelf._open_archive(shelf)
    return app


def _gate_panel(recorder: TuiRecorder, *, valid: bool) -> Any:
    return pane_stub(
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
        (_queued_count_click, "leader.capacity_inspector"),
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
        lambda: _queued_count_click(button=3),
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
