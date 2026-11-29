"""Mocked artifact-run-prune output-contract tests.

Split from ``tests.test_axe_chop_output_contract_retention``; the original
module re-exports these tests so its import path keeps working.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.chops.builtin import run_builtin_chop
from sase.core.agent_artifact_run_retention_models import (
    AceRunRetentionCounts,
    AceRunRetentionPlan,
)

from tests._axe_chop_output_contract_helpers import (
    assert_configured_aware_timestamp,
    disable_run_prune_notify_floor,  # noqa: F401 (registers the notify-floor fixture)
    isolate_chop_result_file,  # noqa: F401 (registers the result-file isolation fixture)
    retention_empty_shard,
    retention_plan,
    retention_purge_result,
    retention_selected_item,
    write_output_contract_context,
)


def _publish_mod():
    return importlib.import_module("sase.core.agent_artifact_run_prune_publish")


def _capture_upsert(
    monkeypatch: pytest.MonkeyPatch, *, action: str = "created"
) -> list[Any]:
    captured: list[Any] = []
    publish = _publish_mod()

    def upsert(notification: Any, **kwargs: Any) -> SimpleNamespace:
        captured.append((notification, kwargs))
        return SimpleNamespace(action=action, id=notification.id)

    monkeypatch.setattr(publish, "upsert_notification", upsert)
    return captured


def _stub_publish_io(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    last_key: str | None = None,
) -> None:
    publish = _publish_mod()
    monkeypatch.setattr(
        publish,
        "write_snapshot",
        lambda *_args, **_kwargs: (
            "deadbeefdeadbeef",
            tmp_path / "deadbeefdeadbeef.json",
        ),
    )
    monkeypatch.setattr(publish, "_read_last_preview_key", lambda _directory: last_key)
    monkeypatch.setattr(publish, "_write_last_preview_key", lambda *_args: None)
    monkeypatch.setattr(publish, "_live_preview_rows", lambda: [])
    monkeypatch.setattr(publish, "mark_many_dismissed", lambda *_args, **_kwargs: 0)
    monkeypatch.setattr(
        publish,
        "load_project_ref_display_snapshot",
        lambda **_kwargs: SimpleNamespace(
            display_snapshot={"proj": "Pretty Project"},
            label_for_ref=lambda _project: "Pretty Project",
        ),
    )


__all__ = [
    "test_artifact_run_prune_busy_trash_lock_skips_notification",
    "test_artifact_run_prune_emits_noop_summary",
    "test_artifact_run_prune_notifies_when_protection_sources_are_unavailable",
    "test_artifact_run_prune_other_blocked_reason_still_check_error",
    "test_artifact_run_prune_pause_purge_blocked_stays_quiet",
    "test_artifact_run_prune_pause_with_errors_still_check_error",
    "test_artifact_run_prune_publish_failure_still_check_error",
    "test_artifact_run_prune_purge_errors_still_check_error",
    "test_artifact_run_prune_purge_exception_still_check_error",
    "test_artifact_run_prune_purge_index_errors_still_check_error",
    "test_artifact_run_prune_preview_uses_configured_grace_days",
    "test_artifact_run_prune_preview_uses_project_unavailable_label",
    "test_artifact_run_prune_purges_before_plan_and_snapshot",
    "test_artifact_run_prune_supersedes_stale_preview_key",
    "test_artifact_run_prune_treats_store_noop_as_no_notification",
    "test_artifact_run_prune_upserts_actionable_preview_notification",
]


def test_artifact_run_prune_emits_noop_summary(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    script = importlib.import_module("sase.scripts.sase_chop_artifact_run_prune")
    result_path = tmp_path / "result.json"
    context_path = write_output_contract_context(tmp_path, result_path)
    plan = retention_plan()
    monkeypatch.setattr(
        script,
        "collect_ace_run_retention_protections",
        lambda **_kwargs: SimpleNamespace(),
    )
    monkeypatch.setattr(
        script, "plan_ace_run_retention", lambda *_args, **_kwargs: plan
    )
    monkeypatch.setattr(
        script,
        "purge_ace_run_trash",
        lambda *_args, **_kwargs: retention_purge_result(),
    )
    notifications = _capture_upsert(monkeypatch)

    run_builtin_chop("artifact_run_prune", ["--context", str(context_path)])

    out = capsys.readouterr().out
    assert "artifact_run_prune:" in out
    assert "reason=nothing_reclaimable" in out
    result = json.loads(result_path.read_text(encoding="utf-8"))
    assert result["status"] == "no_op"
    assert result["reason"] == "nothing_reclaimable"
    assert result["counters"] == {
        "bytes": 0,
        "candidates": 0,
        "empty_shards": 0,
        "protected": 0,
        "selected": 0,
        "unavailable": 0,
        "purged_batches": 0,
        "restored_runs": 0,
        "freed_bytes": 0,
    }
    assert notifications == []


def test_artifact_run_prune_upserts_actionable_preview_notification(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    script = importlib.import_module("sase.scripts.sase_chop_artifact_run_prune")
    result_path = tmp_path / "result.json"
    context_path = write_output_contract_context(tmp_path, result_path)
    plan = retention_plan(
        selected=(retention_selected_item(tmp_path),),
        empty_shards=(retention_empty_shard(tmp_path),),
        reclaimable_bytes=2048,
    )
    monkeypatch.setattr(
        script,
        "collect_ace_run_retention_protections",
        lambda **_kwargs: SimpleNamespace(),
    )
    monkeypatch.setattr(
        script, "plan_ace_run_retention", lambda *_args, **_kwargs: plan
    )
    monkeypatch.setattr(
        script,
        "purge_ace_run_trash",
        lambda *_args, **_kwargs: retention_purge_result(),
    )
    _stub_publish_io(monkeypatch, tmp_path)
    notifications = _capture_upsert(monkeypatch)

    run_builtin_chop("artifact_run_prune", ["--context", str(context_path)])

    out = capsys.readouterr().out
    assert "selected=1" in out
    assert len(notifications) == 1
    notification, kwargs = notifications[0]
    assert notification.sender == "axe"
    assert notification.action == "ViewReport"
    assert notification.dedup_key.startswith("artifact_run_prune:")
    assert "artifact-retention" in notification.tags
    assert "apply_command" not in notification.action_data
    assert "run_prune_review" in notification.action_data
    assert kwargs["plus_one_timestamp"] == notification.timestamp
    assert_configured_aware_timestamp(notification.timestamp)
    report = json.loads(notification.action_data["report"])
    assert report["title"] == "ACE run pruning preview"
    assert "Pretty Project" in json.dumps(report)
    from sase.core.agent_artifact_run_prune_review import parse_run_prune_review

    review = parse_run_prune_review(notification.action_data)
    assert review is not None
    assert review.counts.selected == 1
    assert kwargs["plus_one_note"] == "Still available: 2.0 KiB across 1 runs."
    result = json.loads(result_path.read_text(encoding="utf-8"))
    assert result["status"] == "ok"


@pytest.mark.parametrize("store_action", ["coalesced", "skipped_dismissed"])
def test_artifact_run_prune_treats_store_noop_as_no_notification(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store_action: str,
) -> None:
    publish = _publish_mod()
    plan = retention_plan(
        selected=(retention_selected_item(tmp_path),), reclaimable_bytes=2048
    )
    _stub_publish_io(monkeypatch, tmp_path)
    _capture_upsert(monkeypatch, action=store_action)

    outcome = publish._publish_locked(plan)

    assert outcome.action == "none"


def test_artifact_run_prune_notifies_when_protection_sources_are_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    script = importlib.import_module("sase.scripts.sase_chop_artifact_run_prune")
    result_path = tmp_path / "result.json"
    context_path = write_output_contract_context(tmp_path, result_path)
    base = retention_plan()
    plan = AceRunRetentionPlan(
        policy=base.policy,
        protections=base.protections,
        selected=base.selected,
        protected=base.protected,
        empty_out_of_range_shards=base.empty_out_of_range_shards,
        counts=AceRunRetentionCounts(2, 0, 0, 2, 0),
        reclaimable_bytes=0,
        sources_unavailable=("beads: unreadable",),
    )
    monkeypatch.setattr(
        script,
        "collect_ace_run_retention_protections",
        lambda **_kwargs: SimpleNamespace(),
    )
    monkeypatch.setattr(
        script, "plan_ace_run_retention", lambda *_args, **_kwargs: plan
    )
    monkeypatch.setattr(
        script,
        "purge_ace_run_trash",
        lambda *_args, **_kwargs: retention_purge_result(),
    )
    _stub_publish_io(monkeypatch, tmp_path)
    notifications = _capture_upsert(monkeypatch)

    run_builtin_chop("artifact_run_prune", ["--context", str(context_path)])

    err = capsys.readouterr().err
    assert "protection source unavailable" in err
    assert len(notifications) == 1
    notification, kwargs = notifications[0]
    assert notification.color == "#D14343"
    assert notification.notes[0] == "ACE run pruning is paused"
    assert kwargs["plus_one_timestamp"] == notification.timestamp
    assert_configured_aware_timestamp(notification.timestamp)
    assert (
        kwargs["plus_one_note"] == "Still paused: 1 protection sources are unreadable."
    )
    result = json.loads(result_path.read_text(encoding="utf-8"))
    assert result["status"] == "no_op"
    assert result["reason"] == "protection_unavailable"


def _run_prune_chop_with(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    plan: AceRunRetentionPlan,
    purge: Any,
    publish: Any = None,
) -> dict[str, Any]:
    script = importlib.import_module("sase.scripts.sase_chop_artifact_run_prune")
    result_path = tmp_path / "result.json"
    context_path = write_output_contract_context(tmp_path, result_path)
    monkeypatch.setattr(
        script,
        "collect_ace_run_retention_protections",
        lambda **_kwargs: SimpleNamespace(),
    )
    monkeypatch.setattr(
        script, "plan_ace_run_retention", lambda *_args, **_kwargs: plan
    )
    if isinstance(purge, Exception):

        def _raise(*_args: Any, **_kwargs: Any) -> Any:
            raise purge

        monkeypatch.setattr(script, "purge_ace_run_trash", _raise)
    else:
        monkeypatch.setattr(
            script, "purge_ace_run_trash", lambda *_args, **_kwargs: purge
        )
    if publish is not None:
        monkeypatch.setattr(script, "publish_run_prune_preview", publish)
    else:
        _stub_publish_io(monkeypatch, tmp_path)
        _capture_upsert(monkeypatch)

    run_builtin_chop("artifact_run_prune", ["--context", str(context_path)])

    return json.loads(result_path.read_text(encoding="utf-8"))


def test_artifact_run_prune_pause_purge_blocked_stays_quiet(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    result = _run_prune_chop_with(
        monkeypatch,
        tmp_path,
        plan=retention_plan(),
        purge=retention_purge_result(blocked_reason="protection_unavailable"),
    )

    assert result["status"] == "no_op"
    assert result["reason"] == "protection_unavailable"


def test_artifact_run_prune_purge_errors_still_check_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    result = _run_prune_chop_with(
        monkeypatch,
        tmp_path,
        plan=retention_plan(),
        purge=retention_purge_result(errors=2),
    )

    assert result["status"] == "check_error"


def test_artifact_run_prune_purge_index_errors_still_check_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    result = _run_prune_chop_with(
        monkeypatch,
        tmp_path,
        plan=retention_plan(),
        purge=retention_purge_result(index_errors=("batch0",)),
    )

    assert result["status"] == "check_error"


def test_artifact_run_prune_other_blocked_reason_still_check_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    result = _run_prune_chop_with(
        monkeypatch,
        tmp_path,
        plan=retention_plan(),
        purge=retention_purge_result(blocked_reason="quarantine_failed"),
    )

    assert result["status"] == "check_error"


def test_artifact_run_prune_purge_exception_still_check_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    result = _run_prune_chop_with(
        monkeypatch,
        tmp_path,
        plan=retention_plan(sources_unavailable=("beads: unreadable",)),
        purge=OSError("trash walk failed"),
    )

    assert result["status"] == "check_error"
    assert result["reason"] == "protection_unavailable"


def test_artifact_run_prune_publish_failure_still_check_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def _raise(_plan: Any) -> Any:
        raise OSError("notification store locked")

    result = _run_prune_chop_with(
        monkeypatch,
        tmp_path,
        plan=retention_plan(sources_unavailable=("beads: unreadable",)),
        purge=retention_purge_result(),
        publish=_raise,
    )

    assert result["status"] == "check_error"
    assert result["reason"] == "protection_unavailable"


def test_artifact_run_prune_pause_with_errors_still_check_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    result = _run_prune_chop_with(
        monkeypatch,
        tmp_path,
        plan=retention_plan(sources_unavailable=("beads: unreadable",)),
        purge=retention_purge_result(blocked_reason="protection_unavailable", errors=1),
    )

    assert result["status"] == "check_error"
    assert result["reason"] == "protection_unavailable"


def test_artifact_run_prune_purges_before_plan_and_snapshot(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    script = importlib.import_module("sase.scripts.sase_chop_artifact_run_prune")
    plan = retention_plan(
        selected=(retention_selected_item(tmp_path),), reclaimable_bytes=2048
    )
    events: list[str] = []
    monkeypatch.setattr(
        script, "collect_ace_run_retention_protections", lambda **_kw: object()
    )
    monkeypatch.setattr(
        script,
        "purge_ace_run_trash",
        lambda *_args, **_kwargs: events.append("purge") or retention_purge_result(),
    )
    monkeypatch.setattr(
        script,
        "plan_ace_run_retention",
        lambda *_args, **_kwargs: events.append("plan") or plan,
    )
    publish = _publish_mod()
    monkeypatch.setattr(
        publish,
        "write_snapshot",
        lambda *_args, **_kwargs: (
            events.append("snapshot")
            or ("deadbeefdeadbeef", tmp_path / "deadbeefdeadbeef.json")
        ),
    )
    monkeypatch.setattr(publish, "_read_last_preview_key", lambda _directory: None)
    monkeypatch.setattr(publish, "_write_last_preview_key", lambda *_args: None)
    monkeypatch.setattr(
        publish,
        "load_project_ref_display_snapshot",
        lambda **_kwargs: SimpleNamespace(
            display_snapshot={"proj": "Pretty Project"},
            label_for_ref=lambda _project: "Pretty Project",
        ),
    )
    monkeypatch.setattr(
        publish,
        "upsert_notification",
        lambda *_args, **_kwargs: (
            events.append("notify") or SimpleNamespace(action="created", id="n1")
        ),
    )
    result_path = tmp_path / "result.json"
    context_path = write_output_contract_context(tmp_path, result_path)

    run_builtin_chop("artifact_run_prune", ["--context", str(context_path)])

    assert events == ["purge", "plan", "snapshot", "notify"]


def test_artifact_run_prune_busy_trash_lock_skips_notification(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    script = importlib.import_module("sase.scripts.sase_chop_artifact_run_prune")
    plan = retention_plan(
        selected=(retention_selected_item(tmp_path),), reclaimable_bytes=2048
    )
    notifications = _capture_upsert(monkeypatch)
    monkeypatch.setattr(
        script, "collect_ace_run_retention_protections", lambda **_kw: object()
    )
    monkeypatch.setattr(
        script,
        "purge_ace_run_trash",
        lambda *_args, **_kwargs: retention_purge_result(blocked_reason="busy"),
    )
    monkeypatch.setattr(
        script, "plan_ace_run_retention", lambda *_args, **_kwargs: plan
    )
    result_path = tmp_path / "result.json"
    context_path = write_output_contract_context(tmp_path, result_path)

    run_builtin_chop("artifact_run_prune", ["--context", str(context_path)])

    assert notifications == []
    result = json.loads(result_path.read_text(encoding="utf-8"))
    assert result["status"] == "no_op"
    assert result["reason"] == "prune_in_progress"


def test_artifact_run_prune_supersedes_stale_preview_key(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    publish = _publish_mod()
    plan = retention_plan(
        selected=(retention_selected_item(tmp_path),), reclaimable_bytes=2048
    )
    _stub_publish_io(monkeypatch, tmp_path, last_key="old-preview")
    captured = _capture_upsert(monkeypatch)

    publish.publish_run_prune_preview(plan)

    assert captured[0][1]["supersedes"] == "old-preview"


def test_artifact_run_prune_preview_uses_configured_grace_days(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    publish = _publish_mod()
    plan = retention_plan(
        selected=(retention_selected_item(tmp_path),), reclaimable_bytes=2048
    )
    monkeypatch.setattr(publish, "get_artifact_retention_trash_grace_days", lambda: 3)
    monkeypatch.setattr(
        publish,
        "load_project_ref_display_snapshot",
        lambda **_kwargs: SimpleNamespace(display_snapshot={"proj": "Pretty Project"}),
    )
    notes = publish._notification_notes(plan)
    assert any("3 days" in note for note in notes)
    assert all("14 days" not in note for note in notes)
    report = publish._preview_report(plan)
    serialized = json.dumps(report.to_dict())
    assert "3 days" in serialized
    assert "14 days" not in serialized


def test_artifact_run_prune_emits_phase_progress_lines(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    script = importlib.import_module("sase.scripts.sase_chop_artifact_run_prune")
    result_path = tmp_path / "result.json"
    context_path = write_output_contract_context(tmp_path, result_path)
    plan = retention_plan()
    monkeypatch.setattr(
        script,
        "collect_ace_run_retention_protections",
        lambda **_kwargs: SimpleNamespace(),
    )
    monkeypatch.setattr(
        script, "plan_ace_run_retention", lambda *_args, **_kwargs: plan
    )
    monkeypatch.setattr(
        script,
        "purge_ace_run_trash",
        lambda *_args, **_kwargs: retention_purge_result(),
    )
    notifications = _capture_upsert(monkeypatch)

    run_builtin_chop("artifact_run_prune", ["--context", str(context_path)])

    out = capsys.readouterr().out
    assert "artifact_run_prune progress: protections done in" in out
    assert "artifact_run_prune progress: trash purge done in" in out
    assert "artifact_run_prune progress: plan done in" in out
    assert "artifact_run_prune progress: publish done in" in out
    assert notifications == []


def test_artifact_run_prune_preview_uses_project_unavailable_label(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    publish = _publish_mod()
    plan = retention_plan(
        selected=(retention_selected_item(tmp_path),), reclaimable_bytes=2048
    )
    monkeypatch.setattr(
        publish,
        "load_project_ref_display_snapshot",
        lambda **_kwargs: SimpleNamespace(display_snapshot={}),
    )
    report = json.dumps(publish._preview_report(plan).to_dict())
    assert "Project unavailable" in report
