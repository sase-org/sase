"""Tests for the cached Agents-tab stranded-work projection."""

from __future__ import annotations

from sase.ace.tui.models import _agent_stranded_cache as stranded_cache
from sase.ace.tui.models import _agent_stranded_view as stranded_view
from sase.ace.tui.models import _agent_stranded_surface as stranded_surface

from datetime import datetime

import pytest

from sase.bead import stranded as stranded_module
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.models import agent_stranded
from sase.bead.stranded import StrandedReport
from sase.core.stranded_work_facade import StrandedWorkReport, StrandedWorkVerdict


@pytest.fixture(autouse=True)
def _clear_stranded_cache():
    stranded_cache._STRANDED_REPORT_CACHE.clear()
    yield
    stranded_cache._STRANDED_REPORT_CACHE.clear()


def _snapshot(*verdicts: StrandedWorkVerdict) -> StrandedReport:
    report = StrandedWorkReport(
        verdicts=verdicts,
        stranded_ids=tuple(
            verdict.bead_id for verdict in verdicts if verdict.state == "stranded"
        ),
        blocked_ids=tuple(
            verdict.bead_id for verdict in verdicts if verdict.state == "blocked"
        ),
    )
    return StrandedReport(report=report, titles={}, generated_at=1.0)


def _verdict(bead_id: str, state: str, **fields: object) -> StrandedWorkVerdict:
    payload: dict[str, object] = {
        "bead_id": bead_id,
        "kind": "phase",
        "state": state,
        "blocked_by": ("sase-demo.1",) if state == "blocked" else (),
    }
    payload.update(fields)
    return StrandedWorkVerdict(**payload)  # type: ignore[arg-type]


def test_warm_reports_reuse_ttl_and_invalidate_on_store_fingerprint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fingerprints = ["store-1"]
    snapshots = iter(
        (
            _snapshot(_verdict("sase-demo.1", "stranded")),
            _snapshot(_verdict("sase-demo.1", "blocked")),
        )
    )
    loads: list[str] = []

    monkeypatch.setattr(
        stranded_cache, "_project_fingerprint", lambda _project: fingerprints[0]
    )

    def load(project_key: str) -> StrandedReport:
        loads.append(project_key)
        return next(snapshots)

    monkeypatch.setattr(stranded_module, "load_stranded_report", load)

    first = agent_stranded.warm_stranded_work_reports(("demo",))
    cached = agent_stranded.warm_stranded_work_reports(("demo",))
    fingerprints[0] = "store-2"
    refreshed = agent_stranded.warm_stranded_work_reports(("demo",))

    assert first == {"demo": frozenset({"sase-demo.1"})}
    assert cached == {}
    assert refreshed == {"demo": frozenset({"sase-demo.1"})}
    assert loads == ["demo", "demo"]


def test_stranded_report_ttl_expires_after_60_seconds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [100.0]
    monkeypatch.setattr(stranded_cache, "monotonic", lambda: now[0])
    stranded_cache._STRANDED_REPORT_CACHE.set("demo", _snapshot(), "store")

    assert stranded_cache._CACHE_TTL_SECONDS == 60.0
    assert agent_stranded.should_resolve_stranded_report("demo") is False
    now[0] += 59.999
    assert agent_stranded.should_resolve_stranded_report("demo") is False
    now[0] += 0.001
    assert agent_stranded.should_resolve_stranded_report("demo") is True


def test_forced_warmup_has_30_second_floor_and_resolve_bypasses_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [100.0]
    loads: list[str] = []
    monkeypatch.setattr(stranded_cache, "monotonic", lambda: now[0])
    monkeypatch.setattr(
        stranded_cache, "_project_fingerprint", lambda _project: "store"
    )

    def load(project_key: str) -> StrandedReport:
        loads.append(project_key)
        return _snapshot(_verdict("sase-demo.1", "stranded"))

    monkeypatch.setattr(stranded_module, "load_stranded_report", load)

    agent_stranded.warm_stranded_work_reports(("demo",))
    now[0] = 129.999
    agent_stranded.warm_stranded_work_reports(("demo",), force=True)
    assert loads == ["demo"]

    now[0] = 130.0
    agent_stranded.warm_stranded_work_reports(("demo",), force=True)
    assert loads == ["demo", "demo"]

    now[0] = 131.0
    agent_stranded.warm_stranded_work_reports(
        ("demo",), force=True, force_immediate=True
    )
    assert loads == ["demo", "demo", "demo"]


