"""Tribe-panel summary snapshot structure, labels, and digests."""

from __future__ import annotations

import pytest

import sase.ace.tui.models.tribe_display as tribe_display
from sase.ace.tui.models._agent_tree import project_clan_tree
from sase.ace.tui.models.agent import Agent
from sase.ace.tui.models.agent_tribe_summary import (
    build_agent_tribe_summary_snapshot,
    _tribe_panel_identity,
)
from sase.core.agent_identity_facade import (
    AgentIdentitySnapshot,
    AgentOwnerIdentity,
)

from ._agent_tribe_summary_helpers import NOW, make_agent


def _mixed_roots() -> tuple[list[Agent], dict[str, Agent]]:
    clan_member = make_agent(
        "research.failed",
        "FAILED",
        start_minute=0,
        clan="research",
        generation="gen-1",
    )
    clan_member.error_message = "Build failed\nfull diagnostic"
    clan_member.output_variables = {
        "report": {
            "passed": True,
            "files": ["a.py", "b.py"],
        }
    }
    clan_container = project_clan_tree([clan_member])[0]

    agent_session_root = make_agent(
        "build--plan",
        "RUNNING",
        start_minute=5,
        agent_session="build",
        role="plan",
    )
    agent_session_child = make_agent(
        "build--code",
        "WAITING",
        start_minute=10,
        agent_session="build",
        role="code",
        parent=agent_session_root.raw_suffix,
    )
    agent_session_child.activity = "waiting on review"
    agent_session_root.followup_agents = [agent_session_child]

    standalone = make_agent("standalone", "DONE", start_minute=20)
    standalone.step_output = {"meta_release_notes": "ready\nfull notes"}
    return [clan_container, agent_session_root, agent_session_child, standalone], {
        "clan": clan_container,
        "clan_member": clan_member,
        "session": agent_session_root,
        "agent_session_child": agent_session_child,
        "standalone": standalone,
    }


def test_snapshot_preserves_mixed_unit_order_and_aggregates_loaded_rows() -> None:
    roots, rows = _mixed_roots()

    snapshot = build_agent_tribe_summary_snapshot(
        "epic",
        roots,
        panel_collapsed=True,
        unread_ids={rows["standalone"].identity},
        marked_ids={rows["agent_session_child"].identity},
        now=NOW,
    )

    assert snapshot.container_identity == _tribe_panel_identity("epic")
    assert snapshot.label == "▲ @epic"
    assert snapshot.panel_collapsed is True
    assert [unit.kind for unit in snapshot.units] == ["clan", "session", "agent"]
    assert [unit.label for unit in snapshot.units] == [
        "research",
        "build",
        "standalone",
    ]
    assert snapshot.clan_count == 1
    assert snapshot.session_count == 1
    assert snapshot.lane_count == 3
    assert snapshot.nested_count == 2
    assert snapshot.runtime_span == "1h"
    assert snapshot.counts.failed == 1
    assert snapshot.counts.running == 1
    assert snapshot.counts.unread == 1
    assert snapshot.units[1].is_marked is True
    assert snapshot.units[2].is_unread is True
    assert [child.label for child in snapshot.units[1].children] == ["--code"]
    assert [entry.preview for entry in snapshot.errors] == ["Build failed"]
    assert [entry.name for entry in snapshot.output_variables] == ["report"]
    assert snapshot.output_variables[0].value == {
        "passed": True,
        "files": ["a.py", "b.py"],
    }
    assert [entry.name for entry in snapshot.workflow_variables] == ["Release Notes"]


def test_attention_digest_and_default_identity_use_unit_statuses() -> None:
    roots, _rows = _mixed_roots()
    snapshot = build_agent_tribe_summary_snapshot(
        None,
        roots,
        panel_collapsed=False,
        now=NOW,
    )

    assert snapshot.label == "⌂ @default"
    assert snapshot.container_identity == ("panel", None)
    assert snapshot.panel_collapsed is False
    assert [(entry.unit_label, entry.preview) for entry in snapshot.attention] == [
        ("research", "Build failed")
    ]


