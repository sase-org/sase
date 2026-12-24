"""Tests for deferred detail rendering on full agents list refresh."""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace

from sase.ace.tui.actions.agents._display import AgentDisplayMixin
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.util.debounce import DetailPanelDebouncer


@dataclass
class _Timer:
    stopped: bool = False

    def stop(self) -> None:
        self.stopped = True


class _ListWidget:
    def __init__(self, wid: str = "agent-list-panel") -> None:
        self.highlighted = None
        self.id = wid
        self._classes: set[str] = set()

    def update_list(self, *args, **kwargs) -> None:  # type: ignore[no-untyped-def]
        return

    def update_highlight(self, *args, **kwargs) -> None:  # type: ignore[no-untyped-def]
        return

    def add_class(self, name: str) -> None:
        self._classes.add(name)

    def remove_class(self, name: str) -> None:
        self._classes.discard(name)

    def focus(self) -> None:
        return


class _DetailWidget:
    llm_calls_detail_level = 0

    def update_display(self, *args, **kwargs) -> None:  # type: ignore[no-untyped-def]
        return

    def show_empty(self) -> None:
        return

    def is_file_visible(self) -> bool:
        return False

    def is_llm_calls_visible(self) -> bool:
        return False


class _FooterWidget:
    def __init__(self) -> None:
        self.leader_binding_calls: list[dict[str, object]] = []
        self.agent_binding_calls: list[dict[str, object]] = []
        self.fold_hint_binding_calls: list[dict[str, object]] = []

    def update_agent_bindings(self, *args, **kwargs) -> None:  # type: ignore[no-untyped-def]
        self.agent_binding_calls.append(dict(kwargs))

    def update_leader_bindings(self, **kwargs: object) -> None:
        self.leader_binding_calls.append(dict(kwargs))

    def update_fold_hint_bindings(self, **kwargs: object) -> None:
        self.fold_hint_binding_calls.append(dict(kwargs))


class _Container:
    def __init__(self, children: list[_ListWidget]) -> None:
        self.children = list(children)

    def mount(self, widget: _ListWidget) -> None:
        self.children.append(widget)

    def remove(self) -> None:
        return


class _QueryResult:
    def __init__(self, items: list[_ListWidget]) -> None:
        self._items = items

    def results(self, _type=None):  # type: ignore[no-untyped-def]
        return iter(self._items)


class _FakeApp(AgentDisplayMixin):
    def __init__(self) -> None:
        agent = Agent(
            agent_type=AgentType.RUNNING,
            cl_name="test",
            project_file="/tmp/test.sase",
            status="RUNNING",
            start_time=None,
            workflow="crs",
        )
        self._agents = self._agents_with_children = [agent]
        self._fold_counts = {}
        self._agent_search_query = ""
        self._agent_detail_debouncer = DetailPanelDebouncer(self)  # type: ignore[arg-type]
        self.current_idx = 0
        self.current_attempt_number = None
        self.refresh_interval = 10
        self.current_tab = "agents"
        self._marked_agents = set()
        self._entry_jump_mode_active = False
        self._entry_jump_index_to_hint = {}
        self._countdown_remaining = 0
        from sase.ace.tui.models.agent_group_fold import AgentGroupFoldRegistry
        from sase.ace.tui.models.agent_panels import AgentPanelGroup

        self._group_fold_registry = AgentGroupFoldRegistry()
        self._current_group_key = None
        self._panel_group = AgentPanelGroup.from_agents(self._agents)
        self._pending_callback = None
        self.unread_completed_available = False
        self.bulk_read_undo_available = False
        self.stopped_available = False

        list_widget = _ListWidget()
        footer_widget = _FooterWidget()
        self._container = _Container([list_widget])
        self._widgets = {
            "#agent-list-panel": list_widget,
            "#agent-list-container": self._container,
            "#agent-detail-panel": _DetailWidget(),
            "#keybinding-footer": footer_widget,
        }
        self.detail_calls = 0
        self.footer_widget = footer_widget

    def query_one(self, selector: str, _type=None):  # type: ignore[no-untyped-def]
        return self._widgets[selector]

    def query(self, selector: str):  # type: ignore[no-untyped-def]
        return _QueryResult(self._container.children)

    def set_timer(self, _delay: float, callback):  # type: ignore[no-untyped-def]
        self._pending_callback = callback
        return _Timer()

    def _prune_stale_marked_agents(self) -> None:
        return

    def _update_agents_info_panel(self) -> None:
        return

    def _get_selected_agent(self):  # type: ignore[no-untyped-def]
        return self._agents[0]

    def _resolve_agent_cl_name(self, _agent: Agent) -> str | None:
        return "test"

    def _has_unread_completed_agent(self) -> bool:
        return self.unread_completed_available

    def _has_bulk_read_undo_available(self) -> bool:
        return self.bulk_read_undo_available

    def _has_stopped_agent(self) -> bool:
        return self.stopped_available

    def _apply_agent_detail_update(self, agent_detail, footer_widget) -> None:  # type: ignore[no-untyped-def]
        del agent_detail, footer_widget
        self.detail_calls += 1