def test_verdict_index_is_built_once_per_stored_report() -> None:
    first = _snapshot(_verdict("sase-demo.1", "stranded"))
    stranded_cache._STRANDED_REPORT_CACHE.set("demo", first, "store-1")

    index = stranded_view.verdict_index_for_project("demo")
    assert index is stranded_view.verdict_index_for_project("demo")
    assert index["sase-demo.1"].state == "stranded"

    second = _snapshot(_verdict("sase-demo.2", "blocked"))
    stranded_cache._STRANDED_REPORT_CACHE.set("demo", second, "store-2")
    refreshed_index = stranded_view.verdict_index_for_project("demo")
    assert refreshed_index is not index
    assert tuple(refreshed_index) == ("sase-demo.2",)


def test_stranded_count_is_memoized_and_new_report_invalidates_it() -> None:
    class TrackedReport:
        def __init__(self, stranded_ids: tuple[str, ...]) -> None:
            self._stranded_ids = stranded_ids
            self.reads = 0
            self.verdicts = ()

        @property
        def stranded_ids(self) -> tuple[str, ...]:
            self.reads += 1
            return self._stranded_ids

    agent = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="demo-agent",
        project_file="/tmp/demo/demo.sase",
        status="RUNNING",
        start_time=datetime(2026, 10, 1, 12, 0),
    )
    first_report = TrackedReport(("sase-demo.1",))
    first_snapshot = StrandedReport(
        report=first_report,  # type: ignore[arg-type]
        titles={},
        generated_at=1.0,
    )
    stranded_cache._STRANDED_REPORT_CACHE.set("demo", first_snapshot, "store-1")

    assert agent_stranded.stranded_count_for_agents((agent,)) == 1
    assert agent_stranded.stranded_count_for_agents((agent,)) == 1
    assert first_report.reads == 1

    second_report = TrackedReport(("sase-demo.1", "sase-demo.2"))
    second_snapshot = StrandedReport(
        report=second_report,  # type: ignore[arg-type]
        titles={},
        generated_at=2.0,
    )
    stranded_cache._STRANDED_REPORT_CACHE.set("demo", second_snapshot, "store-2")

    assert agent_stranded.stranded_count_for_agents((agent,)) == 2
    assert second_report.reads == 1


def test_agent_view_resolves_phase_task_and_waiter_states() -> None:
    phase = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="demo-phase",
        project_file="/tmp/demo/demo.sase",
        status="DONE",
        start_time=datetime(2026, 10, 1, 12, 0),
        raw_suffix="phase",
        agent_name="sase-demo.1",
        phase_bead_id="sase-demo.1",
    )
    waiter = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="demo-waiter",
        project_file="/tmp/demo/demo.sase",
        status="WAITING",
        start_time=datetime(2026, 10, 1, 12, 1),
        raw_suffix="waiter",
        agent_name="sase-demo.land",
        waiting_for_beads=["sase-demo.1"],
    )
    stranded_cache._STRANDED_REPORT_CACHE.set(
        "demo",
        _snapshot(
            _verdict("sase-demo.1", "stranded"),
            _verdict("sase-demo", "blocked"),
        ),
        "store",
    )

    assert stranded_view._agent_bead_id_for_stranded(phase) == "sase-demo.1"
    assert stranded_view._stranded_verdict_for_agent(phase).state == "stranded"  # type: ignore[union-attr]
    assert agent_stranded.agent_stranded_view(waiter).waiting_on == (
        ("sase-demo.1", "stranded"),
    )
    assert agent_stranded.stranded_count_for_agents((phase, waiter)) == 1


