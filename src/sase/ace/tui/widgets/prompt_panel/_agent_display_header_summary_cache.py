"""Panel-local cache and freshness policy for detail-header summaries."""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from hashlib import blake2b
from typing import Any, cast

from sase.agent.status_buckets import PRE_RUN_WAIT_STATUSES
from ...models._agent_associated_plan_paths import agent_project_name
from ...models.agent import Agent
from ...models.agent_associated_plan import associated_plan_cache_key
from ._agent_display_state import (
    ALL_DETAIL_CONTEXT_LANES,
    DetailContextLane,
    DetailHeaderSummary,
)


@dataclass(frozen=True)
class DetailHeaderSummaryCacheEntry:
    """Panel-local cached detail-header enrichment."""

    summary: DetailHeaderSummary
    cached_monotonic: float
    associated_plan_key: tuple[object, ...]
    content_token: int
    reservation_checked: bool = False
    questions_key: tuple[tuple[str, str | None], ...] | None = None
    lane_cached_monotonic: Mapping[DetailContextLane, float] = field(
        default_factory=dict
    )
    project: str | None = None


DETAIL_HEADER_SUMMARY_CACHE_MAX_ENTRIES = 256
HINT_DETAIL_HEADER_REFRESH_INTERVAL_SECONDS = 30.0

# No lane keeps the old 1 s blanket cadence; see the module docstring for why
# each lane below gets the cadence it gets. Quiet-tick cost control
# (grade-20261123: header summary 570 ms mean at 2.9/min): same-selection
# revalidation moves from 10 s to 30 s. New selections still resolve
# immediately (no cache entry), so freshness for navigation is preserved.
_LANE_NO_TTL_SECONDS = float("inf")
_LANE_DEFAULT_REFRESH_INTERVAL_SECONDS = 30.0
_LANE_SLOW_TOOLS_REFRESH_INTERVAL_SECONDS = 5.0
_LANE_REFRESH_INTERVAL_SECONDS: dict[DetailContextLane, float] = {
    "wait-beads": _LANE_NO_TTL_SECONDS,
    "slow-tools": _LANE_SLOW_TOOLS_REFRESH_INTERVAL_SECONDS,
    "tool-runs": _LANE_DEFAULT_REFRESH_INTERVAL_SECONDS,
    "plan-bead": _LANE_DEFAULT_REFRESH_INTERVAL_SECONDS,
    "artifacts": _LANE_DEFAULT_REFRESH_INTERVAL_SECONDS,
    "memory": _LANE_DEFAULT_REFRESH_INTERVAL_SECONDS,
    "glossary": _LANE_DEFAULT_REFRESH_INTERVAL_SECONDS,
    "skills": _LANE_DEFAULT_REFRESH_INTERVAL_SECONDS,
    "workspaces": _LANE_DEFAULT_REFRESH_INTERVAL_SECONDS,
    "macros": _LANE_DEFAULT_REFRESH_INTERVAL_SECONDS,
    "page-url": _LANE_DEFAULT_REFRESH_INTERVAL_SECONDS,
    "questions": _LANE_DEFAULT_REFRESH_INTERVAL_SECONDS,
}

# Fields on `DetailHeaderSummary` that belong to each resolution lane, used to
# merge a partial rebuild into a previously cached summary without losing the
# lanes the partial rebuild did not touch. `bead_display` is intentionally
# absent: it is not a lane (see the module docstring) and always takes the
# incoming value.
_LANE_FIELDS: dict[DetailContextLane, tuple[str, ...]] = {
    "plan-bead": ("associated_plan", "phase_bead", "plan_decision_sheet"),
    "artifacts": (
        "artifact_file_paths",
        "delta_entries",
        "linked_delta_groups",
        "artifact_reads",
        "bead_touch_entries",
    ),
    "memory": (
        "memory_reads",
        "memory_version_chips",
        "memory_version_pins",
        "memory_launch_row",
        "memory_launch_pin",
    ),
    "glossary": ("glossary_reads",),
    "skills": ("skill_uses",),
    "workspaces": ("opened_workspaces",),
    "slow-tools": ("slow_tool_sources",),
    "tool-runs": ("tool_run_summary",),
    "macros": ("macros_used",),
    "page-url": ("agent_page_url",),
    "wait-beads": ("wait_bead_statuses", "provisional_model_alias"),
    "questions": ("question_rounds",),
}

