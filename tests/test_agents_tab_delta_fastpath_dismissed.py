"""Dismissed-snapshot behavior of the delta-scaled worker boundary.

Covers the delta-fastpath phase: a large dismissed snapshot of unrelated
rows must not force the full pipeline, while a genuinely dismissed (or
recovered) incoming row still falls back. The scoped result must equal the
full-pipeline result for the same inputs.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace

from sase.ace.tui.actions.agents._loading_compute import (
    prepare_loaded_agents_worker_boundary,
)
from sase.ace.tui.actions.agents._loading_delta_dismissed import (
    dismissed_lookup_for_snapshot,
)
from sase.ace.tui.actions.agents._loading_delta_scaled import (
    try_scoped_worker_boundary,
)
from sase.ace.tui.models.agent import AgentType
from tests._agents_tab_delta_copy_fast_path_support import annotated_snapshot
from tests._agents_tab_graph_isolation_helpers import row_observation
from tests._agents_tab_realistic_roster import realistic_roster, scalar_deltas

_DISMISSED_SIZE = 80_000


def _large_dismissed_identities() -> set:
    """Build an 80k-identity dismissed snapshot disjoint from the roster."""
    return {
        (AgentType.RUNNING, f"dismissed-{index:05d}", f"20200101{index:06d}")
        for index in range(_DISMISSED_SIZE)
    }


def _large_bundle_snapshot() -> frozenset:
    """Build an 80k-identity bundle snapshot disjoint from the roster."""
    return frozenset(
        (AgentType.RUNNING, f"bundle-{index:05d}", f"20200202{index:06d}")
        for index in range(_DISMISSED_SIZE)
    )


def _presentation(agent) -> dict:
    return row_observation(agent)


def _mixed_snapshot(live, *, cache_query_matches: bool = True):
    from sase.ace.tui.models._agent_tree import project_clan_tree

    live[:] = project_clan_tree(live)
    return annotated_snapshot(live, cache_query_matches=cache_query_matches)


def test_scoped_path_taken_with_large_dismissed_snapshot() -> None:
    live = realistic_roster()
    incoming = scalar_deltas(live, 6)
    snapshot = _mixed_snapshot(live)
    dismissed = _large_dismissed_identities()
    bundle = _large_bundle_snapshot()
    boundary = try_scoped_worker_boundary(
        incoming,
        [],
        dismissed,
        False,
        snapshot,
        dismissed_bundle_snapshot=bundle,
    )
    assert boundary is not None
    published = boundary.prep.filtered_agents
    assert len(published) == len(live)
    changed = next(
        agent for agent in published if agent.identity == incoming[0].identity
    )
    assert changed.status == "PLAN DONE"


def test_genuinely_dismissed_incoming_falls_back() -> None:
    live = realistic_roster()
    incoming = scalar_deltas(live, 1)
    snapshot = _mixed_snapshot(live)
    dismissed = _large_dismissed_identities()
    dismissed.add(incoming[0].identity)
    assert try_scoped_worker_boundary(incoming, [], dismissed, False, snapshot) is None


def test_suffix_matched_incoming_falls_back() -> None:
    live = realistic_roster()
    incoming = scalar_deltas(live, 1)
    target = incoming[0]
    assert target.status != "RUNNING"
    assert target.raw_suffix is not None
    snapshot = _mixed_snapshot(live)
    # Same suffix, different identity: the full pipeline's broad suffix
    # filter would drop the incoming row, so the scoped path must bail.
    dismissed = {
        (AgentType.RUNNING, "some-other-cl", target.raw_suffix),
    }
    assert try_scoped_worker_boundary(incoming, [], dismissed, False, snapshot) is None


def test_recovered_incoming_falls_back() -> None:
    live = realistic_roster()
    incoming = scalar_deltas(live, 1)
    snapshot = _mixed_snapshot(live)
    revived = deepcopy(incoming[0])
    revived._loaded_from_dismissed_bundle = True
    assert (
        try_scoped_worker_boundary(incoming, [revived], set(), False, snapshot) is None
    )


def test_unrelated_loader_dismissals_do_not_bail() -> None:
    from tests._agents_tab_query_helpers import make_agent

    live = realistic_roster()
    incoming = scalar_deltas(live, 1)
    snapshot = _mixed_snapshot(live)
    outsider = make_agent(
        cl_name="dismissed-outsider",
        raw_suffix="20200101000000",
        status="DONE",
    )
    boundary = try_scoped_worker_boundary(incoming, [outsider], set(), False, snapshot)
    assert boundary is not None
    assert boundary.prep.dismissed_agent_objects


def test_scoped_matches_full_with_large_dismissed_snapshot() -> None:
    live = realistic_roster()
    incoming = scalar_deltas(live, 6)
    dismissed = _large_dismissed_identities()
    bundle = _large_bundle_snapshot()
    fast_snapshot = _mixed_snapshot(live)
    fallback_snapshot = _mixed_snapshot(live, cache_query_matches=False)
    fast_boundary = prepare_loaded_agents_worker_boundary(
        incoming,
        [],
        dismissed,
        False,
        fast_snapshot,
        dismissed_bundle_snapshot=bundle,
    )
    fallback_boundary = prepare_loaded_agents_worker_boundary(
        incoming,
        [],
        dismissed,
        False,
        fallback_snapshot,
        dismissed_bundle_snapshot=bundle,
    )
    fast_view = {
        agent.identity: _presentation(agent)
        for agent in fast_boundary.prep.filtered_agents
    }
    fallback_view = {
        agent.identity: _presentation(agent)
        for agent in fallback_boundary.prep.filtered_agents
    }
    assert set(fast_view) == set(fallback_view)
    for identity in fast_view:
        assert fast_view[identity] == fallback_view[identity]


def test_lookup_index_cached_per_snapshot() -> None:
    live = realistic_roster()
    snapshot = _mixed_snapshot(live)
    dismissed = _large_dismissed_identities()
    bundle = _large_bundle_snapshot()
    first = dismissed_lookup_for_snapshot(snapshot, dismissed, bundle, set())
    second = dismissed_lookup_for_snapshot(snapshot, dismissed, bundle, set())
    # Steady-state rebuilds share the cached suffix sets, so building the
    # index stays O(1) no matter how large the dismissed snapshot is.
    assert first.suffixes is second.suffixes
    assert len(first.suffixes) == 2 * _DISMISSED_SIZE


def test_content_search_patch_matches_full_build(tmp_path) -> None:
    from sase.ace.tui.models.agent_content_search import AgentContentSearchCache
    from tests._agents_tab_query_helpers import make_agent

    def _agent_with_prompt(name: str, body: str):
        artifacts = tmp_path / name
        artifacts.mkdir()
        (artifacts / "raw_prompt.md").write_text(body)
        return make_agent(
            cl_name=name,
            raw_suffix="20260918000000",
            status="RUNNING",
            artifacts_dir=str(artifacts),
        )

    first = _agent_with_prompt("alpha", "first prompt body")
    second = _agent_with_prompt("beta", "second prompt body")
    cache = AgentContentSearchCache()
    full = cache.build_index([first, second])
    assert full.get_haystack(first) == "first prompt body"

    alpha_prompt = tmp_path / "alpha" / "raw_prompt.md"
    alpha_prompt.write_text("first prompt body edited")
    # The file cache is keyed by mtime, so pin a newer mtime: a fast
    # rewrite can otherwise land in the same timestamp tick.
    import os as _os

    stat = alpha_prompt.stat()
    _os.utime(alpha_prompt, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
    patched = cache.patch_index(full, [first])
    rebuilt = cache.build_index([first, second])
    assert patched.get_haystack(first) == rebuilt.get_haystack(first)
    assert patched.get_haystack(second) == rebuilt.get_haystack(second)
    assert patched.get_haystack(first) == "first prompt body edited"