def test_stranded_leaf_verdict_filters_blocked_missing_and_cold_cache() -> None:
    from dataclasses import replace

    def owner(bead_id: str) -> Agent:
        return replace(
            Agent(
                agent_type=AgentType.RUNNING,
                cl_name=bead_id,
                project_file="/tmp/demo/demo.sase",
                status="DONE",
                start_time=datetime(2026, 10, 1, 12, 0),
                agent_name=bead_id,
            ),
            phase_bead_id=bead_id,
        )

    stranded = owner("sase-demo.1")
    blocked = owner("sase-demo.2")
    missing = owner("sase-demo.3")
    stranded_cache._STRANDED_REPORT_CACHE.set(
        "demo",
        _snapshot(
            _verdict("sase-demo.1", "stranded"),
            _verdict("sase-demo.2", "blocked"),
        ),
        "test",
    )

    assert agent_stranded.stranded_leaf_verdict(stranded).state == "stranded"  # type: ignore[union-attr]
    assert agent_stranded.stranded_leaf_verdict(blocked) is None
    assert agent_stranded.stranded_leaf_verdict(missing) is None
    stranded_cache._STRANDED_REPORT_CACHE.clear()
    assert agent_stranded.stranded_leaf_verdict(stranded) is None


def _clan_container(*, name: str, members: list[Agent] | None = None) -> Agent:
    container = Agent(
        agent_type=AgentType.RUNNING,
        cl_name=name,
        project_file="/tmp/demo/demo.sase",
        status="DONE",
        start_time=datetime(2026, 10, 1, 12, 0),
        raw_suffix="clan",
        agent_name=name,
        is_clan_container=True,
        agent_clan=name,
        agent_clan_generation="g1",
    )
    container.runtime_children = list(members or [])
    return container


def test_ancestor_clan_counts_report_leaves_without_loaded_members() -> None:
    container = _clan_container(name="sase-demo")
    stranded_cache._STRANDED_REPORT_CACHE.set(
        "demo",
        _snapshot(
            _verdict(
                "sase-nested.1",
                "stranded",
                parent_id="sase-nested",
                blocked_by=(),
            ),
            _verdict(
                "sase-demo",
                "blocked",
                kind="epic",
                blocked_by=("sase-nested.1",),
            ),
        ),
        "store",
    )

    view = agent_stranded.agent_stranded_view(container)

    assert view.clan_stranded_ids == ("sase-nested.1",)
    assert view.clan_leaf_direct is False
    assert view.clan_stranded_member_keys == ()


@pytest.mark.parametrize(
    ("state", "stranded_ids"),
    [("stranded", ("sase-demo",)), ("working", ()), (None, ())],
)
def test_a_swarm_named_after_its_task_shows_that_tasks_state(
    state: str | None, stranded_ids: tuple[str, ...]
) -> None:
    """The clan's name finds the task, and members without a bead add nothing."""
    researcher = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="demo",
        project_file="/tmp/demo/demo.sase",
        status="DONE",
        start_time=datetime(2026, 10, 1, 12, 0),
        agent_name="sase-demo.cdx",
        agent_clan="sase-demo",
        agent_clan_generation="g1",
    )
    container = _clan_container(name="sase-demo", members=[researcher])
    verdicts = () if state is None else (_verdict("sase-demo", state, kind="task"),)
    stranded_cache._STRANDED_REPORT_CACHE.set("demo", _snapshot(*verdicts), "store")

    view = agent_stranded.agent_stranded_view(container)

    assert view.clan_stranded_ids == stranded_ids
    assert view.clan_leaf_direct is bool(stranded_ids)
    assert view.clan_stranded_member_keys == ()