def test_refresh_list_with_defer_detail_schedules_timer() -> None:
    app = _FakeApp()

    app._refresh_agents_display(list_changed=True, defer_detail=True)

    assert app.detail_calls == 0
    assert app._agent_detail_debouncer.is_pending
    assert app._pending_callback is not None


def test_refresh_list_without_defer_updates_detail_immediately() -> None:
    app = _FakeApp()

    app._refresh_agents_display(list_changed=True, defer_detail=False)

    assert app.detail_calls == 1
    assert app._pending_callback is None


def test_leader_footer_refresh_omits_retired_notification_binding() -> None:
    app = _FakeApp()
    app._leader_mode_active = True
    app._agents[0].status = "PLAN"

    app._apply_agent_footer_update(
        _DetailWidget(), app.footer_widget, app._get_selected_agent()
    )

    assert app.footer_widget.leader_binding_calls[-1]["current_tab"] == "agents"
    assert "has_notification" not in app.footer_widget.leader_binding_calls[-1]


def test_leader_footer_refresh_still_omits_notification_for_running() -> None:
    app = _FakeApp()
    app._leader_mode_active = True
    app._agents[0].status = "RUNNING"

    app._apply_agent_footer_update(
        _DetailWidget(), app.footer_widget, app._get_selected_agent()
    )

    assert "has_notification" not in app.footer_widget.leader_binding_calls[-1]


def test_leader_footer_refresh_keeps_unread_and_stopped_flags() -> None:
    app = _FakeApp()
    app._leader_mode_active = True
    app.unread_completed_available = True
    app.stopped_available = True

    app._apply_agent_footer_update(
        _DetailWidget(), app.footer_widget, app._get_selected_agent()
    )

    call = app.footer_widget.leader_binding_calls[-1]
    assert call["has_unread_completed_agent"] is True
    assert call["has_stopped_agent"] is True


def test_footer_refresh_uses_navigation_and_collapse_resolver_capabilities() -> None:
    app = _FakeApp()
    clan_resolver_calls = 0
    group_clan_target = SimpleNamespace(fold_keys=("group-clan",))

    app._resolve_agent_left_navigation_target = lambda: SimpleNamespace(  # type: ignore[attr-defined]
        kind="session"
    )
    app._resolve_sase_agent_collapse_target = lambda: SimpleNamespace(  # type: ignore[attr-defined]
        fold_keys=("lane",)
    )

    def resolve_clan() -> object:
        nonlocal clan_resolver_calls
        clan_resolver_calls += 1
        return group_clan_target

    app._resolve_agent_clan_collapse_target = resolve_clan  # type: ignore[attr-defined]
    app._narrow_agent_clan_collapse_target_to_selection = (  # type: ignore[attr-defined]
        lambda target: target
    )
    app._resolve_agent_structural_collapse_target = lambda: SimpleNamespace(  # type: ignore[attr-defined]
        kind="clan"
    )
    app._resolve_group_collapse_target = lambda: ("proj", "demo")  # type: ignore[attr-defined]

    app._apply_agent_footer_update(
        _DetailWidget(), app.footer_widget, app._get_selected_agent()
    )

    call = app.footer_widget.agent_binding_calls[-1]
    assert call["left_navigation_kind"] == "session"
    assert call["lane_collapse_available"] is True
    assert call["clan_collapse_available"] is False
    assert call["selected_clan_collapse_available"] is False
    assert call["structural_collapse_kind"] is None
    assert call["group_collapse_available"] is False
    assert clan_resolver_calls == 0

    app._resolve_agent_structural_collapse_target = lambda: SimpleNamespace(  # type: ignore[attr-defined]
        kind="session"
    )
    app._apply_agent_footer_update(
        _DetailWidget(), app.footer_widget, app._get_selected_agent()
    )

    call = app.footer_widget.agent_binding_calls[-1]
    assert call["lane_collapse_available"] is False
    assert call["clan_collapse_available"] is False
    assert call["selected_clan_collapse_available"] is False
    assert call["structural_collapse_kind"] == "session"
    assert call["group_collapse_available"] is False
    assert clan_resolver_calls == 0

    app._resolve_agent_structural_collapse_target = lambda: SimpleNamespace(  # type: ignore[attr-defined]
        kind="clan"
    )

    app._resolve_sase_agent_collapse_target = lambda: None  # type: ignore[attr-defined]
    app._apply_agent_footer_update(
        _DetailWidget(), app.footer_widget, app._get_selected_agent()
    )

    call = app.footer_widget.agent_binding_calls[-1]
    assert call["lane_collapse_available"] is False
    assert call["clan_collapse_available"] is True
    assert call["selected_clan_collapse_available"] is True
    assert call["structural_collapse_kind"] is None
    assert call["group_collapse_available"] is False
    assert clan_resolver_calls == 1

    app._resolve_agent_clan_collapse_target = lambda: None  # type: ignore[attr-defined]
    app._apply_agent_footer_update(
        _DetailWidget(), app.footer_widget, app._get_selected_agent()
    )

    call = app.footer_widget.agent_binding_calls[-1]
    assert call["lane_collapse_available"] is False
    assert call["clan_collapse_available"] is False
    assert call["selected_clan_collapse_available"] is False
    assert call["structural_collapse_kind"] == "clan"
    assert call["group_collapse_available"] is False


