"""Phase-5 two-phase detail update + generation token tests.

The debounced agent-list refresh should update the detail prompt header
immediately (cheap, no workers) and defer file/LLM Calls/diff worker
spawns until the j/k burst settles.  Each ``update_display`` /
``update_display_immediate`` / ``update_display_with_hints`` call bumps the
monotonic generation token so debounced workers can drop stale results.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sase.ace.tui.actions.agents._display import AgentDisplayMixin
from sase.ace.tui.actions.agents._display_detail_render import AgentDetailRenderMixin
from sase.ace.tui.actions.agents._display_helpers import panel_widget_id_for_key
from sase.ace.tui.actions.agents._selection import AgentSelectionMixin
from sase.ace.tui.models._agent_tree import project_clan_tree
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.util.debounce import DetailPanelDebouncer
from sase.ace.tui.util.nav_gate import NavigationGate
from sase.ace.tui.widgets.agent_detail import AgentDetail
from sase.ace.tui.widgets._agent_detail_deck_source import agent_document_subject
from sase.ace.tui.widgets.decks.main_document import MainDeckDocument
from sase.ace.tui.widgets.prompt_panel._agent_display_state import AgentHintRender


@dataclass
class _Timer:
    stopped: bool = False

    def stop(self) -> None:
        self.stopped = True


class _ListWidget:
    def __init__(self, wid: str = "agent-list-panel") -> None:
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

    def clear_highlight(self) -> None:
        return


class _FakeAgentDetail:
    """Stand-in for ``AgentDetail`` that records both phases."""

    def __init__(self) -> None:
        self.immediate_calls: list[tuple[str | None, int | None]] = []
        self.full_calls: list[tuple[str | None, int | None]] = []
        self._agent_detail_generation: int = 0
        self.llm_calls_detail_level = 0
        self.tribe_calls: list[tuple[object, bool]] = []

    def update_display(
        self,
        agent: Agent,
        *,
        stale_threshold_seconds: int = 10,
        attempt_number: int | None = None,
    ) -> None:
        self._agent_detail_generation += 1
        self.full_calls.append((agent.cl_name, attempt_number))

    def update_display_immediate(
        self, agent: Agent, attempt_number: int | None = None
    ) -> None:
        self._agent_detail_generation += 1
        self.immediate_calls.append((agent.cl_name, attempt_number))

    def show_empty(self) -> None:
        return

    def show_tribe_summary(self, snapshot: object, *, cheap: bool = False) -> None:
        self._agent_detail_generation += 1
        self.tribe_calls.append((snapshot, cheap))

    def is_file_visible(self) -> bool:
        return False

    def is_llm_calls_visible(self) -> bool:
        return False


class _FooterWidget:
    def update_agent_bindings(self, *args, **kwargs) -> None:  # type: ignore[no-untyped-def]
        return


class _GenerationPromptPanel:
    def __init__(self, detail: AgentDetail) -> None:
        self.detail = detail
        self.attempt_view_mode = ""
        self.attempt_pinned_number: int | None = None
        self.render_context: dict[str, Any] = {}
        self.hint_render_generations: list[int] = []
        self.header_agents: list[Agent] = []
        self.enriched_agents: list[Agent] = []
        self._agent_hint_mode_rendered = False

    def set_agent_detail_render_context(self, **context: Any) -> None:
        self.render_context = context

    def update_display(self, _agent: Agent) -> None:
        return

    def update_display_with_hints(self, _agent: Agent) -> AgentHintRender:
        self.hint_render_generations.append(self.detail._agent_detail_generation)
        return AgentHintRender(file_hints={}, tool_call_reports={})

    def update_header_only(self, agent: Agent) -> None:
        self.header_agents.append(agent)

    def _start_agent_detail_header_enrichment_from_context(self, agent: Agent) -> None:
        self.enriched_agents.append(agent)


def _detail_with_generation_context() -> tuple[AgentDetail, _GenerationPromptPanel]:
    detail = AgentDetail.__new__(AgentDetail)
    detail._current_agent = None
    detail._current_tribe_identity = None
    detail._tribe_document_complete = False
    detail._current_attempt_number = None
    detail._attempt_view_mode = "merged"
    detail._agent_detail_generation = 7
    detail._main_deck_document = MainDeckDocument()
    detail._clear_archive_placeholder = lambda: None  # type: ignore[method-assign]
    detail._sync_header_visibility = lambda: None  # type: ignore[method-assign]
    detail.published_identities = []
    detail._publish_metadata_identity_change = (  # type: ignore[method-assign]
        lambda previous: (
            detail.published_identities.append(detail.metadata_identity)
            if previous != detail.metadata_identity
            else None
        )
    )
    prompt_panel = _GenerationPromptPanel(detail)

    def query_one(selector: str, _type: object | None = None) -> object:
        if selector == "#agent-prompt-panel":
            return prompt_panel
        raise AssertionError(f"unexpected selector: {selector}")

    detail.query_one = query_one  # type: ignore[method-assign]
    return detail, prompt_panel


class _Container:
    def __init__(self, children: list[_ListWidget]) -> None:
        self.children = list(children)


class _QueryResult:
    def __init__(self, items: list[_ListWidget]) -> None:
        self._items = items

    def results(self, _type=None):  # type: ignore[no-untyped-def]
        return iter(self._items)


def _make_agent(cl_name: str) -> Agent:
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name=cl_name,
        project_file="/tmp/test.sase",
        status="RUNNING",
        start_time=None,
        workflow="crs",
    )


class _FakeApp(AgentDisplayMixin):
    def __init__(self, *, agents: list[Agent]) -> None:
        self._agents = agents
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

        list_widget = _ListWidget()
        self._container = _Container([list_widget])
        self.detail_widget = _FakeAgentDetail()
        self._widgets = {
            "#agent-list-panel": list_widget,
            "#agent-list-container": self._container,
            "#agent-detail-panel": self.detail_widget,
            "#keybinding-footer": _FooterWidget(),
        }

    def query_one(self, selector: str, _type=None):  # type: ignore[no-untyped-def]
        return self._widgets[selector]

    def query(self, selector: str):  # type: ignore[no-untyped-def]
        return _QueryResult(self._container.children)

    def set_timer(self, _delay: float, callback):  # type: ignore[no-untyped-def]
        self._pending_callback = callback
        return _Timer()

    def _update_agents_info_panel(self) -> None:
        return

    def _resolve_agent_cl_name(self, _agent: Agent) -> str | None:
        return None

    def _get_selected_agent(self) -> Agent:
        return self._agents[self.current_idx]


class _SummaryApp(AgentSelectionMixin, _FakeApp):
    def __init__(self, *, agents: list[Agent]) -> None:
        super().__init__(agents=agents)
        from sase.ace.tui.models.agent_panels import AgentPanelGroup

        self._collapsed_panel_keys = {"collapsed"}
        for agent in self._agents:
            agent.tribe = "collapsed"
        self._panel_group = AgentPanelGroup.from_agents(
            self._agents,
            focused_key="collapsed",
            collapsed_panel_keys=self._collapsed_panel_keys,
        )
        wid = panel_widget_id_for_key("collapsed")
        list_widget = _ListWidget(wid)
        self._container = _Container([list_widget])
        self._widgets["#agent-list-container"] = self._container
        self._widgets[f"#{wid}"] = list_widget


def test_debounced_refresh_runs_immediate_phase_only() -> None:
    app = _FakeApp(agents=[_make_agent("agent_0")])

    app._refresh_agents_display_debounced()

    assert app.detail_widget.immediate_calls == [("agent_0", None)]
    assert app.detail_widget.full_calls == []
    assert app._agent_detail_debouncer.is_pending


def test_debounced_clan_refresh_defers_multisection_summary() -> None:
    member = _make_agent("clan-phase")
    member.agent_name = "benchmark.phase"
    member.agent_clan = "benchmark"
    member.agent_clan_generation = "20260718120000"
    clan = next(
        agent for agent in project_clan_tree([member]) if agent.is_clan_container
    )
    app = _FakeApp(agents=[clan])

    app._refresh_agents_display_debounced()

    assert app.detail_widget.immediate_calls == []
    assert app.detail_widget.full_calls == []
    assert app._agent_detail_debouncer.is_pending

    app._fire_debounced_detail_update()

    assert app.detail_widget.full_calls == [(clan.cl_name, None)]


def test_jk_burst_only_full_updates_final_selection() -> None:
    """50-agent j/k burst spawns the heavy detail update for the final selection only."""
    agents = [_make_agent(f"agent_{i}") for i in range(50)]
    app = _FakeApp(agents=agents)
    app._panel_group = type(app._panel_group).from_agents(agents)

    for i in range(50):
        app.current_idx = i
        app._refresh_agents_display_debounced()

    # Each j/k tick takes the cheap immediate path.
    assert len(app.detail_widget.immediate_calls) == 50
    # Heavy path has not fired yet — debouncer is still pending.
    assert app.detail_widget.full_calls == []
    assert app._agent_detail_debouncer.is_pending

    # Simulate the debouncer settling on the final selection.
    app._fire_debounced_detail_update()

    assert len(app.detail_widget.full_calls) == 1
    assert app.detail_widget.full_calls[0] == ("agent_49", None)


def test_collapsed_panel_tribe_uses_cheap_then_debounced_document() -> None:
    agents = [_make_agent("agent_0"), _make_agent("agent_1")]
    app = _SummaryApp(agents=agents)

    app._refresh_agents_display_debounced()

    assert len(app.detail_widget.tribe_calls) == 1
    assert app.detail_widget.tribe_calls[0][1] is True
    assert app.detail_widget.immediate_calls == []
    assert app.detail_widget.full_calls == []
    assert app._agent_detail_debouncer.is_pending

    agents[0].status = "WAITING"
    app._fire_debounced_detail_update()

    assert len(app.detail_widget.tribe_calls) == 2
    assert app.detail_widget.tribe_calls[-1][1] is False
    assert app.detail_widget.full_calls == []
    refreshed = app.detail_widget.tribe_calls[-1][0]
    assert refreshed.counts.running == 1
    assert refreshed.counts.waiting == 1


def test_selected_tribe_navigation_defers_even_the_cheap_document() -> None:
    agents = [_make_agent("agent_0"), _make_agent("agent_1")]
    app = _SummaryApp(agents=agents)

    app._refresh_agent_focus_detail(render_immediate=False)

    assert app.detail_widget.tribe_calls == []
    assert app.detail_widget.immediate_calls == []
    assert app.detail_widget.full_calls == []
    assert app._agent_detail_debouncer.is_pending

    app._fire_debounced_detail_update()

    assert len(app.detail_widget.tribe_calls) == 1
    assert app.detail_widget.tribe_calls[0][1] is False


def test_debounced_document_waits_for_navigation_gate_to_quiesce() -> None:
    agents = [_make_agent("agent_0"), _make_agent("agent_1")]
    app = _SummaryApp(agents=agents)
    app._nav_gate = NavigationGate(window_s=10.0)
    app._nav_gate.record()

    app._refresh_agent_focus_detail(render_immediate=False)
    app._fire_debounced_detail_update()

    assert app.detail_widget.tribe_calls == []
    assert app._agent_detail_debouncer.is_pending

    app._nav_gate = NavigationGate(window_s=0.0)
    app._fire_debounced_detail_update()

    assert len(app.detail_widget.tribe_calls) == 1
    assert app.detail_widget.tribe_calls[0][1] is False


def test_generation_token_increments_per_phase() -> None:
    app = _FakeApp(agents=[_make_agent("agent_0"), _make_agent("agent_1")])
    start = app.detail_widget._agent_detail_generation

    app.current_idx = 0
    app._refresh_agents_display_debounced()
    after_first_immediate = app.detail_widget._agent_detail_generation
    assert after_first_immediate == start + 1

    app.current_idx = 1
    app._refresh_agents_display_debounced()
    assert app.detail_widget._agent_detail_generation == start + 2

    app._fire_debounced_detail_update()
    # Full update path also bumps the generation.
    assert app.detail_widget._agent_detail_generation == start + 3


def test_same_subject_immediate_refresh_keeps_complete_render_current() -> None:
    detail, prompt_panel = _detail_with_generation_context()
    current = _make_agent("agent_0")
    hydrated = _make_agent("agent_0")
    detail._current_agent = current
    detail._main_deck_document = MainDeckDocument(
        subject=agent_document_subject(current, None), partial=False, digest="complete"
    )
    starting_generation = detail._agent_detail_generation
    prior_render_is_current = detail._is_agent_detail_render_current

    assert prior_render_is_current(
        current.identity, starting_generation, "merged", None
    )
    detail.update_display_immediate(hydrated)

    assert detail._agent_detail_generation == starting_generation
    assert prompt_panel.header_agents == []
    assert detail._current_agent is hydrated
    assert prior_render_is_current(
        hydrated.identity, starting_generation, "merged", None
    )

    detail._update_display_impl = lambda *_args, **_kwargs: None  # type: ignore[method-assign]
    detail.update_display(hydrated)
    assert detail._agent_detail_generation == starting_generation + 1
    assert not prior_render_is_current(
        hydrated.identity, starting_generation, "merged", None
    )


def test_immediate_refresh_paints_when_existing_document_cannot_be_reused() -> None:
    cases = (
        "partial",
        "different-agent",
        "different-attempt",
        "tribe",
        "archive",
        "hint",
    )
    for case in cases:
        detail, prompt_panel = _detail_with_generation_context()
        current = _make_agent("agent_0")
        incoming = _make_agent("agent_0")
        attempt: int | None = None
        detail._current_agent = current
        if case == "partial":
            detail._main_deck_document = MainDeckDocument(
                subject=agent_document_subject(current, None),
                partial=True,
                digest="partial",
            )
        elif case == "different-agent":
            incoming = _make_agent("agent_1")
            detail._main_deck_document = MainDeckDocument(
                subject=agent_document_subject(current, None),
                partial=False,
                digest="complete",
            )
        elif case == "different-attempt":
            attempt = 2
            detail._current_attempt_number = 1
            detail._main_deck_document = MainDeckDocument(
                subject=agent_document_subject(current, 1),
                partial=False,
                digest="attempt-1",
            )
        elif case == "tribe":
            detail._current_tribe_identity = ("panel", "tribe")
            detail._main_deck_document = MainDeckDocument(
                subject=("tribe", ("panel", "tribe")),
                partial=False,
                digest="tribe",
            )
        elif case == "hint":
            detail._main_deck_document = MainDeckDocument(
                subject=agent_document_subject(current, None),
                partial=False,
                digest="complete",
            )
            prompt_panel._agent_hint_mode_rendered = True
        else:
            detail._current_agent = None
            detail._main_deck_document = MainDeckDocument(
                subject=agent_document_subject(incoming, None),
                partial=False,
                digest="archive-retained",
            )

        before = detail._agent_detail_generation
        detail.update_display_immediate(incoming, attempt_number=attempt)

        assert detail._agent_detail_generation == before + 1, case
        assert prompt_panel.header_agents == [incoming], case
        if case == "archive":
            assert detail.published_identities == [
                agent_document_subject(incoming, None)
            ]


def test_projected_kickoff_keeps_complete_document_and_starts_enrichment() -> None:
    detail, prompt_panel = _detail_with_generation_context()
    current = _make_agent("agent_0")
    hydrated = _make_agent("agent_0")
    detail._current_agent = current
    detail._main_deck_document = MainDeckDocument(
        subject=agent_document_subject(current, None), partial=False, digest="complete"
    )
    original_document = detail._main_deck_document
    generation = detail._agent_detail_generation

    class _KickoffOwner(AgentDetailRenderMixin):
        def query_one(self, selector: str, *_args: object) -> object:
            if selector == "#agent-detail-panel":
                return detail
            raise AssertionError(f"unexpected selector: {selector}")

    owner = _KickoffOwner()
    owner._kick_fast_lane_for_projected_row(hydrated)

    assert detail._agent_detail_generation == generation
    assert detail._main_deck_document is original_document
    assert prompt_panel.header_agents == []
    assert prompt_panel.render_context["generation"] == generation
    assert prompt_panel.enriched_agents == [hydrated]


def test_hint_render_advances_generation_and_rejects_prior_render_context() -> None:
    detail, prompt_panel = _detail_with_generation_context()
    agent = _make_agent("agent_0")
    detail._current_agent = agent
    detail._update_main_source(agent, None)  # noqa: SLF001
    is_current = prompt_panel.render_context["is_current"]

    assert is_current(agent.identity, 7, "merged", None)

    detail.update_display_with_hints(agent)

    assert detail._agent_detail_generation == 8
    assert prompt_panel.hint_render_generations == [8]
    assert not is_current(agent.identity, 7, "merged", None)
    assert prompt_panel.render_context["generation"] == 8
    assert prompt_panel.render_context["is_current"](agent.identity, 8, "merged", None)

    detail.update_display_with_hints(agent)

    assert detail._agent_detail_generation == 9
    assert prompt_panel.hint_render_generations == [8, 9]
