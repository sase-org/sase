"""Tests for the Agents-tab neighbor index model (dotted-name hoods)."""

from __future__ import annotations

import pytest

from sase.ace.tui.models.agent import Agent
from sase.ace.tui.models.agent_groups._keys import status_grouping_signature
from sase.ace.tui.models.agent_hoods import (
    AgentNeighborIndex,
    AgentNeighborRow,
    agent_hood,
    is_agent_descendant,
)
from sase.core.agent_identity_facade import (
    AgentIdentitySnapshot,
    AgentOwnerIdentity,
)

from ._agent_neighbors_helpers import _agent, _agent_session_member, _agent_session_root


def test_agent_hood_is_immediate_dotted_namespace() -> None:
    assert agent_hood(_agent("foo.bar")) == "foo"
    assert agent_hood(_agent("foo.bar.baz")) == "foo.bar"
    assert agent_hood(_agent("foo.bar.baz.qux")) == "foo.bar.baz"


def test_agent_hood_is_none_for_dotless_names() -> None:
    assert agent_hood(_agent("foo")) is None


def test_agent_hood_rejects_empty_or_malformed_names() -> None:
    assert agent_hood(_agent("")) is None
    assert agent_hood(_agent(".bar")) is None
    assert agent_hood(_agent("foo.")) is None
    assert agent_hood(_agent("foo..bar")) is None
    assert agent_hood(_agent("foo.bar..baz")) is None
    assert agent_hood(_agent(None)) is None


def test_agent_hood_matches_case_insensitively() -> None:
    assert agent_hood(_agent("Foo.plan")) == "foo"
    assert agent_hood(_agent("foo.Code")) == "foo"
    assert agent_hood(_agent("Foo.Bar.baz")) == "foo.bar"


def test_machine_hood_is_removed_before_local_kinship_indexing() -> None:
    identity = AgentIdentitySnapshot(
        AgentOwnerIdentity("alice", "athena"),
        ("athena", "zeus"),
    )
    local = _agent("athena.foo.plan")
    legacy = _agent("foo.code")
    foreign = _agent("zeus.foo.plan")
    for agent in (local, legacy, foreign):
        agent.refresh_presented_agent_name(identity)

    assert local.agent_name == "athena.foo.plan"
    assert local.presented_agent_name == "foo.plan"
    assert local.presented_identity_name == "foo.plan"
    assert agent_hood(local) == "foo"
    assert agent_hood(legacy) == "foo"
    assert foreign.presented_agent_name == "zeus.foo.plan"
    assert agent_hood(foreign) == "zeus.foo"

    index = AgentNeighborIndex.from_visible_rows(
        [
            AgentNeighborRow(0, 0, local),
            AgentNeighborRow(1, 0, legacy),
            AgentNeighborRow(2, 0, foreign),
        ]
    )
    assert index.neighbors_for(0) == (1,)
    assert index.neighbors_for(1) == (0,)
    assert index.neighbors_for(2) == ()
    assert status_grouping_signature(local)[1:3] == ("foo", "foo.plan")


def test_agent_row_construction_does_not_read_machine_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_current(_cls: type[AgentIdentitySnapshot]) -> AgentIdentitySnapshot:
        raise AssertionError("row construction must not resolve machine config")

    monkeypatch.setattr(
        AgentIdentitySnapshot,
        "current",
        classmethod(fail_current),
    )

    agent = _agent("athena.foo")

    assert agent.presented_agent_name == "athena.foo"
    assert agent.presented_identity_name == "athena.foo"


def test_agent_session_display_and_kinship_identity_are_normalized_independently() -> (
    None
):
    agent_session_root = _agent("athena.foo--plan")
    agent_session_root.agent_session = "athena.foo"
    agent_session_root.agent_session_role = "root"
    agent_session_root.plan_chain_root = True
    agent_session_root.refresh_presented_agent_name(
        AgentIdentitySnapshot(
            AgentOwnerIdentity("alice", "athena"),
            ("athena", "zeus"),
        )
    )

    assert agent_session_root.presented_agent_name == "foo"
    assert agent_session_root.presented_identity_name == "foo--plan"


def test_neighbors_share_the_same_immediate_hood() -> None:
    rows = [
        AgentNeighborRow(0, 0, _agent("foo.bar")),
        AgentNeighborRow(1, 0, _agent("foo.baz")),
    ]

    index = AgentNeighborIndex.from_visible_rows(rows)

    assert index.neighbors_for(0) == (1,)
    assert index.neighbors_for(1) == (0,)