# Cheapest-first resolution batches for the streaming worker (bead
# sase-l6.4), derived from the bead sase-l6 trace baseline
# (plans/202608/sase_context_incremental.md). Batch 1 lanes measure ~0 ms
# even cold: `wait-beads` uses row data plus a queued agent's cached metadata,
# `plan-bead` hits `_PLAN_ASSOCIATION_CACHE`, `workspaces` stats marker
# files instead of parsing a log, and `macros`/`page-url` are cheap
# lookups. Batch 2 lanes each parse a multi-MB append-only store on a
# cache miss (~85-210 ms cold per the trace table; near-zero once the
# sibling `stores` phase's snapshot caches are warm) -- still slower than
# batch 1, so they publish separately instead of blocking it. Batch 3
# (`slow-tools`) is pinned to its own 5 s render-tick cadence
# (`_LANE_SLOW_TOOLS_REFRESH_INTERVAL_SECONDS`) and must never block the
# lanes ahead of it. `tool-runs` joins batch 1: an LRU hit costs ~0 ms and
# a miss is one lean indexed SQLite read on the worker thread, so it never
# blocks the lanes around it. `questions` joins batch 1: a handful of
# mtime-cached bundle reads. Every `DetailContextLane` appears in exactly
# one batch; see
# `test_lane_resolution_batches_cover_every_lane_exactly_once`.
LANE_RESOLUTION_BATCHES: tuple[frozenset[DetailContextLane], ...] = (
    frozenset(
        {
            "wait-beads",
            "plan-bead",
            "workspaces",
            "macros",
            "page-url",
            "tool-runs",
            "questions",
        }
    ),
    frozenset({"artifacts", "memory", "glossary", "skills"}),
    frozenset({"slow-tools"}),
)

# Fast-Lane (Batch 1, ~0 ms even cold) vs Slow-Lane (Batches 2+3) split for
# the dual single-flight enrichment executors: PLAN and the other cheap
# lanes never wait behind multi-MB append-only store parses.
FAST_DETAIL_CONTEXT_LANES: frozenset[DetailContextLane] = LANE_RESOLUTION_BATCHES[0]
SLOW_DETAIL_CONTEXT_LANES: frozenset[DetailContextLane] = (
    LANE_RESOLUTION_BATCHES[1] | LANE_RESOLUTION_BATCHES[2]
)


def _detail_header_summary_cache(
    widget: object,
) -> OrderedDict[tuple[Any, ...], DetailHeaderSummaryCacheEntry]:
    cache = getattr(widget, "_agent_detail_header_summary_cache", None)
    if cache is None:
        cache = OrderedDict()
        cast(Any, widget)._agent_detail_header_summary_cache = cache
    return cast(
        OrderedDict[tuple[Any, ...], DetailHeaderSummaryCacheEntry],
        cache,
    )


def get_cached_detail_header_summary(
    widget: object,
    agent: Agent,
) -> DetailHeaderSummary | None:
    """Return a cached detail-header summary for ``agent`` when available."""
    cache = _detail_header_summary_cache(widget)
    entry = cache.get(agent.identity)
    if entry is None:
        return None
    if entry.associated_plan_key != associated_plan_cache_key(agent):
        del cache[agent.identity]
        return None
    cache.move_to_end(agent.identity)
    return entry.summary


def detail_header_summary_cache_key(
    widget: object,
    agent: Agent,
) -> tuple[object, ...] | None:
    """Return a panel-local key for the summary currently used by ``agent``.

    Use the token stored when content was resolved or merged. Equal content
    keeps its token, so hot hint-cache reads never serialize the summary.
    """
    cache = _detail_header_summary_cache(widget)
    entry = cache.get(agent.identity)
    if entry is None:
        return None
    if entry.associated_plan_key != associated_plan_cache_key(agent):
        del cache[agent.identity]
        return None
    cache.move_to_end(agent.identity)
    return (agent.identity, entry.content_token)


def _hint_detail_header_refresh_active(widget: object) -> bool:
    """Return whether the Agents detail is in an active file-hint session."""
    try:
        app = widget.app  # type: ignore[attr-defined]
    except (AttributeError, LookupError):
        return False
    return bool(
        getattr(app, "current_tab", None) == "agents"
        and getattr(app, "_hint_mode_active", False)
    )


