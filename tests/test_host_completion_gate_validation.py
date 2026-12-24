"""Real compiled-binding coverage for conflicting and malformed gate snapshots."""

from __future__ import annotations

import json
from pathlib import Path

from sase.agent import host_completion
from tests._host_completion_real import (
    assert_pending_cleared,
    bind_named_session,
    gate_meta,
    gated_done,
    reset_index,
    root_turn,
    write_project,
    write_turn,
)


def test_lookup_real_conflicting_and_settling_gate_snapshots(
    monkeypatch, tmp_path: Path
) -> None:
    projects_dir = tmp_path / "projects"
    root_dir = root_turn(projects_dir)
    write_project(projects_dir)
    bind_named_session(monkeypatch, tmp_path, projects_dir, root_dir)

    # Pending metadata paired with an answered done marker must fail closed.
    pending_meta = gate_meta(
        kind="plan",
        state="pending",
        gate_id="conflict-gate",
        notification_id="conflict-notif",
    )
    answered_done = gated_done(
        {
            **gate_meta(
                kind="plan",
                state="answered",
                gate_id="conflict-gate",
                notification_id="conflict-notif",
                stop_status="PLAN APPROVED",
                selected=["approve"],
            ),
            "name": "worker--gate",
        }
    )
    gate_dir = write_turn(
        projects_dir,
        timestamp="20261219102000",
        name="worker--gate",
        agent_session="worker",
        parent_timestamp=root_dir.name,
        extra_meta=pending_meta,
        done=answered_done,
    )
    conflict = host_completion.lookup("worker")
    assert conflict is not None
    assert conflict.verdict == "unknown"
    assert conflict.waiting is False
    assert_pending_cleared(conflict)

    # Conflicting gate kinds across metadata and done marker cannot prove rejection.
    custom_done = gated_done(
        {
            **gate_meta(
                kind="custom",
                state="answered",
                gate_id="conflict-gate",
                notification_id="conflict-notif",
                stop_status="PLAN REJECTED",
                selected=["reject"],
            ),
            "name": "worker--gate",
        }
    )
    (gate_dir / "done.json").write_text(json.dumps(custom_done), encoding="utf-8")
    reset_index(tmp_path)
    kind_conflict = host_completion.lookup("worker")
    assert kind_conflict is not None
    assert kind_conflict.verdict == "unknown"
    assert kind_conflict.waiting is False
    assert_pending_cleared(kind_conflict)

    # Lost metadata paired with an answered done marker must fail closed, not fail.
    write_turn(
        projects_dir,
        timestamp="20261219102000",
        name="worker--gate",
        agent_session="worker",
        parent_timestamp=root_dir.name,
        extra_meta=gate_meta(
            kind="plan",
            state="lost",
            gate_id="conflict-gate",
            notification_id="conflict-notif",
        ),
        done=answered_done,
    )
    reset_index(tmp_path)
    lost_conflict = host_completion.lookup("worker")
    assert lost_conflict is not None
    assert lost_conflict.verdict == "unknown"
    assert lost_conflict.waiting is False
    assert_pending_cleared(lost_conflict)

    # Real _settlement_publish write order: settling meta precedes terminal done.json.
    write_turn(
        projects_dir,
        timestamp="20261219102100",
        name="worker--gate-0",
        agent_session="worker",
        parent_timestamp=root_dir.name,
        extra_meta=gate_meta(
            kind="plan",
            state="settling",
            gate_id="settling-gate",
            notification_id="settling-notif",
            stop_status="TALE APPROVED",
            selected=["approve"],
        ),
        done=gated_done(
            {
                **gate_meta(
                    kind="plan",
                    state="answered",
                    gate_id="settling-gate",
                    notification_id="settling-notif",
                    stop_status="TALE APPROVED",
                    selected=["approve"],
                ),
                "name": "worker--gate-0",
            }
        ),
    )
    reset_index(tmp_path)
    settling = host_completion.lookup("worker")
    assert settling is not None
    assert settling.verdict == "running"
    assert settling.waiting is False
    assert_pending_cleared(settling)

    # Later metadata projection updates a plan failure after done.json landed.
    write_turn(
        projects_dir,
        timestamp="20261219102100",
        name="worker--gate-0",
        agent_session="worker",
        parent_timestamp=root_dir.name,
        extra_meta=gate_meta(
            kind="plan",
            state="answered",
            gate_id="settling-gate",
            notification_id="settling-notif",
            stop_status="PLAN FAILED",
            selected=["approve"],
            followup_outcome="failed",
            followup_error="launch failed",
        ),
    )
    reset_index(tmp_path)
    projected_failure = host_completion.lookup("worker")
    assert projected_failure is not None
    assert projected_failure.verdict == "failed"
    assert projected_failure.outcome == "followup_failed"
    assert_pending_cleared(projected_failure)