def test_direct_phase_leaf_uses_leaf_style_and_counts_stranded_epic() -> None:
    leaf = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="demo-phase",
        project_file="/tmp/demo/demo.sase",
        status="DONE",
        start_time=datetime(2026, 10, 1, 12, 0),
        raw_suffix="phase",
        agent_name="sase-demo.1",
        phase_bead_id="sase-demo.1",
        agent_clan="sase-demo",
        agent_clan_generation="g1",
    )
    container = _clan_container(name="sase-demo", members=[leaf])
    stranded_cache._STRANDED_REPORT_CACHE.set(
        "demo",
        _snapshot(
            _verdict(
                "sase-demo.1",
                "stranded",
                parent_id="sase-demo",
                blocked_by=(),
            ),
            _verdict("sase-demo", "stranded", kind="epic", blocked_by=()),
        ),
        "store",
    )

    view = agent_stranded.agent_stranded_view(container)

    assert view.clan_stranded_ids == ("sase-demo", "sase-demo.1")
    assert view.clan_leaf_direct is True


def test_blocked_member_is_included_in_wave_fold_keys() -> None:
    blocked = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="demo-blocked",
        project_file="/tmp/demo/demo.sase",
        status="WAITING",
        start_time=datetime(2026, 10, 1, 12, 0),
        raw_suffix="blocked",
        agent_name="sase-demo.2",
        phase_bead_id="sase-demo.2",
        agent_clan="sase-demo",
        agent_clan_generation="g1",
    )
    container = _clan_container(name="sase-demo", members=[blocked])
    stranded_cache._STRANDED_REPORT_CACHE.set(
        "demo",
        _snapshot(_verdict("sase-demo.2", "blocked")),
        "store",
    )

    view = agent_stranded.agent_stranded_view(container)

    assert view.clan_stranded_member_keys == (
        f"{blocked.agent_type.value}:{blocked.cl_name}:"
        f"{blocked.raw_suffix}:{blocked.agent_name}",
    )


def test_waiting_for_agent_name_resolves_against_verdict_index() -> None:
    waiter = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="demo-waiter",
        project_file="/tmp/demo/demo.sase",
        status="WAITING",
        start_time=datetime(2026, 10, 1, 12, 1),
        raw_suffix="waiter",
        agent_name="sase-demo.land",
        waiting_for=["sase-demo.1"],
    )
    stranded_cache._STRANDED_REPORT_CACHE.set(
        "demo",
        _snapshot(_verdict("sase-demo.1", "stranded", blocked_by=())),
        "store",
    )

    view = agent_stranded.agent_stranded_view(waiter)

    assert view.waiting_on == ()
    assert view.waiting_on_agents == (("sase-demo.1", "stranded"),)


def _owner_agent(bead_id: str) -> Agent:
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name=bead_id,
        project_file="/tmp/demo/demo.sase",
        status="DONE",
        start_time=datetime(2026, 10, 1, 12, 0),
        raw_suffix="owner",
        agent_name=bead_id,
        phase_bead_id=bead_id,
    )


def test_surfaced_leaves_union_owner_waiter_and_clan_leaves() -> None:
    owner = _owner_agent("sase-demo.1")
    waiter = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="demo-waiter",
        project_file="/tmp/demo/demo.sase",
        status="WAITING",
        start_time=datetime(2026, 10, 1, 12, 1),
        raw_suffix="waiter",
        agent_name="sase-demo.land",
        waiting_for_beads=["sase-demo.1"],
    )
    member = _owner_agent("sase-demo.2")
    member.agent_clan = "sase-demo"
    member.agent_clan_generation = "g1"
    container = _clan_container(name="sase-demo", members=[member])
    blocked_owner = _owner_agent("sase-demo.3")
    stranded_cache._STRANDED_REPORT_CACHE.set(
        "demo",
        _snapshot(
            _verdict("sase-demo.1", "stranded"),
            _verdict("sase-demo.2", "stranded", parent_id="sase-demo"),
            _verdict("sase-demo.3", "blocked"),
            _verdict("sase-demo.9", "stranded"),
        ),
        "store",
    )

    assert agent_stranded.surfaced_stranded_leaves(owner) == (("demo", "sase-demo.1"),)
    assert agent_stranded.surfaced_stranded_leaves(waiter) == (("demo", "sase-demo.1"),)
    assert agent_stranded.surfaced_stranded_leaves(container) == (
        ("demo", "sase-demo.2"),
    )
    assert agent_stranded.surfaced_stranded_leaves(blocked_owner) == ()
    # The owner and waiter flag the same leaf, the clan flags another, the
    # rowless leaf and the blocked verdict never count.
    assert (
        agent_stranded.surfaced_stranded_count(
            (owner, waiter, container, blocked_owner)
        )
        == 2
    )


