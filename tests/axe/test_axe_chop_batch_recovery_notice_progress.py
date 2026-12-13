"""False-interruption silence, progress-gated resume, and ordinary holds."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.agent.direct_typed_launch import typed_launch_bundle_dir
from sase.agent.launch_admission_store import STARTED_FILENAME, admission_dir
from sase.axe import chop_batch_recovery as recovery
from sase.axe import chop_batch_store
from sase.axe._chop_batch_recovery_shared import (
    batch_progress_count,
    deliver_pending_batch_notices,
    emit_batch_notice,
    pending_interruption_episode,
    prepare_batch_notice,
)
from sase.notifications.store import load_notifications
from tests.axe._test_axe_chop_batch_recovery_shared import (
    manifest,
    recovery_isolated_home,  # noqa: F401
)

_BUNDLE_ID = "bundle-notice-progress"
_BUNDLE_DIGEST = "digest-notice-progress"


def _recovery_notices() -> list[Any]:
    return [
        item
        for item in load_notifications(include_dismissed=True)
        if item.sender == "chop-batch-recovery"
    ]


def _notice_tags() -> list[str]:
    return [tag for item in _recovery_notices() for tag in item.tags]


def _acknowledge(batch_id: str, index: int) -> None:
    chop_batch_store.apply_chop_batch_event(
        "docs", "refresh", batch_id, "begin_dispatch", member_index=index
    )
    chop_batch_store.apply_chop_batch_event(
        "docs", "refresh", batch_id, "acknowledge_launch", member_index=index
    )


def _write_started(
    bundle_id: str,
    digest: str,
    *,
    pid: int,
    identity: str | None = None,
) -> None:
    root = admission_dir(typed_launch_bundle_dir(bundle_id))
    root.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {
        "pid": pid,
        "request_id": bundle_id,
        "plan_digest": digest,
    }
    if identity is not None:
        payload["process_identity"] = identity
    (root / STARTED_FILENAME).write_text(json.dumps(payload), encoding="utf-8")


def _typed_batch(batch_id: str) -> dict[str, Any]:
    batch = manifest(batch_id)
    batch["typed_bundle"] = {
        "bundle_id": _BUNDLE_ID,
        "bundle_digest": _BUNDLE_DIGEST,
    }
    return batch


def _waiting_resume(**_kwargs: Any) -> Any:
    return SimpleNamespace(launches=(), waiting=True, paused=False)


def _fake_launcher_factory() -> Any:
    pids = iter(range(9000, 9100))

    def fake_launcher(
        prompt: str,
        *,
        extra_env: dict[str, str],
        before_agent_spawn: Any = None,
        on_agent_launch_recorded: Any = None,
        pause_requested_fn: Any = None,
        origin: Any = None,
    ) -> Any:
        del prompt, pause_requested_fn, origin
        planned = str(extra_env.get("SASE_AGENT_PLANNED_NAME") or "")
        request = SimpleNamespace(
            name_reservation=SimpleNamespace(agent_name=planned),
            extra_env=extra_env,
        )
        if before_agent_spawn is not None:
            before_agent_spawn(0, 0, request, None)
        record = SimpleNamespace(
            agent_name=planned,
            pid=next(pids),
            workspace_num=1,
            workspace_dir="/tmp/ws",
            project_name="sase",
            workflow_name="fake",
            cl_name="sase",
            timestamp="20261118_120000",
            artifacts_dir="/tmp/artifacts",
        )
        if on_agent_launch_recorded is not None:
            on_agent_launch_recorded(0, 0, record, None)
        return [record]

    return fake_launcher


def test_typed_live_coordinator_stays_silent_and_mirrors_receipt(
    isolated_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    batch_id = "run-typed-live"
    chop_batch_store.create_chop_batch("docs", "refresh", _typed_batch(batch_id))
    _acknowledge(batch_id, 0)
    _write_started(_BUNDLE_ID, _BUNDLE_DIGEST, pid=os.getpid())
    calls = {"n": 0}

    def resume(*_args: Any, **_kwargs: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 3:
            _acknowledge(batch_id, 1)
        return _waiting_resume()

    monkeypatch.setattr("sase.axe.chop_typed_admission.resume_typed_chop_batch", resume)
    monkeypatch.setattr("sase.agent.names.get_active_agent_names", lambda: set())

    for _ in range(5):
        results = recovery.recover_pending_chop_batches("docs", "refresh")
        assert results[0].kind == "blocked"
        assert "typed coordinator" in str(results[0].reason)

    stored = chop_batch_store.load_chop_batch("docs", "refresh", batch_id)
    assert [member["status"] for member in stored["members"]] == [
        "launched",
        "launched",
        "pending",
    ]
    assert calls["n"] == 5
    assert _notice_tags() == []


def test_typed_dead_coordinator_emits_one_episode_then_silence(
    isolated_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    batch_id = "run-typed-dead"
    chop_batch_store.create_chop_batch("docs", "refresh", _typed_batch(batch_id))
    _acknowledge(batch_id, 0)
    _write_started(_BUNDLE_ID, _BUNDLE_DIGEST, pid=1_000_000_007)
    monkeypatch.setattr("sase.agent.names.get_active_agent_names", lambda: set())

    def resume(*_args: Any, **_kwargs: Any) -> Any:
        _write_started(_BUNDLE_ID, _BUNDLE_DIGEST, pid=os.getpid())
        return _waiting_resume()

    monkeypatch.setattr("sase.axe.chop_typed_admission.resume_typed_chop_batch", resume)

    first = recovery.recover_pending_chop_batches("docs", "refresh")
    assert first[0].kind == "blocked"
    for _ in range(4):
        recovery.recover_pending_chop_batches("docs", "refresh")

    tags = _notice_tags()
    assert tags.count("interrupted") == 1
    assert tags.count("resumed") == 1
    assert pending_interruption_episode("docs", "refresh", batch_id) is None


def test_typed_resume_error_leaves_episode_open_until_success(
    isolated_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    batch_id = "run-typed-raise"
    chop_batch_store.create_chop_batch("docs", "refresh", _typed_batch(batch_id))
    _acknowledge(batch_id, 0)
    monkeypatch.setattr("sase.agent.names.get_active_agent_names", lambda: set())
    calls = {"n": 0}

    def resume(*_args: Any, **_kwargs: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("typed resume exploded")
        _acknowledge(batch_id, 1)
        _write_started(_BUNDLE_ID, _BUNDLE_DIGEST, pid=os.getpid())
        return _waiting_resume()

    monkeypatch.setattr("sase.axe.chop_typed_admission.resume_typed_chop_batch", resume)

    first = recovery.recover_pending_chop_batches("docs", "refresh")
    assert first[0].kind == "blocked"
    assert "typed resume exploded" in str(first[0].reason)
    episode = pending_interruption_episode("docs", "refresh", batch_id)
    assert episode is not None
    assert _notice_tags().count("interrupted") == 1
    assert _notice_tags().count("resumed") == 0

    second = recovery.recover_pending_chop_batches("docs", "refresh")
    assert second[0].kind == "blocked"
    assert pending_interruption_episode("docs", "refresh", batch_id) is None
    assert _notice_tags().count("interrupted") == 1
    assert _notice_tags().count("resumed") == 1


def test_ordinary_all_open_members_held_emits_only_hold(
    isolated_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    batch_id = "run-all-held"
    chop_batch_store.create_chop_batch("docs", "refresh", manifest(batch_id))
    monkeypatch.setattr(
        "sase.agent.names.get_active_agent_names",
        lambda: {"job-0", "job-1", "job-2"},
    )

    for _ in range(5):
        recovery.recover_pending_chop_batches(
            "docs",
            "refresh",
            launch_agents_from_cwd_fn=_fake_launcher_factory(),
        )

    tags = _notice_tags()
    assert tags.count("hold") == 1
    assert "interrupted" not in tags
    assert "resumed" not in tags


def test_ordinary_one_launchable_member_emits_episode_and_hold(
    isolated_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    batch_id = "run-one-launchable"
    chop_batch_store.create_chop_batch("docs", "refresh", manifest(batch_id))
    _acknowledge(batch_id, 0)
    monkeypatch.setattr("sase.agent.names.get_active_agent_names", lambda: {"job-1"})

    recovery.recover_pending_chop_batches(
        "docs",
        "refresh",
        launch_agents_from_cwd_fn=_fake_launcher_factory(),
    )

    tags = _notice_tags()
    assert tags.count("interrupted") == 1
    assert tags.count("resumed") == 1
    assert tags.count("hold") == 1
    stored = chop_batch_store.load_chop_batch("docs", "refresh", batch_id)
    assert [member["status"] for member in stored["members"]] == [
        "launched",
        "pending",
        "launched",
    ]


def test_ordinary_launcher_failure_emits_interrupted_without_resumed(
    isolated_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    batch_id = "run-always-fail"
    batch = manifest(batch_id)
    batch["members"] = batch["members"][:2]
    chop_batch_store.create_chop_batch("docs", "refresh", batch)
    _acknowledge(batch_id, 0)
    monkeypatch.setattr("sase.agent.names.get_active_agent_names", lambda: set())

    def fail_launch(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("deterministic launcher refusal")

    for _ in range(3):
        recovery.recover_pending_chop_batches(
            "docs", "refresh", launch_agents_from_cwd_fn=fail_launch
        )

    tags = _notice_tags()
    assert tags.count("interrupted") == 1
    assert "resumed" not in tags
    episode = pending_interruption_episode("docs", "refresh", batch_id)
    assert episode is not None


def test_prepared_resume_intent_waits_for_progress(
    isolated_home: Path,
) -> None:
    batch_id = "run-intent-progress"
    chop_batch_store.create_chop_batch("docs", "refresh", manifest(batch_id))
    stored = chop_batch_store.load_chop_batch("docs", "refresh", batch_id)
    baseline = batch_progress_count(stored)
    episode = emit_batch_notice(
        routine="docs",
        job="refresh",
        batch_id=batch_id,
        event="interrupted",
        launched=0,
        remaining=3,
    )
    prepare_batch_notice(
        routine="docs",
        job="refresh",
        batch_id=batch_id,
        event="resumed",
        launched=0,
        remaining=3,
        episode_id=episode,
        progress_baseline=baseline,
    )
    deliver_pending_batch_notices("docs", "refresh", batch_id)
    assert pending_interruption_episode("docs", "refresh", batch_id) == episode
    assert _notice_tags().count("resumed") == 0

    _acknowledge(batch_id, 0)
    deliver_pending_batch_notices("docs", "refresh", batch_id)
    deliver_pending_batch_notices("docs", "refresh", batch_id)
    assert _notice_tags().count("interrupted") == 1
    assert _notice_tags().count("resumed") == 1
    assert pending_interruption_episode("docs", "refresh", batch_id) is None


def test_prepared_resume_without_baseline_still_delivers(
    isolated_home: Path,
) -> None:
    batch_id = "run-intent-legacy"
    chop_batch_store.create_chop_batch("docs", "refresh", manifest(batch_id))
    episode = emit_batch_notice(
        routine="docs",
        job="refresh",
        batch_id=batch_id,
        event="interrupted",
        launched=0,
        remaining=3,
    )
    prepare_batch_notice(
        routine="docs",
        job="refresh",
        batch_id=batch_id,
        event="resumed",
        launched=0,
        remaining=3,
        episode_id=episode,
    )
    deliver_pending_batch_notices("docs", "refresh", batch_id)
    assert _notice_tags().count("resumed") == 1
    assert pending_interruption_episode("docs", "refresh", batch_id) is None
