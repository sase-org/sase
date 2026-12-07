"""Scan-wire conversion for identity wait targets and bare-wait provenance."""

from __future__ import annotations

from sase.core.agent_scan_wire_conversion import (
    _agent_meta_from_dict,
    _waiting_marker_from_dict,
)
from sase.core.agent_scan_wire_markers_wait_identity import (
    BareWaitWire,
    WaitIdentityTargetWire,
    bare_wait_from_payload,
    wait_identity_targets_from_payload,
)

_ARTIFACT_DIR = "/tmp/projects/sase/artifacts/ace-run/202612/06/20261206205348"


def test_meta_derives_wait_identity_targets_from_artifacts() -> None:
    meta = _agent_meta_from_dict(
        {
            "wait_for_artifacts": [
                {
                    "schema_version": 1,
                    "project_name": "sase",
                    "timestamp": "261206_205348",
                    "artifact_dir": _ARTIFACT_DIR,
                },
                {"name": "planner", "target": "session"},
                {"artifact_dir": _ARTIFACT_DIR, "name": "should-not-win"},
                {"requested": "missing"},
            ]
        }
    )
    assert meta.wait_identity_targets == [
        WaitIdentityTargetWire(
            artifact_dir=_ARTIFACT_DIR,
            project_name="sase",
            timestamp="261206_205348",
        )
    ]


def test_meta_skips_history_only_identity_targets() -> None:
    meta = _agent_meta_from_dict(
        {
            "wait_for_artifacts": [
                {"artifact_dir": "/tmp/live", "name": "live"},
                {
                    "artifact_dir": "/tmp/hist",
                    "name": "hist",
                    "history_only": True,
                },
            ]
        }
    )
    assert meta.wait_identity_targets == [
        WaitIdentityTargetWire(artifact_dir="/tmp/live", name="live")
    ]


def test_explicit_wait_identity_targets_win_over_records() -> None:
    payload = {
        "wait_identity_targets": [{"artifact_dir": "/tmp/explicit", "name": "1ks"}],
        "wait_for_artifacts": [{"artifact_dir": "/tmp/derived", "name": "other"}],
    }
    assert wait_identity_targets_from_payload(payload) == [
        WaitIdentityTargetWire(artifact_dir="/tmp/explicit", name="1ks")
    ]
    meta = _agent_meta_from_dict(payload)
    assert meta.wait_identity_targets == [
        WaitIdentityTargetWire(artifact_dir="/tmp/explicit", name="1ks")
    ]


def test_malformed_wait_identity_targets_are_dropped() -> None:
    meta = _agent_meta_from_dict(
        {
            "wait_identity_targets": [
                {"name": "no-dir"},
                {"artifact_dir": "  "},
                42,
                {"artifact_dir": "/tmp/ok", "requested": "1ks"},
            ]
        }
    )
    assert meta.wait_identity_targets == [
        WaitIdentityTargetWire(artifact_dir="/tmp/ok", requested="1ks")
    ]
    for value in ("/tmp/x", 42, None, {}):
        assert (
            _agent_meta_from_dict(
                {"wait_identity_targets": value}
            ).wait_identity_targets
            == []
        )


def test_wait_identity_targets_are_capped() -> None:
    meta = _agent_meta_from_dict(
        {"wait_for_artifacts": [{"artifact_dir": f"/tmp/t{i}"} for i in range(70)]}
    )
    assert len(meta.wait_identity_targets) == 64
    assert meta.wait_identity_targets[0].artifact_dir == "/tmp/t0"
    assert meta.wait_identity_targets[63].artifact_dir == "/tmp/t63"


def test_waiting_marker_derives_wait_identity_targets() -> None:
    marker = _waiting_marker_from_dict(
        {
            "waiting_for": [],
            "wait_for_artifacts": [
                {
                    "artifact_dir": "/tmp/pred",
                    "project_name": "sase",
                    "timestamp": "261206_205348",
                }
            ],
        }
    )
    assert marker.wait_identity_targets == [
        WaitIdentityTargetWire(
            artifact_dir="/tmp/pred",
            project_name="sase",
            timestamp="261206_205348",
        )
    ]


def test_meta_synthesizes_bare_wait_from_batch_predecessor_context() -> None:
    payload = {
        "batch_predecessor_context": {
            "schema_version": 1,
            "project_name": "sase",
            "timestamp": "261206_205348",
            "artifact_dir": _ARTIFACT_DIR,
            "name": None,
        }
    }
    assert bare_wait_from_payload(payload) == BareWaitWire(
        rule="previous_prompt",
        artifact_dir=_ARTIFACT_DIR,
        project_name="sase",
        timestamp="261206_205348",
    )
    meta = _agent_meta_from_dict(payload)
    assert meta.bare_wait == BareWaitWire(
        rule="previous_prompt",
        artifact_dir=_ARTIFACT_DIR,
        project_name="sase",
        timestamp="261206_205348",
    )


def test_explicit_bare_wait_wins_over_synthesis() -> None:
    payload = {
        "bare_wait": {
            "rule": "latest_named",
            "name": "1ks",
            "artifact_dir": "/tmp/named",
        },
        "batch_predecessor_context": {
            "artifact_dir": "/tmp/pred",
            "name": "1kr",
        },
    }
    assert bare_wait_from_payload(payload) == BareWaitWire(
        rule="latest_named",
        name="1ks",
        artifact_dir="/tmp/named",
    )
    meta = _agent_meta_from_dict(payload)
    assert meta.bare_wait == BareWaitWire(
        rule="latest_named",
        name="1ks",
        artifact_dir="/tmp/named",
    )


def test_malformed_and_unknown_bare_wait_are_dropped() -> None:
    for value in (
        "latest_named",
        42,
        None,
        {"rule": "unknown", "name": "1ks"},
        {"rule": "latest_named"},
        {"rule": "previous_prompt"},
    ):
        assert _agent_meta_from_dict({"bare_wait": value}).bare_wait is None