def test_deeper_agents_are_neighbors_within_their_sub_hood() -> None:
    rows = [
        AgentNeighborRow(0, 0, _agent("foo.bar.baz")),
        AgentNeighborRow(1, 0, _agent("foo.bar.qux")),
    ]

    index = AgentNeighborIndex.from_visible_rows(rows)

    assert index.neighbors_for(0) == (1,)
    assert index.neighbors_for(1) == (0,)


def test_prefix_relations_are_excluded_from_hood_neighbor_groups() -> None:
    rows = [
        AgentNeighborRow(0, 0, _agent("foo")),
        AgentNeighborRow(1, 0, _agent("foo.bar")),
        AgentNeighborRow(2, 0, _agent("foo.bar.baz")),
    ]

    index = AgentNeighborIndex.from_visible_rows(rows)

    assert index.neighbors_for(0) == ()
    assert index.neighbors_for(1) == ()
    assert index.neighbors_for(2) == ()
    assert index.descendants_for(0) == (1, 2)
    assert index.ancestors_for(2) == (1, 0)


def test_index_groups_by_deepest_shared_hood() -> None:
    rows = [
        AgentNeighborRow(0, 0, _agent("foo.plan")),
        AgentNeighborRow(1, 0, _agent("foo.code")),
        AgentNeighborRow(2, 0, _agent("foo.review.pass1")),
        AgentNeighborRow(3, 0, _agent("foo.review.pass2")),
        AgentNeighborRow(4, 0, _agent("bar.plan")),
        AgentNeighborRow(5, 0, _agent("foo")),
    ]

    index = AgentNeighborIndex.from_visible_rows(rows)

    assert index.hood_neighbor_groups_for(0) == (("foo", (1, 2, 3)),)
    assert index.neighbors_for(0) == (1, 2, 3)
    assert index.hood_neighbor_groups_for(2) == (
        ("foo.review", (3,)),
        ("foo", (0, 1)),
    )
    assert index.neighbors_for(2) == (3, 0, 1)
    assert index.ancestors_for(0) == (5,)
    assert index.descendants_for(5) == (1, 0, 2, 3)
    assert index.neighbors_for(4) == ()
    assert index.neighbors_for(5) == ()


def test_index_groups_duplicate_dotless_names_in_own_name_hood() -> None:
    index = AgentNeighborIndex.from_visible_rows(
        [
            AgentNeighborRow(0, 0, _agent("foo")),
            AgentNeighborRow(1, 0, _agent("foo")),
        ]
    )

    assert index.hood_neighbor_groups_for(0) == (("foo", (1,)),)
    assert index.hood_neighbor_groups_for(1) == (("foo", (0,)),)


def test_index_matches_case_insensitively() -> None:
    rows = [
        AgentNeighborRow(0, 0, _agent("Foo.plan")),
        AgentNeighborRow(1, 0, _agent("foo.code")),
    ]

    index = AgentNeighborIndex.from_visible_rows(rows)

    assert index.neighbors_for(0) == (1,)
    assert index.neighbors_for(1) == (0,)


def test_agent_descendant_uses_dotted_or_agent_session_boundary_prefix() -> None:
    assert is_agent_descendant("foo.bar.baz", "foo.bar") is True
    assert is_agent_descendant("Foo.Bar.Baz", "foo.bar") is True
    assert is_agent_descendant("foo.bar.baz.deep", "foo.bar") is True
    assert is_agent_descendant("foo.bar--check", "foo.bar") is True
    assert is_agent_descendant("fam--plan--check", "fam--plan") is True
    assert is_agent_descendant("foo.barbaz", "foo.bar") is False
    assert is_agent_descendant("deployer2", "deploy") is False
    assert is_agent_descendant("foo.bar", "foo.bar") is False
    assert is_agent_descendant("foo..bar", "foo") is False
    assert is_agent_descendant("", "foo") is False


def test_non_prefix_name_overlap_can_still_share_a_shallower_hood() -> None:
    rows = [
        AgentNeighborRow(0, 0, _agent("foo.bar")),
        AgentNeighborRow(1, 0, _agent("foo.barbaz")),
        AgentNeighborRow(2, 0, _agent("foobar.child")),
    ]

    index = AgentNeighborIndex.from_visible_rows(rows)

    assert index.ancestors_for(1) == ()
    assert index.descendants_for(0) == ()
    assert index.hood_neighbor_groups_for(0) == (("foo", (1,)),)
    assert index.neighbors_for(2) == ()