def test_lookup_real_status_label_and_selection_validation(
    monkeypatch, tmp_path: Path
) -> None:
    projects_dir = tmp_path / "projects"
    root_dir = root_turn(projects_dir)
    write_project(projects_dir)
    bind_named_session(monkeypatch, tmp_path, projects_dir, root_dir)

    # Actual done-marker shape: status_label only (no gate_stop_status anywhere).
    label_only_meta = gate_meta(
        kind="plan",
        state="answered",
        gate_id="label-gate",
        notification_id="label-notif",
    )
    write_turn(
        projects_dir,
        timestamp="20261219103000",
        name="worker--gate",
        agent_session="worker",
        parent_timestamp=root_dir.name,
        extra_meta=label_only_meta,
        done={
            **gated_done({**label_only_meta, "name": "worker--gate"}),
            "status_label": "PLAN REJECTED",
        },
    )
    rejected = host_completion.lookup("worker")
    assert rejected is not None
    assert rejected.verdict == "failed"
    assert rejected.outcome == "plan_rejected"
    assert_pending_cleared(rejected)

    commit_label_meta = gate_meta(
        kind="plan",
        state="answered",
        gate_id="commit-label-gate",
        notification_id="commit-label-notif",
        selected=["commit"],
    )
    write_turn(
        projects_dir,
        timestamp="20261219103010",
        name="worker--gate-commit",
        agent_session="worker",
        parent_timestamp=root_dir.name,
        extra_meta=commit_label_meta,
        done={
            **gated_done({**commit_label_meta, "name": "worker--gate-commit"}),
            "status_label": "PLAN COMMITTED",
        },
    )
    reset_index(tmp_path)
    committed = host_completion.lookup("worker")
    assert committed is not None
    assert committed.verdict == "unknown"
    assert committed.waiting is False
    assert committed.outcome == "plan_committed"
    assert_pending_cleared(committed)

    # Malformed selections and cross-source conflicts must stay unknown without wait.
    for idx, (meta_sel, done_sel, stop_status) in enumerate(
        [
            (["reject", None], None, "PLAN REJECTED"),
            (["commit", 42], None, "PLAN COMMITTED"),
            (["reject"], ["approve"], "PLAN REJECTED"),
        ],
        start=1,
    ):
        meta = gate_meta(
            kind="plan",
            state="answered",
            gate_id=f"bad-sel-{idx}",
            notification_id=f"bad-sel-notif-{idx}",
            stop_status=stop_status,
            extra={"gate_selected_option_ids": meta_sel},
        )
        done = gated_done({**meta, "name": f"worker--gate-{idx}"})
        if done_sel is None:
            done.pop("gate_selected_option_ids", None)
        else:
            done["gate_selected_option_ids"] = done_sel
        write_turn(
            projects_dir,
            timestamp=f"2026121910310{idx}",
            name=f"worker--gate-{idx}",
            agent_session="worker",
            parent_timestamp=root_dir.name,
            extra_meta=meta,
            done=done,
        )
        reset_index(tmp_path)
        bad = host_completion.lookup("worker")
        assert bad is not None
        assert bad.verdict == "unknown"
        assert bad.waiting is False
        assert_pending_cleared(bad)

    # Subset commit selections, label conflicts, epic commit-only, and custom PLAN FAILED must not match.
    for idx, (kind, stop_status, sel, expected_outcome) in enumerate(
        [
            ("plan", "PLAN COMMITTED", ["commit", "other"], "gated"),
            ("plan", "PLAN APPROVED", ["reject"], "gated"),
            ("epic_plan", "PLAN COMMITTED", ["commit"], "gate_answered"),
            ("custom", "PLAN FAILED", None, "gate_answered"),
        ],
        start=1,
    ):
        meta = gate_meta(
            kind=kind,
            state="answered",
            gate_id=f"scope-gate-{idx}",
            notification_id=f"scope-notif-{idx}",
            stop_status=stop_status,
            selected=sel,
        )
        write_turn(
            projects_dir,
            timestamp=f"2026121910320{idx}",
            name=f"worker--gate-s{idx}",
            agent_session="worker",
            parent_timestamp=root_dir.name,
            extra_meta=meta,
            done=gated_done({**meta, "name": f"worker--gate-s{idx}"}),
        )
        reset_index(tmp_path)
        scoped = host_completion.lookup("worker")
        assert scoped is not None
        assert scoped.verdict == "unknown"
        assert scoped.waiting is False
        assert scoped.outcome == expected_outcome
        assert_pending_cleared(scoped)

    # Both orders of approve + commit settle to waiting.
    for idx, sel in enumerate([["approve", "commit"], ["commit", "approve"]], start=1):
        meta = gate_meta(
            kind="plan",
            state="answered",
            gate_id=f"order-gate-{idx}",
            notification_id=f"order-notif-{idx}",
            stop_status="TALE APPROVED",
            selected=sel,
        )
        write_turn(
            projects_dir,
            timestamp=f"2026121910330{idx}",
            name=f"worker--gate-o{idx}",
            agent_session="worker",
            parent_timestamp=root_dir.name,
            extra_meta=meta,
            done=gated_done({**meta, "name": f"worker--gate-o{idx}"}),
        )
        reset_index(tmp_path)
        approved = host_completion.lookup("worker")
        assert approved is not None
        assert approved.verdict == "unknown"
        assert approved.waiting is True
        assert approved.outcome == "gated"
        assert_pending_cleared(approved)
