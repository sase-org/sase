"""Integration of ``AgentPanelIndex`` into refresh paths (Phase 4)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sase.ace.tui.actions.agents._display import AgentDisplayMixin
from sase.ace.tui.models._agent_tree import project_clan_tree
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.models.agent_group_fold import AgentGroupFoldRegistry
from sase.ace.tui.models.agent_groups import GroupingMode
from sase.ace.tui.models.agent_panel_index import AgentPanelIndex
from sase.ace.tui.models.agent_panels import AgentPanelGroup
from sase.core.time import local_now

#: Sentinel distinguishing "use the default start_time" from an explicit
#: ``start_time=None`` (a STARTING row with no ``start_time`` at all).
_DEFAULT_START_TIME = object()


def _agent(
    *,
    suffix: str,
    tribe: str | None = None,
    status: str = "RUNNING",
    parent_timestamp: str | None = None,
    agent_session_parallel: bool = False,
    agent_session: str | None = None,
    agent_session_role: str | None = None,
    plan_chain_root: bool = False,
    clan: str | None = None,
    start_time: datetime | None | object = _DEFAULT_START_TIME,
) -> Agent:
    resolved_start_time = (
        local_now() if start_time is _DEFAULT_START_TIME else start_time
    )
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name="cl",
        project_file="/r/p/p.sase",
        status=status,
        start_time=resolved_start_time,  # type: ignore[arg-type]
        agent_name="alpha",
        tribe=tribe,
        raw_suffix=suffix,
        parent_timestamp=parent_timestamp,
        agent_session_parallel=agent_session_parallel,
        agent_session=agent_session,
        agent_session_role=agent_session_role,
        plan_chain_root=plan_chain_root,
        agent_clan=clan,
        agent_clan_generation="gen-1" if clan else None,
    )


def _parallel_agent_session(
    *,
    suffix: str,
    root_status: str,
    member_statuses: tuple[str, ...],
) -> tuple[Agent, list[Agent]]:
    root = _agent(
        suffix=suffix,
        status=root_status,
        agent_session_parallel=True,
    )
    members = [
        _agent(
            suffix=f"{suffix}-member-{index}",
            status=status,
            parent_timestamp=suffix,
            agent_session_parallel=True,
        )
        for index, status in enumerate(member_statuses)
    ]
    root.runtime_children.extend(members)
    return root, members


def _sequential_agent_session(
    *, suffix: str, clan: str | None = None
) -> tuple[Agent, Agent]:
    root = _agent(
        suffix=suffix,
        status="PLAN APPROVED",
        agent_session=suffix,
        agent_session_role="root",
        plan_chain_root=True,
        clan=clan,
    )
    member = _agent(
        suffix=f"{suffix}-code",
        parent_timestamp=suffix,
        agent_session=suffix,
        agent_session_role="code",
        clan=clan,
    )
    root.followup_agents.append(member)
    root.runtime_children.append(member)
    return root, member


class _Bare(AgentDisplayMixin):
    def __init__(self, agents: list[Agent]) -> None:
        self._agents = agents
        self._panel_keys_cache = None
        self._agent_panel_index_cache = None
        self._panel_group = AgentPanelGroup.from_agents(agents)
        self._group_fold_registry = AgentGroupFoldRegistry()
        self._grouping_mode = GroupingMode.STANDARD
        self._marked_agents = set()
        self._fold_counts = {}
        self.current_idx = 0
        self.current_attempt_number = None
        self._current_group_key = None
        self._agent_search_query = ""
        self._unread_completed_agent_ids = set()
        self._countdown_remaining = 0
        self.refresh_interval = 0

    def _get_selected_agent(self) -> Agent | None:
        if self._agents and 0 <= self.current_idx < len(self._agents):
            return self._agents[self.current_idx]
        return None


def test_panel_index_is_cached_per_agents_ref() -> None:
    agents = [_agent(suffix="a"), _agent(suffix="b", tribe="x")]
    bare = _Bare(agents)
    index1 = bare._agent_panel_index()
    index2 = bare._agent_panel_index()
    assert index1 is index2
    # Replacing the agents list invalidates the cache.
    bare._agents = list(agents)
    index3 = bare._agent_panel_index()
    assert index3 is not index1


def test_panel_index_exposes_per_panel_slices_and_counts() -> None:
    agents = [
        _agent(suffix="a", status="DONE"),
        _agent(suffix="b", tribe="alpha"),
        _agent(suffix="c", tribe="alpha", status="FAILED"),
    ]
    bare = _Bare(agents)
    index = bare._agent_panel_index()
    assert isinstance(index, AgentPanelIndex)
    assert index.keys_per_agent == [None, "alpha", "alpha"]
    no_tribe = index.slice_for(None)
    assert no_tribe.global_indices == [0]
    alpha = index.slice_for("alpha")
    assert alpha.global_indices == [1, 2]
    assert alpha.global_to_local == {1: 0, 2: 1}
    assert index.completed_count == 2  # DONE + FAILED


def test_refresh_panel_highlights_does_not_rebuild_global_indices(
    monkeypatch: Any,
) -> None:
    """The highlight refresh must read from the cached panel index, not rebuild."""

    agents = [_agent(suffix=f"t{i}") for i in range(50)]
    bare = _Bare(agents)
    bare.current_idx = 17

    captured: list[int] = []

    class _Widget:
        def update_highlight(self, local_idx: int, *_a: Any, **_k: Any) -> None:
            captured.append(local_idx)

        def add_class(self, _name: str) -> None:
            return

        def remove_class(self, _name: str) -> None:
            return

    def _query_one(_selector: str, _type: Any = None) -> Any:
        return _Widget()

    def _query(_selector: str) -> Any:
        class _Result:
            def results(self, _t: Any) -> list[Any]:
                return []

        return _Result()

    bare.query_one = _query_one  # type: ignore[attr-defined]
    bare.query = _query  # type: ignore[attr-defined]

    # Sentinel: panel_key_per_agent must not be re-called inside the refresh
    # path — the cached index already holds it.
    from sase.ace.tui.models import agent_panels as panels_mod

    calls = {"n": 0}

    def _spy(*_a: Any, **_k: Any) -> Any:
        calls["n"] += 1
        return panels_mod.panel_key_per_agent(*_a, **_k)

    # Warm the cache first.
    bare._agent_panel_index()
    monkeypatch.setattr(panels_mod, "panel_key_per_agent", _spy)

    for _ in range(100):
        bare._refresh_panel_highlights()

    assert calls["n"] == 0, "cached panel index should serve all 100 j/k refreshes"
    assert captured and all(idx == 17 for idx in captured)


def test_completed_count_precomputed_for_footer() -> None:
    agents = [
        _agent(suffix="a", status="RUNNING"),
        _agent(suffix="b", status="DONE"),
        _agent(suffix="c", status="FAILED"),
        _agent(suffix="d", status="WAIT"),
    ]
    bare = _Bare(agents)
    assert bare._agent_panel_index().completed_count == 2


def test_non_child_position_is_o1_lookup() -> None:
    agents = [
        _agent(suffix="parent"),
        Agent(
            agent_type=AgentType.RUNNING,
            cl_name="cl",
            project_file="/r/p/p.sase",
            status="RUNNING",
            start_time=datetime(2026, 4, 25, 12, 0, 0),
            agent_name="child",
            raw_suffix=None,
            parent_timestamp="parent",
        ),
        _agent(suffix="next"),
    ]
    bare = _Bare(agents)
    index = bare._agent_panel_index()
    assert index.non_child_indices == [0, 2]
    assert index.non_child_total == 2
    assert index.non_child_position(0) == 1
    assert index.non_child_position(2) == 2


def test_sync_panel_group_snaps_selection_off_hidden_starting_row() -> None:
    for starting_start_time in (local_now(), datetime(2020, 1, 1, 0, 0, 0), None):
        agents = [
            _agent(
                suffix="starting", status="STARTING", start_time=starting_start_time
            ),
            _agent(suffix="running", status="RUNNING"),
        ]
        bare = _Bare(agents)
        bare.current_idx = 0

        bare._sync_panel_group()

        assert bare.current_idx == 1
        assert bare._panel_group.panel_keys == [None]


class _RecordingInfoPanel:
    """Info-panel stub that records the legacy position + count-strip calls."""

    counts: tuple[int, int, int, int, int, int, int, int] | None = None
    position: tuple[int, int] | None = None
    panel_mode_label = ""

    def update_position(self, position: int, total: int) -> None:
        self.position = (position, total)

    def update_agent_counts(
        self,
        unread: int,
        asking: int,
        running: int,
        waiting: int,
        failed: int,
        read: int,
        total: int,
        *,
        starting: int = 0,
    ) -> None:
        self.counts = (
            unread,
            asking,
            starting,
            running,
            waiting,
            failed,
            read,
            total,
        )

    def update_countdown(self, _countdown: int, _interval: int) -> None:
        return

    def update_search_query(self, _query: str, **_kwargs: object) -> None:
        return

    def update_grouping_mode(self, _label: str) -> None:
        return

    def update_view_mode(self, _mode: str) -> None:
        return


def _run_info_panel(bare: _Bare) -> _RecordingInfoPanel:
    """Drive ``_update_agents_info_panel`` against a recording info-panel stub."""
    from textual.css.query import NoMatches

    info_panel = _RecordingInfoPanel()

    def _query_one(selector: str, _type: Any = None) -> Any:
        # Only the info panel exists on this bare harness; anything else
        # (the load gauge, the detail panel) behaves as an unmatched query,
        # which the update path tolerates the same way as the live tree.
        if selector == "#agent-info-panel":
            return info_panel
        raise NoMatches()

    bare.query_one = _query_one  # type: ignore[attr-defined]
    bare._update_agents_info_panel()
    return info_panel


def test_info_panel_agent_counts_use_visible_top_level_agents() -> None:
    visible_unread = _agent(suffix="done-unread", status="DONE")
    visible_asking = _agent(suffix="asking", status="PLAN")
    visible_starting = _agent(suffix="starting", status="STARTING")
    visible_running = _agent(suffix="running", status="RUNNING")
    visible_waiting = _agent(suffix="waiting", status="WAITING")
    visible_failed = _agent(suffix="failed", status="FAILED")
    visible_retried_failed = _agent(suffix="retried-failed", status="FAILED (RETRIED)")
    child_unread = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="cl",
        project_file="/r/p/p.sase",
        status="RUNNING",
        start_time=datetime(2026, 4, 25, 12, 0, 0),
        agent_name="child",
        raw_suffix="child",
        parent_timestamp="parent",
    )
    child_asking = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="cl",
        project_file="/r/p/p.sase",
        status="QUESTION",
        start_time=datetime(2026, 4, 25, 12, 0, 0),
        agent_name="child-asking",
        raw_suffix="child-asking",
        parent_timestamp="parent",
    )
    bare = _Bare(
        [
            visible_unread,
            visible_asking,
            visible_starting,
            visible_running,
            visible_waiting,
            visible_failed,
            visible_retried_failed,
            child_unread,
            child_asking,
        ]
    )
    bare.current_idx = -1
    bare._unread_completed_agent_ids = {
        visible_unread.identity,
        child_unread.identity,
    }

    info_panel = _run_info_panel(bare)

    # Position uses the selectable (rendered) top-level total, which excludes
    # the hidden STARTING row.
    assert info_panel.position == (0, 6)
    # The sase-agent headline includes six rendered standalone sase agents plus the one
    # hidden top-level STARTING lane (still one in the ``starting`` bucket).
    assert info_panel.counts == (1, 1, 1, 1, 1, 2, 0, 7)


def test_info_panel_mixed_agent_session_and_clan_uses_lane_headline() -> None:
    standalone = _agent(suffix="standalone", status="DONE")
    agent_session_root, agent_session_member = _sequential_agent_session(
        suffix="session"
    )
    clan_agent_session_root, clan_agent_session_member = _sequential_agent_session(
        suffix="clan-session",
        clan="research",
    )
    clan_standalone = _agent(
        suffix="clan-standalone",
        status="WAITING",
        clan="research",
    )
    rows = project_clan_tree(
        [
            standalone,
            agent_session_root,
            agent_session_member,
            clan_agent_session_root,
            clan_agent_session_member,
            clan_standalone,
        ]
    )
    bare = _Bare(rows)

    info_panel = _run_info_panel(bare)

    assert info_panel.position == (1, 3)
    # Four lanes: standalone, session, and two direct clan members. The status
    # buckets classify those same four owners.
    assert info_panel.counts == (0, 0, 0, 2, 1, 0, 1, 4)


def test_info_panel_lane_headline_ignores_grouping_and_fold_presentation() -> None:
    agent_session_root, agent_session_member = _sequential_agent_session(
        suffix="session"
    )
    bare = _Bare([agent_session_root, agent_session_member])

    initial = _run_info_panel(bare)
    bare._grouping_mode = GroupingMode.BY_STATUS
    bare._group_fold_registry.collapse(("Running",))
    grouped_and_folded = _run_info_panel(bare)

    assert initial.counts is not None
    assert grouped_and_folded.counts is not None
    assert initial.counts[-1] == grouped_and_folded.counts[-1] == 1


def test_info_panel_total_counts_lone_hidden_starting_agent() -> None:
    """Regression: one top-level STARTING agent with no rendered rows.

    The user-visible symptom was an impossible ``0 [1 starting]`` headline.
    The displayed total must include the hidden STARTING row (``1``) while the
    selectable position total stays ``0``.
    """
    bare = _Bare([_agent(suffix="starting", status="STARTING")])
    bare.current_idx = -1

    info_panel = _run_info_panel(bare)

    assert info_panel.position == (0, 0)
    # (unread, asking, starting, running, waiting, failed, read, total)
    assert info_panel.counts == (0, 0, 1, 0, 0, 0, 0, 1)


def test_info_panel_total_counts_stay_coherent_at_every_starting_age() -> None:
    """Counts must not depend on how old (or absent) a STARTING start_time is.

    A lone starting agent always yields zero selectable rows, a starting
    count of 1, and a headline total of 1 — with a visible running agent
    added, one selectable row, a starting count of 1, and a headline total
    of 2.
    """
    stale = datetime(2020, 1, 1, 0, 0, 0)
    for starting_start_time in (stale, None):
        lone_bare = _Bare(
            [
                _agent(
                    suffix="starting", status="STARTING", start_time=starting_start_time
                )
            ]
        )
        lone_bare.current_idx = -1
        lone_info_panel = _run_info_panel(lone_bare)
        assert lone_info_panel.position == (0, 0)
        assert lone_info_panel.counts == (0, 0, 1, 0, 0, 0, 0, 1)

        with_running_bare = _Bare(
            [
                _agent(
                    suffix="starting", status="STARTING", start_time=starting_start_time
                ),
                _agent(suffix="running", status="RUNNING"),
            ]
        )
        with_running_bare.current_idx = -1
        with_running_info_panel = _run_info_panel(with_running_bare)
        assert with_running_info_panel.position == (0, 1)
        assert with_running_info_panel.counts == (0, 0, 1, 1, 0, 0, 0, 2)


def test_real_status_transition_reveals_previously_hidden_starting_row() -> None:
    """A genuine STARTING→RUNNING transition, not age, is what reveals a row.

    Replacing the loaded agent list (the normal refresh-invalidation path)
    with a same-identity agent whose status flipped from an old ``STARTING``
    to ``RUNNING`` must make the row appear exactly once, drop the starting
    count to zero, and leave the headline total unchanged.
    """
    stale = datetime(2020, 1, 1, 0, 0, 0)
    starting_agent = _agent(suffix="flipping", status="STARTING", start_time=stale)
    bare = _Bare([starting_agent])
    bare.current_idx = -1

    before = _run_info_panel(bare)
    assert before.position == (0, 0)
    assert before.counts == (0, 0, 1, 0, 0, 0, 0, 1)

    running_agent = _agent(suffix="flipping", status="RUNNING", start_time=stale)
    assert running_agent.identity == starting_agent.identity
    bare._agents = [running_agent]
    bare.current_idx = 0

    after = _run_info_panel(bare)
    assert after.position == (1, 1)
    assert after.counts == (0, 0, 0, 1, 0, 0, 0, 1)
    assert bare._get_selected_agent() is running_agent


def test_info_panel_projects_parallel_agent_session_member_statuses() -> None:
    agent_session_one_root, agent_session_one_members = _parallel_agent_session(
        suffix="session-one",
        root_status="WAITING",
        member_statuses=(
            "RUNNING",
            "RUNNING",
            "STARTING",
            "WAITING",
            "DONE",
            "DONE",
        ),
    )
    agent_session_two_root, agent_session_two_members = _parallel_agent_session(
        suffix="session-two",
        root_status="DONE",
        member_statuses=(
            "RUNNING",
            "RUNNING",
            "WAITING",
            "WAITING",
            "WAITING",
            "WAITING",
            "WAITING",
        ),
    )
    serial_child = _agent(
        suffix="serial-child",
        status="FAILED",
        parent_timestamp=agent_session_one_root.raw_suffix,
    )
    agent_session_one_root.runtime_children.append(serial_child)
    ordinary_agents = [
        _agent(suffix="ordinary-running-one"),
        _agent(suffix="ordinary-running-two"),
        _agent(suffix="ordinary-waiting", status="WAITING"),
    ]
    bare = _Bare(
        [
            agent_session_one_root,
            *agent_session_one_members,
            serial_child,
            agent_session_two_root,
            *agent_session_two_members,
            *ordinary_agents,
        ]
    )
    bare._unread_completed_agent_ids = {
        agent_session_one_members[4].identity,
        serial_child.identity,
    }

    info_panel = _run_info_panel(bare)

    assert info_panel.position == (1, 5)
    # Session roots count once as agent nodes; member and serial-child shell
    # identities do not widen the headline totals or unread count.
    assert info_panel.counts == (0, 0, 0, 2, 2, 0, 1, 5)


def test_info_panel_parallel_root_without_loaded_members_falls_back_to_root() -> None:
    unloaded_agent_session_root = _agent(
        suffix="unloaded-session",
        status="WAITING",
        agent_session_parallel=True,
    )
    bare = _Bare(
        [
            unloaded_agent_session_root,
            _agent(suffix="ordinary-done", status="DONE"),
            _agent(suffix="ordinary-starting", status="STARTING"),
        ]
    )

    info_panel = _run_info_panel(bare)

    assert info_panel.position == (1, 2)
    assert info_panel.counts == (0, 0, 1, 0, 1, 0, 1, 3)


def test_info_panel_older_target_keeps_the_combined_running_count() -> None:
    """A target without a ``monitoring`` slot never loses monitoring agents."""
    watcher = _agent(suffix="watcher", status="WATCHING CI")
    watcher.status_bucket = "Running"
    watcher.monitor_start_status = "WATCHING CI"
    watcher.monitor_stop_status = "WATCHED CI"
    watcher.monitor_state = "running"

    info_panel = _run_info_panel(
        _Bare([_agent(suffix="busy", status="RUNNING"), watcher])
    )

    assert info_panel.counts is not None
    assert info_panel.counts[3] == 2