def test_index_tracks_visible_descendants_for_dotless_and_dotted_agents() -> None:
    rows = [
        AgentNeighborRow(0, 0, _agent("foo")),
        AgentNeighborRow(1, 0, _agent("foo.bar")),
        AgentNeighborRow(2, 0, _agent("foo.bar.baz")),
        AgentNeighborRow(3, 0, _agent("foo.barbaz")),
    ]

    index = AgentNeighborIndex.from_visible_rows(rows)

    assert index.descendants_for(0) == (1, 2, 3)
    assert index.descendants_for(1) == (2,)
    assert index.descendants_for(2) == ()
    assert index.descendant_count(0) == 3
    assert index.descendant_count(1) == 1


def test_index_suppresses_agent_session_root_member_duplicate_from_descendants() -> (
    None
):
    root = _agent_session_root("fam", role="0")
    root.cl_name = "session-root"
    root.raw_suffix = "root"
    main = _agent_session_member("fam", role="0", parent=root)
    main.cl_name = "main"
    main.raw_suffix = "main"
    coder = _agent_session_member("fam", role="code", parent=root)
    coder.cl_name = "coder"
    coder.raw_suffix = "coder"

    rows = [
        AgentNeighborRow(0, 0, root),
        AgentNeighborRow(1, 0, main),
        AgentNeighborRow(2, 0, coder),
    ]

    index = AgentNeighborIndex.from_visible_rows(rows)

    assert index.descendants_for(0) == (2,)
    assert index.descendant_count(0) == 1


def test_index_tracks_visible_ancestors_nearest_first() -> None:
    rows = [
        AgentNeighborRow(0, 0, _agent("0aa")),
        AgentNeighborRow(1, 0, _agent("0aa.cld")),
        AgentNeighborRow(2, 0, _agent("0aa.cld.f1")),
    ]

    index = AgentNeighborIndex.from_visible_rows(rows)

    assert index.ancestors_for(2) == (1, 0)
    assert index.ancestor_count(2) == 2
    assert index.ancestors_for(1) == (0,)
    assert index.ancestors_for(0) == ()


def test_index_tracks_agent_session_chain_ancestors_and_descendants() -> None:
    rows = [
        AgentNeighborRow(0, 0, _agent("fam")),
        AgentNeighborRow(1, 0, _agent("fam--plan")),
        AgentNeighborRow(2, 0, _agent("fam--plan--check")),
    ]

    index = AgentNeighborIndex.from_visible_rows(rows)

    assert index.ancestors_for(2) == (1, 0)
    assert index.descendants_for(0) == (1, 2)
    assert index.descendants_for(1) == (2,)
    assert index.neighbors_for(0) == ()
    assert index.neighbors_for(1) == ()


def test_index_tracks_ancestors_case_insensitively() -> None:
    rows = [
        AgentNeighborRow(0, 0, _agent("Foo")),
        AgentNeighborRow(1, 0, _agent("foo.Bar")),
        AgentNeighborRow(2, 0, _agent("FOO.BAR.Baz")),
    ]

    index = AgentNeighborIndex.from_visible_rows(rows)

    assert index.ancestors_for(2) == (1, 0)


def test_index_does_not_report_agent_as_its_own_ancestor() -> None:
    rows = [
        AgentNeighborRow(0, 0, _agent("foo")),
        AgentNeighborRow(1, 0, _agent("foo.bar")),
    ]

    index = AgentNeighborIndex.from_visible_rows(rows)

    assert index.ancestors_for(0) == ()
    assert 1 not in index.ancestors_for(1)


def test_index_ancestor_lookup_excludes_non_rendered_rows() -> None:
    rows = [
        AgentNeighborRow(0, 0, _agent("foo", status="STARTING")),
        AgentNeighborRow(1, 0, _agent("foo.bar")),
    ]

    index = AgentNeighborIndex.from_visible_rows(rows)

    assert index.ancestors_for(1) == ()
    assert index.ancestor_count(1) == 0


def test_index_ancestor_lookup_ignores_non_visible_prefix_rows() -> None:
    rows = [
        AgentNeighborRow(1, 0, _agent("foo.bar")),
        AgentNeighborRow(2, 0, _agent("foo.bar.baz")),
    ]

    index = AgentNeighborIndex.from_visible_rows(rows)

    assert index.ancestors_for(2) == (1,)