def _effective_lane_refresh_interval(
    lane: DetailContextLane,
    *,
    hint_active: bool,
) -> float:
    interval = _LANE_REFRESH_INTERVAL_SECONDS[lane]
    if hint_active:
        return max(interval, HINT_DETAIL_HEADER_REFRESH_INTERVAL_SECONDS)
    return interval


def should_refresh_detail_header_summary(
    widget: object,
    agent: Agent,
) -> frozenset[DetailContextLane]:
    """Return the absent/stale lanes of ``agent``'s cached detail-header summary.

    An empty result means the cached summary is fully fresh and no rebuild is
    needed at all.
    """
    cache = _detail_header_summary_cache(widget)
    entry = cache.get(agent.identity)
    if entry is None:
        return ALL_DETAIL_CONTEXT_LANES
    if entry.associated_plan_key != associated_plan_cache_key(agent):
        del cache[agent.identity]
        return ALL_DETAIL_CONTEXT_LANES
    cache.move_to_end(agent.identity)
    hint_active = _hint_detail_header_refresh_active(widget)
    now = time.monotonic()
    stale_lanes = {
        lane
        for lane in ALL_DETAIL_CONTEXT_LANES
        if lane not in entry.summary.ready_lanes
        or (now - entry.lane_cached_monotonic.get(lane, entry.cached_monotonic))
        >= _effective_lane_refresh_interval(lane, hint_active=hint_active)
    }
    # A settling answer rewrites the gate row with a new `gate_state` while
    # the selection stays put. The key mismatch re-resolves only `questions`
    # through the existing refresh path: the entry (and every other lane's
    # freshness) is kept. Response rewrites that add `policy` after creation
    # are caught by the mtime/size cache on the next 10 s revalidation.
    # Use-site import: `agent_question_rounds` stays out of the TUI startup
    # closure (see `test_tui_app_import_stays_under_startup_budget`).
    from ...models.agent_question_rounds import questions_cache_key

    if entry.questions_key != questions_cache_key(agent):
        stale_lanes.add("questions")
    # The selection may predate the runner writing a queued reservation.
    if agent.status in PRE_RUN_WAIT_STATUSES and not entry.reservation_checked:
        stale_lanes.add("wait-beads")
    return frozenset(stale_lanes)


def merge_detail_header_summary_lanes(
    previous: DetailHeaderSummary,
    incoming: DetailHeaderSummary,
) -> DetailHeaderSummary:
    """Merge ``incoming``'s newly resolved lanes into ``previous``.

    Lanes ``previous`` had ready that ``incoming`` did not (re)resolve keep
    their previously cached values; every other field takes ``incoming``'s
    value, including fields that are not lane-gated (``bead_display``).
    Public (bead sase-l6.4) so the streaming worker can fold each cheapest-
    first batch into a running summary in-thread, independent of the
    widget-cache merge below.
    """
    kept_lanes = previous.ready_lanes - incoming.ready_lanes
    overrides: dict[str, Any] = {
        field_name: getattr(previous, field_name)
        for lane in kept_lanes
        for field_name in _LANE_FIELDS[lane]
    }
    overrides["ready_lanes"] = previous.ready_lanes | incoming.ready_lanes
    previous_tokens = dict(previous.lane_content_tokens)
    incoming_tokens = dict(incoming.lane_content_tokens)
    resolved_lanes = previous.ready_lanes | incoming.ready_lanes
    merged_tokens = {**previous_tokens, **incoming_tokens}
    overrides["lane_content_tokens"] = tuple(
        sorted(
            (lane, merged_tokens[lane])
            for lane in resolved_lanes
            if lane in merged_tokens
        )
    )
    return replace(incoming, **overrides)


def with_detail_header_summary_lane_tokens(
    summary: DetailHeaderSummary,
    lanes: frozenset[DetailContextLane],
    *,
    force: bool = False,
) -> DetailHeaderSummary:
    """Attach semantic lane digests while resolved content is off the UI thread."""
    tokens = dict(summary.lane_content_tokens)
    for lane in lanes:
        if lane in tokens and not force:
            continue
        fields = tuple(
            (field_name, getattr(summary, field_name))
            for field_name in _LANE_FIELDS[lane]
        )
        encoded = repr((lane, fields)).encode("utf-8", errors="replace")
        tokens[lane] = blake2b(encoded, digest_size=16).hexdigest()
    return replace(summary, lane_content_tokens=tuple(sorted(tokens.items())))


