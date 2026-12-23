from __future__ import annotations

import argparse
import io
import json

import pytest

from sase.integrations.editor_helpers import handle_editor_helper_bridge
from sase.main.parser import create_parser


@pytest.fixture(autouse=True)
def _empty_editor_helper_bead_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep helper-bridge tests off the live bead stores unless they opt in."""
    monkeypatch.setattr(
        "sase.macro.project_identity.get_known_project_workspaces",
        lambda: {},
    )


def test_parser_accepts_editor_helper_bridge_agent_catalog() -> None:
    args = create_parser().parse_args(["editor", "helper-bridge", "agent-catalog"])

    assert args.command == "editor"
    assert args.editor_subcommand == "helper-bridge"
    assert args.editor_helper_bridge_subcommand == "agent-catalog"


def test_editor_helper_bridge_agent_catalog_is_fresh_and_deduplicated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.agent.running_listing import RunningAgentInfo

    calls = 0

    def list_agents() -> list[RunningAgentInfo]:
        nonlocal calls
        calls += 1
        return [
            RunningAgentInfo(
                name="planner",
                project="sase",
                pid=1,
                model=None,
                provider=None,
                workspace_num=14,
                duration="1m",
                approve=False,
                status="RUNNING",
            ),
            RunningAgentInfo(
                name="planner",
                project="sase-old",
                pid=None,
                model=None,
                provider=None,
                workspace_num=None,
                duration="2m",
                approve=False,
                status="DONE",
            ),
            RunningAgentInfo(
                name="coder",
                project="core",
                pid=None,
                model=None,
                provider=None,
                workspace_num=None,
                duration="2m",
                approve=False,
                status="DONE",
            ),
        ]

    monkeypatch.setattr("sase.agent.running_listing.list_all_agents", list_agents)

    for _ in range(2):
        stdout = io.StringIO()
        stderr = io.StringIO()
        code = handle_editor_helper_bridge(
            argparse.Namespace(editor_helper_bridge_subcommand="agent-catalog"),
            stdin=io.StringIO(json.dumps({"schema_version": 1})),
            stdout=stdout,
            stderr=stderr,
        )

        assert code == 0
        assert stderr.getvalue() == ""
        assert json.loads(stdout.getvalue())["entries"] == [
            {
                "name": "planner",
                "status": "RUNNING",
                "project": "sase",
                "kind": "agent",
                "member_count": 1,
                "detail": "RUNNING · sase",
            },
            {
                "name": "coder",
                "status": "DONE",
                "project": "core",
                "kind": "agent",
                "member_count": 1,
                "detail": "DONE · core",
            },
        ]

    assert calls == 2


def test_editor_helper_bridge_agent_catalog_uses_monitor_member_role(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.agent.running_listing import RunningAgentInfo

    monkeypatch.setattr(
        "sase.agent.running_listing.list_all_agents",
        lambda: [
            RunningAgentInfo(
                name="alpha--0",
                project="sase",
                pid=None,
                model=None,
                provider=None,
                workspace_num=None,
                duration="2m",
                approve=False,
                status="DONE",
                agent_session="alpha",
                agent_session_role="root",
                role_suffix="--0",
                monitor_id="m123",
            ),
            RunningAgentInfo(
                name="alpha--mon",
                project="sase",
                pid=None,
                model=None,
                provider=None,
                workspace_num=None,
                duration="2m",
                approve=False,
                status="MONITORED",
                agent_session="alpha",
                agent_session_role="monitor",
                role_suffix="--mon",
                monitor_id="m123",
            ),
        ],
    )

    stdout = io.StringIO()
    code = handle_editor_helper_bridge(
        argparse.Namespace(editor_helper_bridge_subcommand="agent-catalog"),
        stdin=io.StringIO(json.dumps({"schema_version": 1})),
        stdout=stdout,
        stderr=io.StringIO(),
    )

    assert code == 0
    entries = json.loads(stdout.getvalue())["entries"]
    assert [(entry["kind"], entry["name"]) for entry in entries] == [
        ("agent", "alpha--0"),
        ("monitor", "alpha--mon"),
    ]


def test_editor_helper_bridge_agent_catalog_derives_groups_from_one_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.agent.running_listing import RunningAgentInfo, _RunningAgentListing
    from sase.core.agent_scan_wire import (
        AGENT_SCAN_WIRE_SCHEMA_VERSION,
        AgentArtifactRecordWire,
        AgentArtifactScanOptionsWire,
        AgentArtifactScanStatsWire,
        AgentArtifactScanWire,
        AgentClanContextWire,
        AgentMetaWire,
        DoneMarkerWire,
    )

    def record(
        timestamp: str,
        name: str | None,
        **meta_values: object,
    ) -> AgentArtifactRecordWire:
        artifact_dir = f"/tmp/artifacts/{timestamp}"
        return AgentArtifactRecordWire(
            project_name="sase",
            project_dir="/tmp/sase",
            project_file="/tmp/sase/sase.sase",
            workflow_dir_name="ace-run",
            artifact_dir=artifact_dir,
            timestamp=timestamp,
            agent_meta=(
                AgentMetaWire(name=name, cl_name="change", **meta_values)
                if name is not None
                else None
            ),
            done=DoneMarkerWire(outcome="completed", cl_name="change"),
            has_done_marker=True,
        )

    records = [
        record(
            "20260719010101",
            "old.one",
            agent_clan="squad",
            agent_clan_generation="g1",
        ),
        record(
            "20260719020101",
            "squad.alpha",
            agent_clan="squad",
            agent_clan_generation="g2",
        ),
        record(
            "20260719020102",
            "squad.beta",
            agent_clan="squad",
            agent_clan_generation="g2",
        ),
        record(
            "20260719030101",
            "review--plan",
            agent_session="review",
        ),
        record(
            "20260719030102",
            "review--code",
            agent_session="review",
            parent_timestamp="20260719030101",
        ),
        record("20260719040101", "solo", tribe="writers"),
        record("20260719050101", None),
    ]
    snapshot = AgentArtifactScanWire(
        schema_version=AGENT_SCAN_WIRE_SCHEMA_VERSION,
        projects_root="/tmp/projects",
        options=AgentArtifactScanOptionsWire(),
        stats=AgentArtifactScanStatsWire(),
        records=records,
        clan_context=[
            AgentClanContextWire(
                agent_clan="squad",
                agent_clan_generation="g2",
                clan_tribe="builders",
                clan_tribe_source_launch_timestamp="20260719020000",
                clan_tribe_source_identity="/tmp/omitted-declarer",
            )
        ],
    )

    def info(record: AgentArtifactRecordWire, status: str) -> RunningAgentInfo:
        assert record.agent_meta is not None
        return RunningAgentInfo(
            name=record.agent_meta.name,
            project="sase",
            pid=None,
            model=None,
            provider=None,
            workspace_num=None,
            duration="1m",
            approve=False,
            status=status,
            artifacts_dir=record.artifact_dir,
        )

    listing = _RunningAgentListing(
        [
            info(records[1], "QUEUED"),
            info(records[2], "WAITING"),
            info(records[3], "DONE"),
            info(records[4], "RUNNING"),
            info(records[5], "DONE"),
        ],
        artifact_snapshot=snapshot,
    )
    monkeypatch.setattr("sase.agent.running_listing.list_all_agents", lambda: listing)
    monkeypatch.setattr(
        "sase.core.agent_tribe.load_raw_agent_tribes",
        lambda: {("workflow", "change", "20260719020102"): "ops"},
    )

    stdout = io.StringIO()
    code = handle_editor_helper_bridge(
        argparse.Namespace(editor_helper_bridge_subcommand="agent-catalog"),
        stdin=io.StringIO(json.dumps({"schema_version": 1})),
        stdout=stdout,
        stderr=io.StringIO(),
    )

    assert code == 0
    data = json.loads(stdout.getvalue())
    by_target = {(entry["kind"], entry["name"]): entry for entry in data["entries"]}
    assert data["schema_version"] == 1
    assert by_target[("session", "review")]["member_count"] == 2
    assert by_target[("session", "review")]["detail"] == "session · 2 members"
    assert "documentation" not in by_target[("session", "review")]
    assert by_target[("clan", "squad")] == {
        "name": "squad",
        "kind": "clan",
        "member_count": 2,
        "status": "QUEUED",
        "detail": "clan · 2 members · QUEUED",
    }
    assert by_target[("tribe", "@builders")]["detail"] == "tribe · 1 clan"
    assert by_target[("tribe", "@ops")]["detail"] == "tribe · 1 agent"
    assert by_target[("tribe", "@writers")]["detail"] == "tribe · 1 agent"


def test_editor_helper_bridge_agent_catalog_tolerates_group_derivation_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.agent.running_listing import RunningAgentInfo, _RunningAgentListing
    from sase.core.agent_scan_wire import (
        AGENT_SCAN_WIRE_SCHEMA_VERSION,
        AgentArtifactScanOptionsWire,
        AgentArtifactScanStatsWire,
        AgentArtifactScanWire,
    )

    snapshot = AgentArtifactScanWire(
        schema_version=AGENT_SCAN_WIRE_SCHEMA_VERSION,
        projects_root="/tmp/projects",
        options=AgentArtifactScanOptionsWire(),
        stats=AgentArtifactScanStatsWire(),
    )
    listing = _RunningAgentListing(
        [
            RunningAgentInfo(
                name="planner",
                project="sase",
                pid=None,
                model=None,
                provider=None,
                workspace_num=None,
                duration="1m",
                approve=False,
            )
        ],
        artifact_snapshot=snapshot,
    )
    monkeypatch.setattr("sase.agent.running_listing.list_all_agents", lambda: listing)
    monkeypatch.setattr(
        "sase.integrations._editor_helper_agents._derive_group_entries",
        lambda *_args: (_ for _ in ()).throw(ValueError("legacy metadata")),
    )

    stdout = io.StringIO()
    code = handle_editor_helper_bridge(
        argparse.Namespace(editor_helper_bridge_subcommand="agent-catalog"),
        stdin=io.StringIO(json.dumps({"schema_version": 1})),
        stdout=stdout,
        stderr=io.StringIO(),
    )

    assert code == 0
    entries = json.loads(stdout.getvalue())["entries"]
    assert [(entry["kind"], entry["name"]) for entry in entries] == [
        ("agent", "planner")
    ]


def test_clan_entries_follow_lone_running_member_rule() -> None:
    from sase.integrations._editor_helper_agents import _CatalogMember, _clan_entries

    def member(name: str, status: str, clan: str = "squad") -> _CatalogMember:
        return _CatalogMember(
            name=name,
            artifact_dir=f"/tmp/artifacts/{name}",
            timestamp=f"2026071902010{name[-1]}",
            parent_timestamp=None,
            agent_session=None,
            clan=clan,
            clan_generation="g2",
            clan_tribe=None,
            tribe=None,
            status=status,
        )

    entries, _newest = _clan_entries(
        [member("squad.alpha", "STARTING"), member("squad.beta", "DONE")]
    )
    assert len(entries) == 1
    assert entries[0]["status"] == "STARTING"
    assert entries[0]["detail"].endswith("· STARTING")

    entries, _newest = _clan_entries(
        [member("squad.alpha", "RUNNING"), member("squad.beta", "FAILED")]
    )
    assert entries[0]["status"] == "FAILED"

    entries, _newest = _clan_entries(
        [member("squad.alpha", "RUNNING"), member("squad.beta", "RUNNING")]
    )
    assert entries[0]["status"] == "RUNNING"

    entries, _newest = _clan_entries(
        [member("squad.alpha", "HIJACKED"), member("squad.beta", "RUNNING")]
    )
    assert entries[0]["status"] == "HIJACKED"
    assert entries[0]["detail"] == "clan · 2 members · HIJACKED"


def _squad_status(
    monkeypatch: pytest.MonkeyPatch,
    *members: tuple[dict[str, object], dict[str, object] | None],
) -> str:
    """Return the ``squad`` clan status from ``(record, listing)`` member facts.

    A ``None`` listing leaves that member's record out of the agent listing.
    """
    from sase.agent.running_listing import RunningAgentInfo, _RunningAgentListing
    from sase.core.agent_scan_wire import (
        AGENT_SCAN_WIRE_SCHEMA_VERSION,
        AgentArtifactRecordWire,
        AgentArtifactScanOptionsWire,
        AgentArtifactScanStatsWire,
        AgentArtifactScanWire,
        AgentMetaWire,
    )
    from sase.integrations._editor_helper_agents import agent_catalog_response

    records = []
    infos = []
    for index, (record, listing) in enumerate(members):
        timestamp = f"2026071902010{index}"
        name = f"squad.m{index}"
        artifact_dir = f"/tmp/artifacts/{timestamp}"
        done = record.pop("done", None)
        records.append(
            AgentArtifactRecordWire(
                project_name="sase",
                project_dir="/tmp/sase",
                project_file="/tmp/sase/sase.sase",
                workflow_dir_name="ace-run",
                artifact_dir=artifact_dir,
                timestamp=timestamp,
                agent_meta=AgentMetaWire(
                    name=name,
                    cl_name="change",
                    agent_clan="squad",
                    agent_clan_generation="g2",
                    **record,
                ),
                done=done,
                has_done_marker=done is not None,
            )
        )
        if listing is not None:
            infos.append(
                RunningAgentInfo(
                    name=name,
                    project="sase",
                    pid=None,
                    model=None,
                    provider=None,
                    workspace_num=None,
                    duration="1m",
                    approve=False,
                    artifacts_dir=artifact_dir,
                    **listing,
                )
            )
    snapshot = AgentArtifactScanWire(
        schema_version=AGENT_SCAN_WIRE_SCHEMA_VERSION,
        projects_root="/tmp/projects",
        options=AgentArtifactScanOptionsWire(),
        stats=AgentArtifactScanStatsWire(),
        records=records,
    )
    agents = _RunningAgentListing(infos, artifact_snapshot=snapshot)
    monkeypatch.setattr("sase.agent.running_listing.list_all_agents", lambda: agents)
    monkeypatch.setattr("sase.core.agent_tribe.load_raw_agent_tribes", lambda: {})

    entries = agent_catalog_response({"schema_version": 1})["entries"]
    return next(entry["status"] for entry in entries if entry["kind"] == "clan")


_RUNNING_MEMBER: tuple[dict[str, object], dict[str, object]] = (
    {},
    {"status": "RUNNING"},
)


def test_clan_catalog_keeps_listed_custom_stopped_label(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = ({}, {"status": "UPDATE SASE?", "status_bucket": "Stopped"})

    assert _squad_status(monkeypatch, gate, _RUNNING_MEMBER) == "UPDATE SASE?"


@pytest.mark.parametrize("label", ["QUESTION", "WAITING INPUT"])
def test_clan_catalog_reads_live_monitor_label_as_running(
    monkeypatch: pytest.MonkeyPatch, label: str
) -> None:
    monitor = (
        {"agent_session_role": "monitor", "role_suffix": "--mon"},
        {
            "status": label,
            "status_bucket": "Running",
            "monitor_start_status": label,
            "monitor_stop_status": "ANSWERED",
            "monitor_state": "running",
        },
    )
    gate = ({}, {"status": "UPDATE SASE?", "status_bucket": "Stopped"})

    assert _squad_status(monkeypatch, monitor, gate) == "UPDATE SASE?"
    assert _squad_status(monkeypatch, monitor, _RUNNING_MEMBER) == "RUNNING"


def test_clan_catalog_ignores_unlisted_settled_interrupted_monitor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.core.agent_scan_wire import DoneMarkerWire
    from sase.core.agent_scan_wire_agent_session_turn import AgentSessionTurnWire

    monitor = (
        {
            "agent_session_role": "monitor",
            "role_suffix": "--mon",
            "agent_session_turn": AgentSessionTurnWire(
                kind="monitor",
                id="m1",
                state="completed",
                start_status="WATCHING",
                stop_status="INTERRUPTED",
            ),
            "done": DoneMarkerWire(outcome="monitored", cl_name="change"),
        },
        None,
    )

    assert _squad_status(monkeypatch, monitor, _RUNNING_MEMBER) == "RUNNING"