def test_machine_qualified_children_compact_against_presented_containers() -> None:
    identity = AgentIdentitySnapshot(
        AgentOwnerIdentity("alice", "athena"),
        ("athena", "zeus"),
    )
    local_clan_member = make_agent(
        "athena.research.worker",
        "DONE",
        start_minute=0,
        clan="athena.research",
        generation="local",
    )
    foreign_clan_member = make_agent(
        "zeus.review.peer",
        "DONE",
        start_minute=1,
        clan="zeus.review",
        generation="foreign",
    )
    agent_session_root = make_agent(
        "athena.build--plan",
        "RUNNING",
        start_minute=2,
        agent_session="athena.build",
        role="plan",
    )
    agent_session_child = make_agent(
        "athena.build--code",
        "WAITING",
        start_minute=3,
        agent_session="athena.build",
        role="code",
        parent=agent_session_root.raw_suffix,
    )
    agent_session_root.followup_agents = [agent_session_child]

    projected = project_clan_tree(
        [
            local_clan_member,
            foreign_clan_member,
            agent_session_root,
            agent_session_child,
        ]
    )
    for agent in projected:
        agent.refresh_presented_agent_name(identity)

    snapshot = build_agent_tribe_summary_snapshot(
        "epic",
        projected,
        panel_collapsed=True,
        now=NOW,
    )

    units = {unit.label: unit for unit in snapshot.units}
    assert [child.label for child in units["research"].children] == [".worker"]
    assert [child.label for child in units["build"].children] == ["--code"]
    assert "zeus.review" in units
    assert [child.label for child in units["zeus.review"].children] == [".peer"]


def test_local_machine_clan_with_agent_session_projects_to_one_presented_unit() -> None:
    identity = AgentIdentitySnapshot(
        AgentOwnerIdentity("alice", "athena"),
        ("athena", "zeus"),
    )
    agent_session_root = make_agent(
        "athena.sase-8t.1--plan",
        "RUNNING",
        start_minute=0,
        clan="athena.sase-8t",
        generation="gen",
        agent_session="athena.sase-8t.1",
        role="plan",
    )
    agents = [
        agent_session_root,
        make_agent(
            "athena.sase-8t.2",
            "WAITING",
            start_minute=1,
            clan="athena.sase-8t",
            generation="gen",
        ),
        make_agent(
            "athena.sase-8t.land",
            "WAITING",
            start_minute=2,
            clan="athena.sase-8t",
            generation="gen",
        ),
    ]
    foreign_agent_session_root = make_agent(
        "zeus.review.1--plan",
        "RUNNING",
        start_minute=3,
        clan="zeus.review",
        generation="foreign",
        agent_session="zeus.review.1",
        role="plan",
    )

    for agent in (*agents, foreign_agent_session_root):
        agent.refresh_presented_agent_name(identity)

    assert agent_session_root.presented_clan_reference_name() == "sase-8t"
    assert foreign_agent_session_root.presented_clan_reference_name() == "zeus.review"

    projected = project_clan_tree(agents)
    containers = [agent for agent in projected if agent.is_clan_container]
    assert len(containers) == 1
    assert containers[0].presented_clan_reference_name() == "sase-8t"

    snapshot = build_agent_tribe_summary_snapshot(
        "epic",
        projected,
        panel_collapsed=True,
        now=NOW,
    )

    assert [unit.label for unit in snapshot.units] == ["sase-8t"]


def test_snapshot_carries_description(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tribe_display._tribe_displays_for_token.cache_clear()
    monkeypatch.setattr(
        tribe_display,
        "load_merged_config",
        lambda: {
            "ace": {
                "tribes": {
                    "epic": {"description": "Epic phase workers."},
                    "blank": {"icon": "X"},
                }
            }
        },
    )
    monkeypatch.setattr(tribe_display, "current_config_token", lambda: ("test", 1))
    try:
        documented = build_agent_tribe_summary_snapshot(
            "epic", [], panel_collapsed=True, now=NOW
        )
        missing = build_agent_tribe_summary_snapshot(
            "blank", [], panel_collapsed=True, now=NOW
        )
        unconfigured = build_agent_tribe_summary_snapshot(
            "unknown", [], panel_collapsed=True, now=NOW
        )
    finally:
        tribe_display._tribe_displays_for_token.cache_clear()

    assert documented.description == "Epic phase workers."
    assert missing.description == ""
    assert unconfigured.description == ""