def test_footer_refresh_uses_panel_fold_sweep_probe_during_whole_panel_focus() -> None:
    app = _FakeApp()
    app._resolve_focused_panel = lambda: SimpleNamespace(  # type: ignore[attr-defined]
        panel_key=None,
        collapsed=False,
    )
    app._resolve_sase_agent_collapse_target = lambda: (_ for _ in ()).throw(  # type: ignore[attr-defined]
        AssertionError("row resolver used during whole-panel focus")
    )
    app._resolve_agent_structural_collapse_target = lambda: (  # type: ignore[attr-defined]
        _ for _ in ()
    ).throw(AssertionError("row structural resolver used during whole-panel focus"))
    app._panel_has_collapsible_folds = lambda _panel_key: True  # type: ignore[attr-defined]
    app._panel_fold_sweep_restore_available = lambda _panel_key: (  # type: ignore[attr-defined]
        _ for _ in ()
    ).throw(AssertionError("restore probe used while a sweep is still available"))

    app._apply_agent_footer_update(_DetailWidget(), app.footer_widget, None)

    call = app.footer_widget.agent_binding_calls[-1]
    assert call["panel_fold_sweep_available"] is True
    assert call["panel_fold_restore_armed"] is False
    assert call["lane_collapse_available"] is False
    assert call["clan_collapse_available"] is False
    assert call["selected_clan_collapse_available"] is False
    assert call["structural_collapse_kind"] is None
    assert call["group_collapse_available"] is False

    app._panel_has_collapsible_folds = lambda _panel_key: False  # type: ignore[attr-defined]
    app._panel_fold_sweep_restore_available = lambda _panel_key: True  # type: ignore[attr-defined]
    app._apply_agent_footer_update(_DetailWidget(), app.footer_widget, None)

    call = app.footer_widget.agent_binding_calls[-1]
    assert call["panel_fold_sweep_available"] is False
    assert call["panel_fold_restore_armed"] is True


def test_footer_all_panel_fold_sweep_probe_across_eligible_panels() -> None:
    from sase.ace.tui.models.agent_panels import AgentPanelGroup

    app = _FakeApp()
    app._panel_group = AgentPanelGroup.from_panel_keys(
        [None, "alpha"], focused_key=None
    )
    app._panel_has_collapsible_folds = lambda _panel_key: True  # type: ignore[attr-defined]
    app._panel_fold_sweep_restore_available = lambda _panel_key: (  # type: ignore[attr-defined]
        _ for _ in ()
    ).throw(AssertionError("restore probe used while a sweep is still available"))

    app._apply_agent_footer_update(_DetailWidget(), app.footer_widget, None)

    call = app.footer_widget.agent_binding_calls[-1]
    assert call["all_panel_fold_sweep_available"] is True
    assert call["all_panel_fold_restore_armed"] is False

    app._panel_has_collapsible_folds = lambda _panel_key: False  # type: ignore[attr-defined]
    app._panel_fold_sweep_restore_available = lambda _panel_key: True  # type: ignore[attr-defined]
    app._apply_agent_footer_update(_DetailWidget(), app.footer_widget, None)

    call = app.footer_widget.agent_binding_calls[-1]
    assert call["all_panel_fold_sweep_available"] is False
    assert call["all_panel_fold_restore_armed"] is True

    # Fewer than two eligible panels: no all-panel chip even if collapsible.
    app._panel_group = AgentPanelGroup.from_panel_keys([None], focused_key=None)
    app._panel_has_collapsible_folds = lambda _panel_key: True  # type: ignore[attr-defined]
    app._apply_agent_footer_update(_DetailWidget(), app.footer_widget, None)

    call = app.footer_widget.agent_binding_calls[-1]
    assert call["all_panel_fold_sweep_available"] is False
    assert call["all_panel_fold_restore_armed"] is False