def paint_detail_header_summary(
    widget: object,
    agent: Agent,
) -> DetailHeaderSummary | None:
    """Return the summary a detail paint should render for ``agent``.

    Named procs never start detail-header enrichment, so a synthesized
    immediate summary would leave every SASE CONTEXT lane on a permanent
    ``resolving…`` row. They keep the cached-only summary (normally ``None``,
    which renders no SASE CONTEXT section); every other subject gets
    :func:`immediate_detail_header_summary`.
    """
    if agent.is_named_proc:
        return get_cached_detail_header_summary(widget, agent)
    return immediate_detail_header_summary(widget, agent)


def immediate_detail_header_summary(
    widget: object,
    agent: Agent,
) -> DetailHeaderSummary:
    """Zero-I/O summary for the pre-debounce immediate paint (bead sase-l6.5).

    Starts from whatever is already cached for ``agent``, so a lane a prior
    selection or a completed background enrichment already resolved renders
    immediately. On top of that, forces the ``artifacts`` lane ready even
    when nothing is cached yet: ``append_agent_artifacts_lane`` derives its
    commit rows from ``agent_commit_groups``, which parses only in-memory
    ``step_output`` metadata (0.0 ms per the bead sase-l6 trace baseline, no
    disk I/O), so showing it before the debounced worker has resolved the
    lane's delta/artifact-file data is legal under
    ``sase/memory/tui_perf.md`` rule 11. When ``plan-bead`` is not ready, a
    bounded zero-I/O peek at the last resolved plan enrichment fills
    ``associated_plan``, ``phase_bead``, and ``plan_decision_sheet`` on a
    hit; on a cold miss ``plan-bead`` stays pending so SASE CONTEXT renders
    ``PLAN · resolving…``. The result is never written back to the widget's
    summary cache: doing so would tell
    ``should_refresh_detail_header_summary`` that ``artifacts``/``plan-bead``
    are already fresh and delay the real resolution of the data these
    synthesized lanes omit.
    """
    cached = get_cached_detail_header_summary(widget, agent)
    base = (
        cached if cached is not None else DetailHeaderSummary(ready_lanes=frozenset())
    )
    if "plan-bead" not in base.ready_lanes:
        base = _merge_plan_bead_peek(base, agent)
    if "artifacts" in base.ready_lanes:
        return base
    return merge_detail_header_summary_lanes(
        base, DetailHeaderSummary(ready_lanes=frozenset({"artifacts"}))
    )


def _merge_plan_bead_peek(
    base: DetailHeaderSummary,
    agent: Agent,
) -> DetailHeaderSummary:
    """Fold a zero-I/O plan-enrichment peek hit into an immediate summary."""
    from ...models._agent_associated_plan_cache import (
        peek_cached_agent_plan_enrichment,
    )

    try:
        peeked = peek_cached_agent_plan_enrichment(agent)
    except Exception:
        return base
    if peeked is None:
        return base
    if peeked.associated_plan is None and peeked.phase_bead is None:
        # An enrichment that resolved to neither a plan nor a bead carries
        # no first-paint content. Treat it like a miss so genuinely cold
        # rows keep identical document digests (the Main sink dedupes them
        # instead of delivering a transient that would consume a pending
        # Context landing early); the background worker still marks the
        # lane ready once it resolves.
        return base
    incoming = DetailHeaderSummary(
        ready_lanes=frozenset({"plan-bead"}),
        bead_display=base.bead_display,
        phase_bead=peeked.phase_bead,
        associated_plan=peeked.associated_plan,
        plan_decision_sheet=peeked.plan_decision_sheet,
    )
    return merge_detail_header_summary_lanes(base, incoming)


def detail_header_summary_is_complete(summary: DetailHeaderSummary | None) -> bool:
    """Return whether every SASE CONTEXT lane has been attempted at least once.

    A ``None`` summary (nothing cached yet) counts as incomplete. Used to
    decide whether a streamed, partially-resolved summary is safe to treat
    as "done" -- e.g. to allow a hint-mode document to rebuild even while
    the hint input has a typed value (bead sase-l6.4).
    """
    return summary is not None and summary.ready_lanes >= ALL_DETAIL_CONTEXT_LANES


