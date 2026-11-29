"""Tests for cached waited-for bead status resolution."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from sase.ace.tui.models.agent_wait_beads import (
    WAIT_BEAD_STATUS_CACHE_MISS,
    _WAIT_BEAD_STATUS_CACHE,
    cached_wait_bead_status_snapshot,
    resolve_wait_bead_statuses,
    should_resolve_wait_bead_statuses,
    warm_wait_bead_statuses,
)
from tests.ace.tui.widgets._agent_display_helpers import make_agent


def _expire_wait_entry(key: tuple[str, str]) -> None:
    _expires_at, value, stamp = _WAIT_BEAD_STATUS_CACHE._entries[key]
    _WAIT_BEAD_STATUS_CACHE._entries[key] = (-1.0, value, stamp)


@pytest.fixture(autouse=True)
def _clear_wait_bead_status_cache() -> Iterator[None]:
    _WAIT_BEAD_STATUS_CACHE.clear()
    yield
    _WAIT_BEAD_STATUS_CACHE.clear()


def test_agent_without_bead_wait_performs_no_store_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    def lookup(_project: str, _bead_ids: list[str]) -> dict[str, str] | None:
        nonlocal calls
        calls += 1
        return {}

    monkeypatch.setattr(
        "sase.ace.tui.models.agent_wait_beads.bead_statuses_for_project",
        lookup,
    )

    assert resolve_wait_bead_statuses(make_agent()) is None
    assert calls == 0


def test_memory_snapshot_distinguishes_cold_cache_miss() -> None:
    agent = make_agent(waiting_for_beads=["sase-1"])

    snapshot = cached_wait_bead_status_snapshot(agent)

    assert snapshot is not None
    entry = snapshot.entry_for("sase-1")
    assert entry is not None
    assert entry.status is None
    assert entry.is_cold is True
    assert snapshot.status_pairs() == (("sase-1", None),)


def test_two_resolves_inside_ttl_use_one_store_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    def lookup(_project: str, bead_ids: list[str]) -> dict[str, str]:
        nonlocal calls
        calls += 1
        return dict.fromkeys(bead_ids, "closed")

    monkeypatch.setattr(
        "sase.ace.tui.models.agent_wait_beads.bead_statuses_for_project",
        lookup,
    )
    agent = make_agent(waiting_for_beads=["sase-1"])

    expected = (("sase-1", "closed"),)
    assert resolve_wait_bead_statuses(agent) == expected
    assert resolve_wait_bead_statuses(agent) == expected
    assert calls == 1


def test_multiple_beads_are_resolved_in_one_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    def lookup(_project: str, bead_ids: list[str]) -> dict[str, str]:
        calls.append(bead_ids)
        return dict.fromkeys(bead_ids, "open")

    monkeypatch.setattr(
        "sase.ace.tui.models.agent_wait_beads.bead_statuses_for_project",
        lookup,
    )
    agent = make_agent(waiting_for_beads=["a", "b", "c"])

    assert resolve_wait_bead_statuses(agent) == (
        ("a", "open"),
        ("b", "open"),
        ("c", "open"),
    )
    assert calls == [["a", "b", "c"]]


def test_unavailable_store_result_is_negatively_cached(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    def lookup(_project: str, _bead_ids: list[str]) -> None:
        nonlocal calls
        calls += 1
        return None

    monkeypatch.setattr(
        "sase.ace.tui.models.agent_wait_beads.bead_statuses_for_project",
        lookup,
    )
    agent = make_agent(waiting_for_beads=["a", "b"])

    expected = (("a", None), ("b", None))
    assert resolve_wait_bead_statuses(agent) == expected
    assert resolve_wait_bead_statuses(agent) == expected
    assert calls == 1


def test_warm_wait_bead_statuses_batches_and_dedupes_by_project(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, list[str]]] = []

    def lookup(project: str, bead_ids: list[str]) -> dict[str, str]:
        calls.append((project, bead_ids))
        return dict.fromkeys(bead_ids, "closed")

    monkeypatch.setattr(
        "sase.ace.tui.models.agent_wait_beads.bead_statuses_for_project",
        lookup,
    )
    first = make_agent(
        project_file="/projects/one/project.sase",
        waiting_for_beads=["a", "b", "a"],
    )
    second = make_agent(
        project_file="/projects/one/project.sase",
        raw_suffix="2",
        waiting_for_beads=["b", "c"],
    )
    other = make_agent(
        project_file="/projects/two/project.sase",
        raw_suffix="3",
        waiting_for_beads=["x"],
    )

    changed = warm_wait_bead_statuses([first, second, other])

    assert calls == [("one", ["a", "b", "c"]), ("two", ["x"])]
    assert changed == {first.identity, second.identity, other.identity}
    assert cached_wait_bead_status_snapshot(second).status_pairs() == (
        ("b", "closed"),
        ("c", "closed"),
    )


def test_warm_wait_bead_statuses_keeps_stale_value_until_revalidated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent = make_agent(waiting_for_beads=["a"])
    _WAIT_BEAD_STATUS_CACHE._entries[("tmp", "a")] = (-1.0, "open", None)

    snapshot = cached_wait_bead_status_snapshot(agent)
    assert snapshot is not None
    assert snapshot.status_pairs() == (("a", "open"),)
    assert should_resolve_wait_bead_statuses(agent) is True

    monkeypatch.setattr(
        "sase.ace.tui.models.agent_wait_beads.bead_statuses_for_project",
        lambda _project, _bead_ids: {"a": "closed"},
    )

    assert warm_wait_bead_statuses([agent]) == {agent.identity}
    assert cached_wait_bead_status_snapshot(agent).status_pairs() == (("a", "closed"),)


def test_warm_wait_bead_statuses_handles_missing_store_as_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent = make_agent(waiting_for_beads=["a"])

    def lookup(_project: str, _bead_ids: list[str]) -> dict[str, str]:
        raise RuntimeError("missing store")

    monkeypatch.setattr(
        "sase.ace.tui.models.agent_wait_beads.bead_statuses_for_project",
        lookup,
    )

    assert warm_wait_bead_statuses([agent]) == {agent.identity}
    snapshot = cached_wait_bead_status_snapshot(agent)
    assert snapshot is not None
    entry = snapshot.entry_for("a")
    assert entry is not None
    assert entry.status is None
    assert entry.is_cold is False


def test_warm_wait_bead_statuses_reports_only_visible_projection_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unchanged = make_agent(raw_suffix="same", waiting_for_beads=["same"])
    removed = make_agent(raw_suffix="removed", waiting_for_beads=["removed"])
    _WAIT_BEAD_STATUS_CACHE._entries[("tmp", "same")] = (-1.0, "closed", None)
    _WAIT_BEAD_STATUS_CACHE._entries[("tmp", "removed")] = (-1.0, "closed", None)

    monkeypatch.setattr(
        "sase.ace.tui.models.agent_wait_beads.bead_statuses_for_project",
        lambda _project, _bead_ids: {"same": "closed"},
    )

    assert warm_wait_bead_statuses([unchanged, removed]) == {removed.identity}
    assert cached_wait_bead_status_snapshot(unchanged).status_pairs() == (
        ("same", "closed"),
    )
    assert cached_wait_bead_status_snapshot(removed).status_pairs() == (
        ("removed", None),
    )


def test_wait_display_source_owns_beads_and_project(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, list[str]]] = []

    def lookup(project: str, bead_ids: list[str]) -> dict[str, str]:
        calls.append((project, bead_ids))
        return dict.fromkeys(bead_ids, "claimed")

    monkeypatch.setattr(
        "sase.ace.tui.models.agent_wait_beads.bead_statuses_for_project",
        lookup,
    )
    root = make_agent(
        project_file="/projects/root/root.sase",
        waiting_for_beads=["root-bead"],
    )
    child = make_agent(
        project_file="/projects/child/child.sase",
        waiting_for_beads=["child-bead"],
    )
    root.wait_display_source = child

    assert resolve_wait_bead_statuses(root) == (("child-bead", "claimed"),)
    assert calls == [("child", ["child-bead"])]


def test_warm_reuses_unchanged_store_across_ttl_without_store_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    def lookup(_project: str, bead_ids: list[str]) -> dict[str, str]:
        nonlocal calls
        calls += 1
        return dict.fromkeys(bead_ids, "open")

    monkeypatch.setattr(
        "sase.ace.tui.models.agent_wait_beads.bead_statuses_for_project",
        lookup,
    )
    agent = make_agent(waiting_for_beads=["a"])

    assert warm_wait_bead_statuses([agent]) == {agent.identity}
    assert calls == 1
    assert should_resolve_wait_bead_statuses(agent) is False

    _expire_wait_entry(("tmp", "a"))
    assert should_resolve_wait_bead_statuses(agent) is True

    assert warm_wait_bead_statuses([agent]) == set()
    assert calls == 1
    assert cached_wait_bead_status_snapshot(agent).status_pairs() == (("a", "open"),)
    assert should_resolve_wait_bead_statuses(agent) is False


def test_warm_rereads_when_store_fingerprint_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tokens = ["tok-1"]

    monkeypatch.setattr(
        "sase.ace.tui.models.agent_wait_beads._wait_project_fingerprint",
        lambda _project: tokens[0],
    )
    calls: list[list[str]] = []

    def lookup(_project: str, bead_ids: list[str]) -> dict[str, str]:
        calls.append(list(bead_ids))
        return dict.fromkeys(bead_ids, "open")

    monkeypatch.setattr(
        "sase.ace.tui.models.agent_wait_beads.bead_statuses_for_project",
        lookup,
    )
    agent = make_agent(waiting_for_beads=["a"])

    assert warm_wait_bead_statuses([agent]) == {agent.identity}
    assert calls == [["a"]]

    _expire_wait_entry(("tmp", "a"))
    tokens[0] = "tok-2"

    monkeypatch.setattr(
        "sase.ace.tui.models.agent_wait_beads.bead_statuses_for_project",
        lambda _project, bead_ids: dict.fromkeys(bead_ids, "closed"),
    )
    assert warm_wait_bead_statuses([agent]) == {agent.identity}
    assert cached_wait_bead_status_snapshot(agent).status_pairs() == (("a", "closed"),)


def test_warm_reads_cold_ids_despite_unchanged_fingerprint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    def lookup(_project: str, bead_ids: list[str]) -> dict[str, str]:
        calls.append(list(bead_ids))
        return dict.fromkeys(bead_ids, "open")

    monkeypatch.setattr(
        "sase.ace.tui.models.agent_wait_beads.bead_statuses_for_project",
        lookup,
    )
    first = make_agent(waiting_for_beads=["a"])
    assert warm_wait_bead_statuses([first]) == {first.identity}
    assert calls == [["a"]]

    _expire_wait_entry(("tmp", "a"))
    second = make_agent(waiting_for_beads=["a", "b"])
    assert warm_wait_bead_statuses([second]) == {second.identity}
    assert calls == [["a"], ["b"]]
    assert cached_wait_bead_status_snapshot(second).status_pairs() == (
        ("a", "open"),
        ("b", "open"),
    )


def test_warm_fingerprint_unknown_fails_open_to_store_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sase.ace.tui.models.agent_wait_beads._wait_project_fingerprint",
        lambda _project: None,
    )
    calls = 0

    def lookup(_project: str, bead_ids: list[str]) -> dict[str, str]:
        nonlocal calls
        calls += 1
        return dict.fromkeys(bead_ids, "open")

    monkeypatch.setattr(
        "sase.ace.tui.models.agent_wait_beads.bead_statuses_for_project",
        lookup,
    )
    agent = make_agent(waiting_for_beads=["a"])

    assert warm_wait_bead_statuses([agent]) == {agent.identity}
    _expire_wait_entry(("tmp", "a"))
    assert warm_wait_bead_statuses([agent]) == set()
    assert calls == 2


def test_warm_missing_store_converges_when_store_appears(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tokens = ["MISSING"]

    monkeypatch.setattr(
        "sase.ace.tui.models.agent_wait_beads._wait_project_fingerprint",
        lambda _project: tokens[0],
    )

    def missing_lookup(_project: str, _bead_ids: list[str]) -> None:
        return None

    monkeypatch.setattr(
        "sase.ace.tui.models.agent_wait_beads.bead_statuses_for_project",
        missing_lookup,
    )
    agent = make_agent(waiting_for_beads=["a"])
    assert warm_wait_bead_statuses([agent]) == {agent.identity}
    assert cached_wait_bead_status_snapshot(agent).status_pairs() == (("a", None),)

    _expire_wait_entry(("tmp", "a"))
    tokens[0] = "tok-new"

    def present_lookup(_project: str, bead_ids: list[str]) -> dict[str, str]:
        return dict.fromkeys(bead_ids, "closed")

    monkeypatch.setattr(
        "sase.ace.tui.models.agent_wait_beads.bead_statuses_for_project",
        present_lookup,
    )
    assert warm_wait_bead_statuses([agent]) == {agent.identity}
    assert cached_wait_bead_status_snapshot(agent).status_pairs() == (("a", "closed"),)


def test_wait_status_cache_cleared_with_entries() -> None:
    _WAIT_BEAD_STATUS_CACHE.set(("tmp", "a"), "open", stamp="tok-1")
    assert _WAIT_BEAD_STATUS_CACHE.get(("tmp", "a")) == "open"
    _WAIT_BEAD_STATUS_CACHE.clear()
    assert _WAIT_BEAD_STATUS_CACHE.get(("tmp", "a")) is WAIT_BEAD_STATUS_CACHE_MISS


def test_wait_status_cache_entries_stay_bounded() -> None:
    for index in range(300):
        _WAIT_BEAD_STATUS_CACHE.set((f"proj-{index}", "bead"), "open", stamp="tok")
    assert len(_WAIT_BEAD_STATUS_CACHE._entries) <= 256
    assert _WAIT_BEAD_STATUS_CACHE.get(("proj-299", "bead")) == "open"
    assert (
        _WAIT_BEAD_STATUS_CACHE.get(("proj-0", "bead")) is WAIT_BEAD_STATUS_CACHE_MISS
    )


def test_warm_cross_batch_stale_entry_is_reread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tokens = ["tok-1"]
    monkeypatch.setattr(
        "sase.ace.tui.models.agent_wait_beads._wait_project_fingerprint",
        lambda _project: tokens[0],
    )
    store: dict[str, str] = {}
    calls: list[list[str]] = []

    def lookup(_project: str, bead_ids: list[str]) -> dict[str, str]:
        calls.append(list(bead_ids))
        return {bead_id: store[bead_id] for bead_id in bead_ids if bead_id in store}

    monkeypatch.setattr(
        "sase.ace.tui.models.agent_wait_beads.bead_statuses_for_project",
        lookup,
    )
    land = make_agent(waiting_for_beads=["a", "b"])

    assert warm_wait_bead_statuses([land]) == {land.identity}
    assert cached_wait_bead_status_snapshot(land).status_pairs() == (
        ("a", None),
        ("b", None),
    )

    tokens[0] = "tok-2"
    store["a"] = "in_progress"
    store["b"] = "in_progress"
    _expire_wait_entry(("tmp", "b"))
    assert warm_wait_bead_statuses([land]) == {land.identity}
    assert calls[-1] == ["b"]

    _expire_wait_entry(("tmp", "a"))
    assert warm_wait_bead_statuses([land]) == {land.identity}
    assert calls[-1] == ["a"]
    assert cached_wait_bead_status_snapshot(land).status_pairs() == (
        ("a", "in_progress"),
        ("b", "in_progress"),
    )


def test_warm_single_agent_resolve_does_not_vouch_for_other_entries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tokens = ["tok-1"]
    monkeypatch.setattr(
        "sase.ace.tui.models.agent_wait_beads._wait_project_fingerprint",
        lambda _project: tokens[0],
    )
    store: dict[str, str] = {}
    calls: list[list[str]] = []

    def lookup(_project: str, bead_ids: list[str]) -> dict[str, str]:
        calls.append(list(bead_ids))
        return {bead_id: store[bead_id] for bead_id in bead_ids if bead_id in store}

    monkeypatch.setattr(
        "sase.ace.tui.models.agent_wait_beads.bead_statuses_for_project",
        lookup,
    )
    both = make_agent(waiting_for_beads=["a", "b"])
    only_b = make_agent(raw_suffix="b-only", waiting_for_beads=["b"])

    assert warm_wait_bead_statuses([both]) == {both.identity}

    tokens[0] = "tok-2"
    store["a"] = "in_progress"
    store["b"] = "in_progress"
    _expire_wait_entry(("tmp", "b"))
    assert resolve_wait_bead_statuses(only_b) == (("b", "in_progress"),)

    _expire_wait_entry(("tmp", "a"))
    _expire_wait_entry(("tmp", "b"))
    calls.clear()
    assert warm_wait_bead_statuses([both]) == {both.identity}
    assert calls == [["a"]]
    assert cached_wait_bead_status_snapshot(both).status_pairs() == (
        ("a", "in_progress"),
        ("b", "in_progress"),
    )


def test_warm_failed_read_is_not_vouched_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sase.ace.tui.models.agent_wait_beads._wait_project_fingerprint",
        lambda _project: "tok-1",
    )
    calls = 0

    def lookup(_project: str, bead_ids: list[str]) -> dict[str, str] | None:
        nonlocal calls
        calls += 1
        if calls == 1:
            return None
        return dict.fromkeys(bead_ids, "in_progress")

    monkeypatch.setattr(
        "sase.ace.tui.models.agent_wait_beads.bead_statuses_for_project",
        lookup,
    )
    agent = make_agent(waiting_for_beads=["a"])

    assert warm_wait_bead_statuses([agent]) == {agent.identity}
    assert cached_wait_bead_status_snapshot(agent).status_pairs() == (("a", None),)

    _expire_wait_entry(("tmp", "a"))
    assert warm_wait_bead_statuses([agent]) == {agent.identity}
    assert calls == 2
    assert cached_wait_bead_status_snapshot(agent).status_pairs() == (
        ("a", "in_progress"),
    )