def test_surfaced_leaves_excludes_blocked_wait_targets() -> None:
    waiter = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="demo-waiter",
        project_file="/tmp/demo/demo.sase",
        status="WAITING",
        start_time=datetime(2026, 10, 1, 12, 1),
        raw_suffix="waiter",
        agent_name="sase-demo.land",
        waiting_for_beads=["sase-demo.1"],
    )
    stranded_cache._STRANDED_REPORT_CACHE.set(
        "demo",
        _snapshot(_verdict("sase-demo.1", "blocked")),
        "store",
    )

    assert agent_stranded.surfaced_stranded_leaves(waiter) == ()
    assert agent_stranded.surfaced_stranded_count((waiter,)) == 0


def test_surfaced_count_memo_hits_and_invalidates_on_report_replacement() -> None:
    roster = (_owner_agent("sase-demo.1"),)
    stranded_cache._STRANDED_REPORT_CACHE.set(
        "demo",
        _snapshot(_verdict("sase-demo.1", "stranded")),
        "store-1",
    )

    assert agent_stranded.surfaced_stranded_count(roster) == 1
    assert agent_stranded.surfaced_stranded_count(roster) == 1

    stranded_cache._STRANDED_REPORT_CACHE.set(
        "demo",
        _snapshot(
            _verdict("sase-demo.1", "stranded"),
            _verdict("sase-demo.2", "stranded"),
        ),
        "store-2",
    )
    # A report replacement invalidates the memo even for the same roster.
    assert agent_stranded.surfaced_stranded_count(roster) == 1
    assert (
        agent_stranded.surfaced_stranded_count((*roster, _owner_agent("sase-demo.2")))
        == 2
    )


def test_surfaced_count_memo_keys_on_generation_and_roster_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    app = SimpleNamespace(
        _agents_roster_generation=0, _agents_tribe_assignment_generation=0
    )
    stranded_cache._STRANDED_REPORT_CACHE.set(
        "demo",
        _snapshot(_verdict("sase-demo.1", "stranded")),
        "store-1",
    )
    calls = 0
    real_leaves = agent_stranded.surfaced_stranded_leaves

    def counting(agent: Agent) -> tuple[tuple[str, str], ...]:
        nonlocal calls
        calls += 1
        return real_leaves(agent)

    monkeypatch.setattr(stranded_surface, "surfaced_stranded_leaves", counting)
    roster = [_owner_agent("sase-demo.1")]

    assert agent_stranded.surfaced_stranded_count(roster, app) == 1
    assert calls == 1
    assert agent_stranded.surfaced_stranded_count(roster, app) == 1
    assert calls == 1

    app._agents_roster_generation = 1
    assert agent_stranded.surfaced_stranded_count(roster, app) == 1
    assert calls == 2

    assert (
        agent_stranded.surfaced_stranded_count([_owner_agent("sase-demo.1")], app) == 1
    )
    assert calls == 3


def test_surfaced_count_is_zero_when_no_row_flags_the_backlog() -> None:
    leaves = tuple(_verdict(f"sase-old.{n}", "stranded") for n in range(1, 141))
    stranded_cache._STRANDED_REPORT_CACHE.set("demo", _snapshot(*leaves), "store")
    unrelated = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="unrelated",
        project_file="/tmp/demo/demo.sase",
        status="RUNNING",
        start_time=datetime(2026, 10, 1, 12, 0),
        raw_suffix="unrelated",
        agent_name="unrelated",
    )

    assert agent_stranded.surfaced_stranded_count((unrelated,)) == 0
    assert agent_stranded.stranded_count_for_agents((unrelated,)) == 140