def test_index_descendant_count_includes_dismissed_kin() -> None:
    rows = [
        AgentNeighborRow(0, 0, _agent("foo.bar")),
        AgentNeighborRow(1, 0, _agent("foo.bar.visible")),
        AgentNeighborRow(2, 0, _agent("foo.barbaz")),
    ]
    dismissed = [
        _agent("foo.bar.dismissed"),
        _agent("foo.bar.dismissed.deep"),
        _agent("foo.barbaz.dismissed"),
    ]

    index = AgentNeighborIndex.from_visible_rows(rows, dismissed_agents=dismissed)

    assert index.descendants_for(0) == (1,)
    assert index.descendant_count(0) == 3


def test_index_descendant_count_includes_dismissed_agent_session_chain() -> None:
    rows = [
        AgentNeighborRow(0, 0, _agent("fam--plan")),
        AgentNeighborRow(1, 0, _agent("fam--plan--visible")),
    ]
    dismissed = [_agent("fam--plan--dismissed")]

    index = AgentNeighborIndex.from_visible_rows(rows, dismissed_agents=dismissed)

    assert index.descendants_for(0) == (1,)
    assert index.descendant_count(0) == 2


def test_index_assigns_duplicate_nephew_and_cousin_to_closest_hood() -> None:
    rows = [
        AgentNeighborRow(0, 0, _agent("a.b.c")),
        AgentNeighborRow(1, 0, _agent("a.b.d.e")),
        AgentNeighborRow(2, 0, _agent("a.z.1")),
        AgentNeighborRow(3, 0, _agent("a.b.c")),
        AgentNeighborRow(4, 0, _agent("a.b.d")),
        AgentNeighborRow(5, 0, _agent("a.bx")),
    ]

    index = AgentNeighborIndex.from_visible_rows(rows)

    assert index.hood_neighbor_groups_for(0) == (
        ("a.b.c", (3,)),
        ("a.b", (1, 4)),
        ("a", (2, 5)),
    )
    assert index.neighbors_for(0) == (3, 1, 4, 2, 5)


def test_agent_session_mates_need_prefix_or_dotted_hood_relation() -> None:
    rows = [
        AgentNeighborRow(0, 0, _agent("fam--plan")),
        AgentNeighborRow(1, 0, _agent("fam--fix")),
        AgentNeighborRow(2, 0, _agent("clan.fam--plan")),
        AgentNeighborRow(3, 0, _agent("clan.fam--fix")),
        AgentNeighborRow(4, 0, _agent("clan.fam--plan--check")),
    ]

    index = AgentNeighborIndex.from_visible_rows(rows)

    # Top-level agent session mates share neither a boundary prefix nor a dotted hood.
    assert index.neighbors_for(0) == ()
    assert index.neighbors_for(1) == ()
    assert index.hood_neighbor_groups_for(2) == (("clan", (3,)),)
    assert index.descendants_for(2) == (4,)


def test_a_bead_named_swarm_and_its_epic_are_neighbors() -> None:
    def clan(name: str) -> Agent:
        container = _agent(name)
        container.is_clan_container = True
        container.agent_clan = name
        return container

    names = ["sase-9.cdx", "sase-9.1.1", "km.cdx"]
    clans = ["sase-9", "sase-9.1", "km"]
    agents = [*map(_agent, names), *map(clan, clans)]
    index = AgentNeighborIndex.from_visible_rows(
        [AgentNeighborRow(position, 0, agent) for position, agent in enumerate(agents)]
    )

    def related(position: int) -> set[str]:
        identity = agents[position].identity
        rows = (
            *index.neighbor_targets_for(identity),
            *index.ancestor_targets_for(identity),
            *index.descendant_targets_for(identity),
        )
        return {str(row.agent.agent_name) for row in rows}

    assert "sase-9.1.1" in related(0) and "sase-9.cdx" in related(1)
    assert not {"km", "km.cdx"} & (related(0) | related(1))
    assert {
        name: [
            str(row.agent.agent_name)
            for row in index.clan_neighbor_targets_for(agents[position].identity)
        ]
        for position, name in enumerate(clans, start=len(names))
    } == {"sase-9": ["sase-9.1"], "sase-9.1": ["sase-9"], "km": []}
