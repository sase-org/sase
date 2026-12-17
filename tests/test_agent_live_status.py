"""Compact live-status presentation for show and drain text."""

from __future__ import annotations

from sase.agent._drain_observe import compact_confirmation_text
from sase.agent._restart_observe import DrainLaunchObservation
from sase.agents._live_status import (
    compact_agent_name,
    compact_wait_text,
    format_step_duration_ms,
    live_status_label,
    wait_detail_rows,
)
from sase.integrations._agent_list_entry_models import AgentWaitInfo
from sase.integrations.agent_live_entry import UNAVAILABLE_STATUS
from tests._live_list_entry_helpers import live_entry


def test_live_status_label_falls_back_to_unavailable() -> None:
    assert live_status_label(None) == UNAVAILABLE_STATUS
    assert live_status_label(live_entry(status="WAITING")) == "WAITING"


def test_compact_wait_groups_identical_names_and_shortens_hood() -> None:
    entry = live_entry(
        wait=AgentWaitInfo(
            wait_for=("sase-1yx.8",),
            wait_for_beads=("sase-1yx.8",),
        )
    )
    assert compact_wait_text(entry, context_name="sase-1yx.10") == "waiting for .8"
    rows = wait_detail_rows(entry)
    assert rows == [("Agent", "sase-1yx.8"), ("Bead", "sase-1yx.8")]


def test_compact_wait_suppressed_after_release() -> None:
    entry = live_entry(
        status="RUNNING",
        wait=AgentWaitInfo(wait_for=("sase-1yx.8",), wait_for_beads=("sase-1yx.8",)),
    )
    assert compact_wait_text(entry, context_name="sase-1yx.10") is None
    assert wait_detail_rows(entry) == []


def test_queued_status_shows_rank_hold_and_capacity() -> None:
    entry = live_entry(
        status="QUEUED",
        wait=AgentWaitInfo(
            slot_requested_at="2026-12-17T12:00:00Z",
            runner_slot_queue_position=2,
            runner_slot_queue_size=5,
            held_by="sase-hold",
            runner_capacity_blockers=({"code": "weighted-load"},),
        ),
    )
    assert compact_wait_text(entry) == "queued 2/5 · held by sase-hold · weighted load"
    rows = dict(wait_detail_rows(entry))
    assert rows["Queue"] == "2 of 5"
    assert rows["Hold"] == "sase-hold"
    assert rows["Capacity"] == "weighted load"


def test_ambiguous_hood_suffixes_keep_full_names() -> None:
    assert compact_agent_name("sase-1yx.10", context="other-1yx.10") == "sase-1yx.10"
    assert compact_agent_name("sase-1yx.10", context="sase-1yx.10") == ".10"


def test_confirmation_phrase_matches_incident_shape() -> None:
    observation = DrainLaunchObservation(
        confirmed=True,
        status="WAITING",
        provider="codex",
        summary="relaunched on Codex · waiting for .8",
    )
    body = compact_confirmation_text(
        launched_name="sase-1yx.10",
        observation=observation,
        context_name="sase-1yx.10",
    )
    assert body == ".10 relaunched on Codex · waiting for .8"
    assert f"4/5 · {body}" == "4/5 · .10 relaunched on Codex · waiting for .8"


def test_step_duration_formatting() -> None:
    assert format_step_duration_ms(12) == "12ms"
    assert format_step_duration_ms(1500) == "1.5s"
    assert format_step_duration_ms(12_000) == "12s"
