"""Bench exact-delta prep under a large dismissed snapshot.

The delta-fastpath phase replaces the dismissed-bundle bailout with a
cached dismissed-lookup index so 1-16 row exact deltas skip full-corpus
prep. This bench holds that path to p95 < 150 ms with an 80k-identity
dismissed snapshot plus an 80k-identity dismissed-bundle snapshot.

Run with::

    pytest -s -m slow tests/perf/bench_agents_delta_prep_dismissed.py
"""

from __future__ import annotations

import statistics
import time
from dataclasses import replace

import pytest

from sase.ace.tui.actions.agents._loading_compute import (
    prepare_loaded_agents_worker_boundary,
)
from sase.ace.tui.models.agent import AgentType
from tests._agents_tab_delta_copy_fast_path_support import annotated_snapshot
from tests._agents_tab_realistic_roster import realistic_roster, scalar_deltas

pytestmark = pytest.mark.slow

_DISMISSED_SIZE = 80_000
_PREP_BUDGET_S = 0.150
_RUNS = 21
_WARMUP = 3


def _large_dismissed_identities() -> set:
    return {
        (AgentType.RUNNING, f"dismissed-{index:05d}", f"20200101{index:06d}")
        for index in range(_DISMISSED_SIZE)
    }


def _large_bundle_snapshot() -> frozenset:
    return frozenset(
        (AgentType.RUNNING, f"bundle-{index:05d}", f"20200202{index:06d}")
        for index in range(_DISMISSED_SIZE)
    )


def _measure_prep(
    *,
    runs: int = _RUNS,
    warmup: int = _WARMUP,
) -> dict[str, float]:
    from sase.ace.tui.models._agent_tree import project_clan_tree

    live = realistic_roster()
    live[:] = project_clan_tree(live)
    base_snapshot = annotated_snapshot(live)
    dismissed = _large_dismissed_identities()
    bundle = _large_bundle_snapshot()

    def _one_run() -> float:
        # A fresh snapshot object per delta, as production builds one per
        # load, so the lookup index is built once per snapshot here.
        snapshot = replace(base_snapshot, dismissed_agents=set(dismissed))
        incoming = scalar_deltas(live, 6)
        started = time.perf_counter()
        boundary = prepare_loaded_agents_worker_boundary(
            incoming,
            [],
            set(dismissed),
            False,
            snapshot,
            dismissed_bundle_snapshot=bundle,
        )
        elapsed = time.perf_counter() - started
        assert boundary is not None
        assert boundary.prep.filtered_agents
        return elapsed

    for _ in range(warmup):
        _one_run()
    samples = [_one_run() for _ in range(runs)]
    ordered = sorted(samples)
    picks = (
        min(ordered),
        statistics.median(ordered),
        ordered[min(len(ordered) - 1, int(0.95 * len(ordered)))],
        max(ordered),
    )
    return {"min": picks[0], "p50": picks[1], "p95": picks[2], "max": picks[3]}


def test_delta_prep_p95_with_large_dismissed_snapshot() -> None:
    summary = _measure_prep()
    print(
        "delta-prep dismissed-80k "
        f"min={summary['min'] * 1000:.1f}ms "
        f"p50={summary['p50'] * 1000:.1f}ms "
        f"p95={summary['p95'] * 1000:.1f}ms "
        f"max={summary['max'] * 1000:.1f}ms "
        f"budget={_PREP_BUDGET_S * 1000:.0f}ms"
    )
    assert summary["p95"] < _PREP_BUDGET_S, summary


if __name__ == "__main__":
    summary = _measure_prep()
    print(summary)