def cache_detail_header_summary(
    widget: object,
    agent: Agent,
    summary: DetailHeaderSummary,
) -> bool:
    """Merge ``summary``'s resolved lanes into ``widget``'s bounded cache.

    Returns True iff the merge advanced the entry's ``content_token`` (i.e.
    visible content actually changed); identical re-merges keep the token
    so repaint coalescing can skip no-op arrivals.
    """
    cache = _detail_header_summary_cache(widget)
    current_plan_key = associated_plan_cache_key(agent)
    now = time.monotonic()
    previous_entry = cache.get(agent.identity)
    merged = with_detail_header_summary_lane_tokens(summary, summary.ready_lanes)
    content_token: int | None = None
    if previous_entry is not None and previous_entry.associated_plan_key == (
        current_plan_key
    ):
        previous_summary = with_detail_header_summary_lane_tokens(
            previous_entry.summary, previous_entry.summary.ready_lanes
        )
        merged = merge_detail_header_summary_lanes(previous_summary, merged)
        if (
            merged.ready_lanes == previous_summary.ready_lanes
            and merged.bead_display == previous_summary.bead_display
            and merged.lane_content_tokens == previous_summary.lane_content_tokens
        ):
            content_token = previous_entry.content_token
    # Use-site import: keep `agent_question_rounds` out of the TUI startup
    # closure (see `test_tui_app_import_stays_under_startup_budget`).
    from ...models.agent_question_rounds import questions_cache_key

    content_changed = content_token is None
    if content_token is None:
        content_token = (
            int(getattr(widget, "_agent_detail_header_content_token", 0)) + 1
        )
        cast(Any, widget)._agent_detail_header_content_token = content_token
    # Only the lanes this call resolved get fresh timestamps: a 5 s
    # `slow-tools` merge must never reset the 30 s `plan-bead` freshness
    # clock, and vice versa.
    lane_cached_monotonic: dict[DetailContextLane, float] = (
        dict(previous_entry.lane_cached_monotonic)
        if previous_entry is not None
        and previous_entry.associated_plan_key == current_plan_key
        else {}
    )
    for lane in summary.ready_lanes:
        lane_cached_monotonic[lane] = now
    new_questions_key: tuple[tuple[str, str | None], ...] | None
    if "questions" in summary.ready_lanes:
        new_questions_key = questions_cache_key(agent)
    elif (
        previous_entry is not None
        and previous_entry.associated_plan_key == current_plan_key
    ):
        new_questions_key = previous_entry.questions_key
    else:
        new_questions_key = None
    cache[agent.identity] = DetailHeaderSummaryCacheEntry(
        summary=merged,
        cached_monotonic=now,
        associated_plan_key=current_plan_key,
        content_token=content_token,
        reservation_checked=(
            agent.status in PRE_RUN_WAIT_STATUSES
            if "wait-beads" in summary.ready_lanes
            else previous_entry is not None and previous_entry.reservation_checked
        ),
        questions_key=new_questions_key,
        lane_cached_monotonic=lane_cached_monotonic,
        project=agent_project_name(agent),
    )
    cache.move_to_end(agent.identity)
    while len(cache) > DETAIL_HEADER_SUMMARY_CACHE_MAX_ENTRIES:
        cache.popitem(last=False)
    return content_changed


def expire_bead_header_lane(widget: object, project: str, bead_id: str) -> None:
    """Make the ``plan-bead`` lane of every agent on one bead due for a refresh.

    The old lane stays on screen until the next refresh replaces it, so the
    panel never falls back to a ``resolving…`` row.
    """
    cache = _detail_header_summary_cache(widget)
    for identity, entry in list(cache.items()):
        bead = entry.summary.phase_bead
        if bead is not None and (entry.project, bead.id) == (project, bead_id):
            cached = {**entry.lane_cached_monotonic, "plan-bead": float("-inf")}
            cache[identity] = replace(
                entry,
                lane_cached_monotonic=cast(Mapping[DetailContextLane, float], cached),
            )


def clear_detail_header_summary_cache(widget: object) -> None:
    """Clear ``widget``'s detail-header enrichment cache if it exists."""
    cache = getattr(widget, "_agent_detail_header_summary_cache", None)
    if cache is not None:
        cache.clear()
