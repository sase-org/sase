"""Loader tests for identity wait targets and bare-wait provenance."""

from __future__ import annotations

import json
from pathlib import Path

from sase.ace.tui.models._loaders._compact_meta_enrichment import (
    enrich_agent_from_compact_meta,
)
from sase.ace.tui.models._loaders._meta_enrichment import (
    enrich_agent_from_meta,
    enrich_agent_from_meta_wire,
)
from sase.core.agent_scan_list_wire import (
    AgentArtifactListMetaWire,
    AgentArtifactListWaitingWire,
)
from sase.core.agent_scan_wire import WaitingMarkerWire
from sase.core.agent_scan_wire_conversion import _agent_meta_from_dict
from sase.core.agent_scan_wire_markers_wait_identity import (
    BareWaitWire,
    WaitIdentityTargetWire,
)
from tests._enrich_agent_helpers import make_agent

_ARTIFACT_DIR = "/tmp/projects/sase/artifacts/ace-run/202612/06/20261206205348"

_ONE_KT_META = {
    "wait_for": [],
    "wait_for_artifacts": [
        {
            "schema_version": 1,
            "project_name": "sase",
            "timestamp": "261206_205348",
            "artifact_dir": _ARTIFACT_DIR,
        }
    ],
    "batch_predecessor_context": {
        "schema_version": 1,
        "project_name": "sase",
        "timestamp": "261206_205348",
        "artifact_dir": _ARTIFACT_DIR,
        "name": None,
    },
}

_EXPECTED_TARGET = WaitIdentityTargetWire(
    artifact_dir=_ARTIFACT_DIR,
    project_name="sase",
    timestamp="261206_205348",
)
_EXPECTED_BARE_WAIT = BareWaitWire(
    rule="previous_prompt",
    artifact_dir=_ARTIFACT_DIR,
    project_name="sase",
    timestamp="261206_205348",
)


def test_nameless_1kt_fixture_yields_identity_target_and_previous_prompt(
    tmp_path: Path,
) -> None:
    (tmp_path / "agent_meta.json").write_text(json.dumps(_ONE_KT_META))
    (tmp_path / "waiting.json").write_text(json.dumps({"waiting_for": []}))

    filesystem = make_agent()
    enrich_agent_from_meta(filesystem, str(tmp_path))
    assert filesystem.wait_identity_targets == [_EXPECTED_TARGET]
    assert filesystem.bare_wait == _EXPECTED_BARE_WAIT

    wire = make_agent()
    enrich_agent_from_meta_wire(
        wire,
        _agent_meta_from_dict(_ONE_KT_META),
        WaitingMarkerWire(waiting_for=[]),
        None,
    )
    assert wire.wait_identity_targets == [_EXPECTED_TARGET]
    assert wire.bare_wait == _EXPECTED_BARE_WAIT

    compact = make_agent()
    enrich_agent_from_compact_meta(
        compact,
        AgentArtifactListMetaWire(
            wait_identity_targets=[_EXPECTED_TARGET],
            bare_wait=_EXPECTED_BARE_WAIT,
        ),
        AgentArtifactListWaitingWire(waiting_for=[]),
    )
    assert compact.wait_identity_targets == [_EXPECTED_TARGET]
    assert compact.bare_wait == _EXPECTED_BARE_WAIT


def test_explicit_latest_named_bare_wait_round_trips(tmp_path: Path) -> None:
    latest = BareWaitWire(
        rule="latest_named",
        name="1ks",
        artifact_dir="/tmp/named",
        project_name="sase",
        timestamp="261206_210000",
    )
    payload = {
        "bare_wait": {
            "rule": "latest_named",
            "name": "1ks",
            "artifact_dir": "/tmp/named",
            "project_name": "sase",
            "timestamp": "261206_210000",
        },
        "wait_for_artifacts": [
            {
                "artifact_dir": "/tmp/named",
                "name": "1ks",
                "project_name": "sase",
                "timestamp": "261206_210000",
            }
        ],
    }
    (tmp_path / "agent_meta.json").write_text(json.dumps(payload))

    filesystem = make_agent()
    enrich_agent_from_meta(filesystem, str(tmp_path))
    assert filesystem.bare_wait == latest
    assert filesystem.wait_identity_targets == [
        WaitIdentityTargetWire(
            artifact_dir="/tmp/named",
            name="1ks",
            project_name="sase",
            timestamp="261206_210000",
        )
    ]

    wire = make_agent()
    enrich_agent_from_meta_wire(wire, _agent_meta_from_dict(payload), None, None)
    assert wire.bare_wait == latest
    assert wire.wait_identity_targets == filesystem.wait_identity_targets


def test_waiting_json_identity_targets_override_meta(tmp_path: Path) -> None:
    (tmp_path / "agent_meta.json").write_text(
        json.dumps(
            {"wait_for_artifacts": [{"artifact_dir": "/tmp/meta", "name": "meta"}]}
        )
    )
    (tmp_path / "waiting.json").write_text(
        json.dumps(
            {
                "waiting_for": [],
                "wait_for_artifacts": [
                    {"artifact_dir": "/tmp/waiting", "name": "waiting"}
                ],
            }
        )
    )

    agent = make_agent()
    enrich_agent_from_meta(agent, str(tmp_path))
    assert agent.wait_identity_targets == [
        WaitIdentityTargetWire(artifact_dir="/tmp/waiting", name="waiting")
    ]
