"""Follow-up receipts are probed lazily, cached, and trusted only when proven live."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from sase.core.wait_dependency_resolution._index_inflight import (
    inflight_monitor_dirs_for_members,
)
from sase.monitor.delivery_receipts import receiver_launches_for_identity
from tests._agent_names_fixtures import make_agent
from tests._monitor_wait_dependency_helpers import (
    live_receiver_process,
    monitor_handoff_agent_session,
    update_meta,
    write_monitor_done,
    write_receiver_launch_receipt,
)
from tests._monitor_wait_dependency_live_receipt_helpers import (
    FOLLOWUP,
    build_index,
    failed_handoff,
    write_dead_receipt,
    write_live_receipt,
)


@pytest.mark.parametrize(
    "variant",
    [
        "dead_pid",
        "wrong_identity",
        "absent_receipt",
        "remote",
        "missing_name",
    ],
)
def test_unproven_receipt_leaves_failed_monitor_reportable(
    tmp_path: Path,
    variant: str,
) -> None:
    root_dir, monitor_dir = failed_handoff(tmp_path)
    if variant == "dead_pid":
        write_dead_receipt(monitor_dir)
    elif variant == "wrong_identity":
        pid, token = live_receiver_process()
        write_receiver_launch_receipt(
            monitor_dir,
            identity="someone-else",
            pid=pid,
            process_identity=token,
        )
    elif variant == "remote":
        update_meta(monitor_dir, source_machine="apollo")
        write_live_receipt(monitor_dir)
    elif variant == "missing_name":
        update_meta(monitor_dir, monitor_followup_agent=None)
        meta_path = monitor_dir / "agent_meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta.pop("monitor_followup_agent", None)
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        write_monitor_done(monitor_dir, followup_agent=None)
        write_live_receipt(monitor_dir)
    index = build_index(tmp_path)
    session = index.agent_session_candidate("monitor-lane")
    assert session is not None
    assert session.is_failed is True
    assert index.terminal_blocking_artifacts_for_name("monitor-lane") == (
        index.artifacts_by_dir[str(monitor_dir)],
    )
    assert (
        index.fork_source_status({"kind": "agent", "name": "monitor-lane"}).state
        == "resolved"
    )
    del root_dir


def test_index_build_does_not_probe_receipts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _root_dir, monitor_dir = failed_handoff(tmp_path)
    write_live_receipt(monitor_dir)
    calls: list[tuple[str, str | None]] = []

    def boom(artifacts_dir: str | Path, identity: str | None = None) -> list[Any]:
        calls.append((str(artifacts_dir), identity))
        raise AssertionError("receipts must not be read during index construction")

    monkeypatch.setattr(
        "sase.monitor.delivery_receipts.receiver_launches_for_identity",
        boom,
    )
    index = build_index(tmp_path)
    assert calls == []
    assert str(monitor_dir) in index.artifacts_by_dir


def test_receipts_are_cached_and_liveness_is_rechecked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _root_dir, monitor_dir = failed_handoff(tmp_path)
    write_live_receipt(monitor_dir)
    index = build_index(tmp_path)
    real = receiver_launches_for_identity
    calls: list[tuple[str, str | None]] = []

    def counted(artifacts_dir: str | Path, identity: str | None) -> list[Any]:
        calls.append((str(artifacts_dir), identity))
        return real(artifacts_dir, identity)

    monkeypatch.setattr(
        "sase.monitor.delivery_receipts.receiver_launches_for_identity",
        counted,
    )
    assert index.terminal_blocking_artifacts_for_name("monitor-lane") == ()
    assert index.terminal_blocking_artifacts_for_name("monitor-lane") == ()
    assert calls == [(str(monitor_dir), FOLLOWUP)]

    monkeypatch.setattr(
        "sase.monitor.delivery_receipts.receiver_launch_strictly_alive",
        lambda *_args, **_kwargs: False,
    )
    assert index.terminal_blocking_artifacts_for_name("monitor-lane") == (
        index.artifacts_by_dir[str(monitor_dir)],
    )
    extra = make_agent(
        tmp_path,
        "proj",
        "20260813090300",
        "unrelated",
    )
    index.add_scan_record(
        extra,
        json.loads((extra / "agent_meta.json").read_text(encoding="utf-8")),
        project_name="proj",
    )
    assert index._receiver_launch_cache == {}


def test_already_present_successor_skips_receipt_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _root_dir, monitor_dir, successor = monitor_handoff_agent_session(
        tmp_path,
        successor_outcome="completed",
    )
    assert successor is not None
    write_live_receipt(monitor_dir)
    index = build_index(tmp_path)

    def boom(*_args: object, **_kwargs: object) -> list[Any]:
        raise AssertionError("present successor must not probe receipts")

    monkeypatch.setattr(
        "sase.monitor.delivery_receipts.receiver_launches_for_identity",
        boom,
    )
    assert index.is_resolved("monitor-lane")
    assert index.terminal_blocking_artifacts_for_name("monitor-lane") == ()


def test_inflight_helper_skips_remote_and_unrelated(tmp_path: Path) -> None:
    root_dir, monitor_dir = failed_handoff(tmp_path)
    update_meta(monitor_dir, source_machine="apollo")
    write_live_receipt(monitor_dir)
    index = build_index(tmp_path)
    members = tuple(index.artifacts_by_dir.values())
    with patch(
        "sase.monitor.delivery_receipts.receiver_launches_for_identity"
    ) as probe:
        inflight = inflight_monitor_dirs_for_members(
            index, members, kind="session", raw_generation=members
        )
        probe.assert_not_called()
    assert inflight == frozenset()
    del root_dir
