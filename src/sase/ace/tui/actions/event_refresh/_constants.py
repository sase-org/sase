"""Constants shared by sase's TUI event refresh handlers."""

from __future__ import annotations

from sase.agent.status_buckets import (
    ACTIVE_PLAN_HANDOFF_STATUSES,
    PENDING_PLAN_REVIEW_STATUSES,
)
from sase.legacy_xprompt_names import (
    LEGACY_MACROS_FILENAME,
    LEGACY_RAW_XPROMPT_FILENAME,
    MACROS_FILENAME,
    RAW_PROMPT_FILENAME,
)

# Slow sanity-refresh floor: even when the inotify watcher is active and
# every dirty flag is clear we still reconcile on this interval as a
# safety net for missed events (NFS, container bind-mount edge cases,
# etc.). ``sase tui -s/--sanity-refresh-interval`` overrides it per session.
FULL_SANITY_REFRESH_SECONDS = 300.0
PROMPT_INPUT_DEFER_SECONDS = 0.25
# Minimum spacing between successive ``_load_agents_async`` calls from the
# auto-refresh tick. The loader is the dominant cost on every refresh, so
# this floor caps the worst case to one load per window regardless of how
# often the dirty flag is re-armed by inotify. Sanity refreshes bypass it.
AGENTS_LOAD_MIN_INTERVAL_SECONDS = 5.0
AGENT_ARTIFACT_DELTA_QUEUE_LIMIT = 256
EXPECTED_AGENT_ARTIFACT_DELETION_TTL_SECONDS = 30.0

# Loader-visible marker files the Agents watcher treats as roster-changing.
# Keep in sync with MARKER_FILES in
# crates/sase_core/src/agent_scan/index/record_summary.rs plus
# finalizer_result.json / finalizer_plan.json from
# crates/sase_core/src/agent_scan/host_completion.rs. retry_state.json is
# TUI-only. Pin the scanner set in tests until sase_core_rs exports it.
_AGENTS_RELEVANT_ARTIFACT_MARKERS = frozenset(
    {
        "agent_meta.json",
        "done.json",
        "finalizer_plan.json",
        "finalizer_result.json",
        MACROS_FILENAME,
        "pending_question.json",
        "plan_path.json",
        RAW_PROMPT_FILENAME,
        LEGACY_RAW_XPROMPT_FILENAME,
        "retry_state.json",
        "running.json",
        "waiting.json",
        "workflow_state.json",
        LEGACY_MACROS_FILENAME,
    }
)
_LIVE_REPLY_ARTIFACT_NAMES = frozenset(
    {
        "live_reply.md",
        "live_reply_timestamps.jsonl",
    }
)

_LIVE_FILE_REFRESH_STATUSES = frozenset(
    {
        "RUNNING",
        "WAITING",
        "QUEUED",
        "WAITING INPUT",
        *PENDING_PLAN_REVIEW_STATUSES,
        *ACTIVE_PLAN_HANDOFF_STATUSES,
        "QUESTION",
        "ANSWERED",
        "RETRYING",
        "RESTARTING",
    }
)