def test_footer_refresh_includes_running_member_jump_availability() -> None:
    from datetime import datetime

    from sase.ace.tui.actions.agents._folding_clans import _MemberJumpTarget
    from sase.ace.tui.models.agent import Agent, AgentType

    app = _FakeApp()
    running = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="research.one",
        project_file="/tmp/test.sase",
        status="RUNNING",
        start_time=datetime(2026, 7, 17, 10, 0, 0),
        raw_suffix="one",
        agent_name="research.one",
        agent_clan="research",
        agent_clan_generation="20260717100000",
    )
    app._resolve_member_jump_target = lambda: _MemberJumpTarget(  # type: ignore[attr-defined]
        row=running, label="running member"
    )

    app._apply_agent_footer_update(
        _DetailWidget(), app.footer_widget, app._get_selected_agent()
    )
    member_call = app.footer_widget.agent_binding_calls[-1]
    assert member_call["member_jump_label"] == "running member"

    monitor = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="research.one--mon",
        project_file="/tmp/test.sase",
        status="MONITORING",
        start_time=datetime(2026, 7, 17, 10, 1, 0),
        raw_suffix="one-mon",
        agent_name="research.one--mon",
        agent_session="research.one",
        agent_session_role="monitor",
        role_suffix="--mon",
        monitor_id="m-one",
        monitor_state="running",
    )
    app._resolve_member_jump_target = lambda: _MemberJumpTarget(  # type: ignore[attr-defined]
        row=monitor, label="running monitor"
    )
    app._apply_agent_footer_update(
        _DetailWidget(), app.footer_widget, app._get_selected_agent()
    )
    monitor_call = app.footer_widget.agent_binding_calls[-1]
    assert monitor_call["member_jump_label"] == "running monitor"

    failed = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="research.two",
        project_file="/tmp/test.sase",
        status="FAILED",
        start_time=datetime(2026, 7, 17, 10, 2, 0),
        raw_suffix="two",
        agent_name="research.two",
    )
    for label in ("failed member", "failed turn"):
        app._resolve_member_jump_target = lambda _label=label: _MemberJumpTarget(  # type: ignore[attr-defined]
            row=failed, label=_label
        )
        app._apply_agent_footer_update(
            _DetailWidget(), app.footer_widget, app._get_selected_agent()
        )
        assert app.footer_widget.agent_binding_calls[-1]["member_jump_label"] == label

    app._resolve_member_jump_target = lambda: None  # type: ignore[attr-defined]
    app._apply_agent_footer_update(
        _DetailWidget(), app.footer_widget, app._get_selected_agent()
    )
    assert app.footer_widget.agent_binding_calls[-1]["member_jump_label"] is None

    app._resolve_member_jump_target = lambda: _MemberJumpTarget(  # type: ignore[attr-defined]
        row=running, label="running member"
    )
    app._resolve_focused_panel = lambda: SimpleNamespace(  # type: ignore[attr-defined]
        panel_key=None, collapsed=False
    )
    app._apply_agent_footer_update(
        _DetailWidget(), app.footer_widget, app._get_selected_agent()
    )
    assert app.footer_widget.agent_binding_calls[-1]["member_jump_label"] is None


def test_fold_hint_footer_survives_incidental_agent_footer_refresh() -> None:
    app = _FakeApp()
    app._panel_fold_hint_mode_active = True
    app._panel_fold_hint_intent = "collapse"
    app._panel_fold_hint_scope = "all"

    app._apply_agent_footer_update(
        _DetailWidget(), app.footer_widget, app._get_selected_agent()
    )

    assert app.footer_widget.fold_hint_binding_calls[-1] == {
        "collapse_only": True,
        "all_tribes": True,
    }
    assert app.footer_widget.agent_binding_calls == []
    assert app.footer_widget.leader_binding_calls == []
