"""Tests for the history-based update ETA pure model."""

from __future__ import annotations

from sase.ace._update_runs_model import (
    UpdateRunHistory,
    UpdateRunRecord,
    estimate_run,
    format_target,
    is_foreign_update_run_schema,
    nearest_rank,
    round_up_target,
    update_run_history_from_records,
    update_run_profile,
    update_run_record_from_json,
    update_run_record_to_json,
    update_stage_for,
)


def _record(
    attempt_id: str = "a1",
    *,
    profile: str = "comprehensive-update|sase + agent CLIs",
    duration: float = 300.0,
    finished_at: float = 2000.0,
    stage: str = "apply",
    outcome: str = "success",
) -> UpdateRunRecord:
    return UpdateRunRecord(
        attempt_id=attempt_id,
        profile=profile,
        proc_type="comprehensive-update",
        label="comprehensive update",
        stage=stage,
        started_at=finished_at - duration,
        finished_at=finished_at,
        duration_seconds=duration,
        outcome=outcome,  # type: ignore[arg-type]
    )


def test_profile_key_prefers_cl_name() -> None:
    assert (
        update_run_profile("comprehensive-update", "sase + agent CLIs", "everything")
        == "comprehensive-update|sase + agent CLIs"
    )
    assert (
        update_run_profile("comprehensive-update", "", "everything")
        == "comprehensive-update|everything"
    )


def test_stage_helper_matches_journal() -> None:
    assert update_stage_for("update-preview") == "plan"
    assert update_stage_for("comprehensive-update") == "apply"


def test_codec_round_trip_with_unknown_keys() -> None:
    payload = update_run_record_to_json(_record())
    assert payload is not None
    assert payload["schema"] == 1
    payload["unknown_future"] = {"nested": True}
    assert update_run_record_from_json(payload) == _record()


def test_codec_rejects_malformed_and_foreign() -> None:
    assert update_run_record_from_json(None) is None
    assert update_run_record_from_json({"schema": 2, "future": True}) is None
    assert is_foreign_update_run_schema({"schema": 2})
    assert not is_foreign_update_run_schema({"schema": 1})
    assert update_run_record_from_json({"schema": 1}) is None
    bad = update_run_record_to_json(_record())
    assert bad is not None
    bad["duration_seconds"] = float("inf")
    assert update_run_record_from_json(bad) is None


def test_codec_rejects_invalid_durations() -> None:
    assert update_run_record_to_json(_record(duration=0.0)) is None
    assert update_run_record_to_json(_record(duration=-5.0)) is None
    assert update_run_record_to_json(_record(duration=90000.0)) is None
    assert (
        update_run_record_from_json(
            {**update_run_record_to_json(_record()), "duration_seconds": 0}  # type: ignore[dict-item]
        )
        is None
    )


def test_quantiles_and_rounding_table() -> None:
    assert nearest_rank([6, 7, 8], 0.75) == 8
    assert nearest_rank([6, 7, 10], 0.75) == 10
    assert round_up_target(44) == 45
    assert format_target(44) == "~45s"
    assert round_up_target(372) == 420
    assert format_target(372) == "~7m"
    assert round_up_target(3700) == 3900
    assert format_target(3700) == "~1h05m"
    # Display unit chosen after rounding so 59s reads ~1m.
    assert round_up_target(59) == 60
    assert format_target(59) == "~1m"


def test_estimate_reasons_and_boundaries() -> None:
    assert estimate_run([5.0], 0).reason == "too_few"
    assert estimate_run([10, 11, 50, 51], 0).reason == "too_varied"
    soon = estimate_run([6, 7, 8], 0)
    assert soon.reason == "soon"
    assert soon.raw_p75 == 8
    assert soon.sample_count == 3
    ok = estimate_run([6, 7, 10], 0)
    assert ok.reason == "ok"
    assert ok.raw_p75 == 10
    # Gate before rounding: 8 rounds to 10 but still soon.
    assert round_up_target(8) == 10
    assert estimate_run([6, 7, 8], 0).reason == "soon"


def test_bimodal_fixture() -> None:
    fast = [4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 5, 6, 7, 8]
    samples = fast + [300, 330, 360, 420, 480, 540]
    assert estimate_run(samples, 0).reason == "too_varied"
    late = estimate_run(samples, 13)
    assert late.reason == "ok"
    assert late.raw_p75 == 480
    assert late.sample_count == 6


def test_surviving_count_shrinks_with_elapsed() -> None:
    samples = [10, 20, 30, 40]
    assert estimate_run(samples, 0).sample_count == 4
    assert estimate_run(samples, 15).sample_count == 3
    assert estimate_run(samples, 35).reason == "too_few"


def test_history_selects_newest_20_per_profile() -> None:
    records = [
        _record(f"a{i}", duration=float(100 + i), finished_at=float(1000 + i))
        for i in range(25)
    ]
    # Out-of-order appends still select newest by finish time.
    history = update_run_history_from_records(list(reversed(records)))
    assert len(history.samples("comprehensive-update|sase + agent CLIs")) == 20
    assert history.samples("comprehensive-update|sase + agent CLIs")[0] == 124.0


def test_history_excludes_failed_and_plan() -> None:
    history = update_run_history_from_records(
        [
            _record("ok", duration=100.0),
            _record("bad", duration=100.0, outcome="failed"),
            _record("plan", duration=100.0, stage="plan"),
        ]
    )
    assert history.samples("comprehensive-update|sase + agent CLIs") == (100.0,)
    assert isinstance(history, UpdateRunHistory)
