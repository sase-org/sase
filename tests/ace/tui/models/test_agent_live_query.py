"""Tests for the Agents-tab profile query row adapter."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from sase.ace.query.profile_reference import (
    ProfileQueryError,
    evaluate_query_many_for_profile,
    parse_query_for_profile,
)
from sase.ace.query_profile import agents_live_query_schema, compile_query_profile
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.models.agent_live_query import (
    agent_live_query_entry,
    agent_live_query_row_id,
)
from sase.ace.tui.models.agent_live_query_engine import apply_agents_live_query_filter
from sase.ace.tui.models._agent_tree import project_clan_tree
from sase.core.agent_identity_facade import AgentOwnerIdentity

_NOW = datetime(2026, 8, 25, 12, 0, 0, tzinfo=UTC)


class _FakeContentCache:
    def __init__(self, haystack: str) -> None:
        self.haystack = haystack
        self.calls: list[tuple[AgentType, str, str | None]] = []

    def get_haystack(self, agent: Agent) -> str:
        self.calls.append(agent.identity)
        return self.haystack


def _agent(**overrides: Any) -> Agent:
    defaults: dict[str, Any] = {
        "agent_type": AgentType.RUNNING,
        "cl_name": "sase-zf",
        "project_file": "/tmp/projects/sase/project.yml",
        "status": "RUNNING",
        "start_time": _NOW - timedelta(minutes=30),
        "run_start_time": _NOW - timedelta(minutes=30),
        "agent_name": "sase-zf.1--code",
    }
    defaults.update(overrides)
    return Agent(**defaults)


def _match_ids(
    query: str,
    rows: Iterable[dict[str, Any]],
) -> tuple[str, ...]:
    profile = compile_query_profile(agents_live_query_schema())
    materialized = tuple(rows)
    matches = evaluate_query_many_for_profile(query, materialized, profile)
    return tuple(
        row["stable_id"]
        for row, matched in zip(materialized, matches, strict=True)
        if matched
    )


def test_agent_live_query_entry_projects_every_live_derived_field() -> None:
    start = datetime(2026, 8, 24, 10, 0, 0, tzinfo=UTC)
    run_start = start + timedelta(minutes=5)
    stop = start + timedelta(minutes=15)
    agent = _agent(
        cl_name="sase-zf",
        project_file="/tmp/projects/gh_sase-org__sase/project.yml",
        project_display_name="sase",
        status="QUESTION",
        start_time=start,
        run_start_time=run_start,
        stop_time=stop,
        questions_times=[stop],
        agent_session="sase-zf.1",
        agent_session_role="code",
        role_suffix="--code",
        agent_clan="athena.sase-zf",
        tribe="pinned",
        workflow="review",
        model="gpt-5.6-sol",
        llm_provider="Codex",
        retry_attempt=2,
        retry_of_timestamp="20260824100000",
        hidden=True,
        source_machine="athena",
    )
    cache = _FakeContentCache("cached transcript CaseNeedle")

    entry = agent_live_query_entry(
        agent,
        content_cache=cache,
        unread_agent_ids={agent.identity},
        now=_NOW,
    )
    fields = entry["fields"]

    assert entry["stable_id"] == "sase-zf.1--code"
    assert "sase-zf.1--code" in fields["name"]
    assert fields["kind"] == ("agent",)
    assert fields["session"] == ("sase-zf.1",)
    assert fields["clan"] == ("athena.sase-zf",)
    assert fields["project"] == ("gh_sase-org__sase", "sase")
    assert fields["role"] == ("code",)
    assert fields["workflow"] == ("review",)
    assert fields["model"] == ("gpt-5.6-sol",)
    assert fields["provider"] == ("codex",)
    assert fields["status"] == ("QUESTION",)
    assert fields["attempt"] == (2,)
    assert fields["hidden"] == (True,)
    assert fields["attention"] == (True,)
    assert fields["stranded"] == (False,)
    assert fields["retry"] == (True,)
    assert fields["machine"] == ("here", "local", "athena")
    assert fields["tribe"] == ("pinned",)
    assert fields["pinned"] == (True,)
    assert fields["unread"] == (True,)
    assert fields["needs"] == ("input",)
    assert fields["source"] == ("axe",)
    assert fields["since"] == (int(start.timestamp()),)
    assert fields["until"] == (int(start.timestamp()),)
    assert fields["after"] == (int(stop.timestamp()),)
    assert fields["before"] == (int(stop.timestamp()),)
    assert fields["min"] == (600,)
    assert fields["max"] == (600,)
    assert fields["cl"] == ("sase-zf",)
    assert "cached transcript CaseNeedle" in fields["text"]
    assert "cached transcript CaseNeedle" in entry["searchable_text"]
    assert cache.calls == [agent.identity]


def test_agent_live_query_infers_esc_session_and_role() -> None:
    agent = _agent(
        agent_name="lane-a--esc",
        agent_session=None,
        agent_session_role=None,
        role_suffix=None,
    )
    entry = agent_live_query_entry(agent, now=_NOW)
    assert "lane-a" in entry["fields"]["session"]
    assert "esc" in entry["fields"]["role"]


def test_agent_live_query_entry_projects_remote_machine_alias_and_hostnames() -> None:
    agent = _agent(
        agent_name="remote-run",
        status="RUNNING",
        fleet_origin_alias="Apollo",
        fleet_logical_locator={
            "machine_name": "apollo.local",
            "project": {"project_id": "remote-proj", "name": "Remote Project"},
        },
        fleet_exact_locator={
            "host": {"hostname": "apollo.internal"},
            "origin": {"machine_name": "apollo-origin"},
        },
        source_machine="apollo-source",
    )

    entry = agent_live_query_entry(agent, now=_NOW)
    fields = entry["fields"]

    assert fields["machine"] == (
        "Apollo",
        "apollo.local",
        "apollo.internal",
        "apollo-origin",
        "apollo-source",
    )
    assert fields["project"] == (
        "sase",
        "remote-proj",
        "Remote Project",
    )
    assert _match_ids("machine:apollo.local AND source:manual", (entry,)) == (
        "remote-run",
    )


def test_agent_live_query_entry_projects_imported_owner_machine() -> None:
    owner = AgentOwnerIdentity(username="bryan", machine_name="apollo")
    agent = _agent(agent_name="imported-run", imported_source_owner=owner)

    entry = agent_live_query_entry(agent, now=_NOW)

    assert entry["fields"]["machine"] == ("here", "local", "apollo")
    assert _match_ids("machine:apollo", (entry,)) == ("imported-run",)
    assert _match_ids("machine:local", (entry,)) == ("imported-run",)


def test_agent_live_query_entry_keeps_conflicting_source_and_owner_machines() -> None:
    owner = AgentOwnerIdentity(username="bryan", machine_name="apollo")
    agent = _agent(
        agent_name="different-provenance",
        source_machine="athena",
        imported_source_owner=owner,
    )

    entry = agent_live_query_entry(agent, now=_NOW)

    assert entry["fields"]["machine"] == ("here", "local", "athena", "apollo")
    assert _match_ids("machine:apollo", (entry,)) == ("different-provenance",)
    assert _match_ids("machine:athena", (entry,)) == ("different-provenance",)
    assert _match_ids("not machine:apollo", (entry,)) == ()


def test_machine_negation_keeps_mixed_provenance_clan_descendants() -> None:
    local = _agent(
        agent_name="local-member",
        cl_name="crew",
        start_time=None,
        run_start_time=None,
        agent_clan="remote-clan",
        agent_clan_generation="1",
        source_machine="athena",
    )
    remote = _agent(
        agent_name="remote-member",
        cl_name="crew",
        start_time=None,
        run_start_time=None,
        agent_clan="remote-clan",
        agent_clan_generation="1",
        source_machine="athena",
        imported_source_owner=AgentOwnerIdentity(
            username="bryan", machine_name="apollo"
        ),
    )
    projected = project_clan_tree([local, remote])

    filtered, _facade, error = apply_agents_live_query_filter(
        "not machine:apollo",
        projected,
    )

    assert error is None
    names = {agent.agent_name for agent in filtered}
    assert "local-member" in names
    assert "remote-member" in names


def test_machine_negation_excludes_imported_clan_container_subtree() -> None:
    owner = AgentOwnerIdentity(username="bryan", machine_name="apollo")
    member = _agent(
        agent_name="remote-session--code",
        cl_name="remote-session",
        raw_suffix="remote-code",
        start_time=None,
        run_start_time=None,
        agent_session="remote-session",
        agent_session_role="code",
        agent_clan="remote-clan",
        agent_clan_generation="1",
        source_machine="apollo",
        imported_source_owner=owner,
    )
    projected = project_clan_tree([member])

    filtered, _facade, error = apply_agents_live_query_filter(
        "not machine:apollo",
        projected,
    )

    assert error is None
    assert filtered == []


def test_agent_live_query_entry_classifies_container_and_workflow_kinds() -> None:
    agent_session_child = _agent(agent_name="session-root--code", raw_suffix="child")
    agent_session_root = _agent(
        agent_name="session-root",
        agent_session="session-root",
        agent_session_role="root",
        plan_chain_root=True,
        followup_agents=[agent_session_child],
    )
    clan = _agent(
        agent_name="athena.sase-zf",
        agent_clan="athena.sase-zf",
        agent_clan_generation="1",
        is_clan_container=True,
    )
    workflow_child = _agent(
        agent_type=AgentType.WORKFLOW,
        agent_name="workflow-step",
        parent_workflow="outer",
        step_type="agent",
    )
    workflow_member = _agent(
        agent_type=AgentType.WORKFLOW,
        agent_name="workflow-member",
        workflow="inner",
        parent_timestamp="20260824100000",
    )

    assert agent_live_query_entry(agent_session_root, now=_NOW)["fields"]["kind"] == (
        "session",
    )
    assert agent_live_query_entry(clan, now=_NOW)["fields"]["kind"] == ("clan",)
    assert agent_live_query_entry(workflow_child, now=_NOW)["fields"]["kind"] == (
        "member",
        "workflow-child",
    )
    assert agent_live_query_entry(workflow_member, now=_NOW)["fields"]["kind"] == (
        "member",
        "workflow",
    )


def test_agent_live_query_entry_matches_profile_queries_and_transcript_corpus() -> None:
    input_agent = _agent(
        agent_name="input-agent",
        status="QUESTION",
        questions_times=[_NOW],
        workflow="review",
        tribe="pinned",
    )
    remote_agent = _agent(
        agent_name="remote-agent",
        status="RUNNING",
        fleet_origin_alias="apollo",
        fleet_logical_locator={"machine_name": "apollo.local"},
    )
    rows = (
        agent_live_query_entry(
            input_agent,
            content_cache=_FakeContentCache("transcript body CaseNeedle"),
            unread_agent_ids={input_agent.identity},
            now=_NOW,
        ),
        agent_live_query_entry(remote_agent, now=_NOW),
    )

    assert _match_ids(
        "machine:here AND pinned:true AND unread:true AND needs:input", rows
    ) == ("input-agent",)
    assert _match_ids('source:axe AND c"CaseNeedle"', rows) == ("input-agent",)
    assert _match_ids("machine:apollo.local AND source:manual", rows) == (
        "remote-agent",
    )


def test_agent_live_query_row_id_falls_back_to_agent_identity() -> None:
    agent = _agent(agent_name=None, raw_suffix="20260824100000")

    assert agent_live_query_row_id(agent) == "run:sase-zf:20260824100000"


def test_in_archive_does_not_change_inbox_matches() -> None:
    agents = [
        _agent(status="FAILED", start_time=None, run_start_time=None),
        _agent(agent_name="ok", status="RUNNING", start_time=None, run_start_time=None),
    ]

    filtered, _facade, error = apply_agents_live_query_filter("in:archive", agents)

    assert error is None
    assert {agent.status for agent in filtered} == {"FAILED", "RUNNING"}

    filtered, _facade, error = apply_agents_live_query_filter(
        "in:archive status:FAILED",
        agents,
    )
    assert error is None
    assert [agent.status for agent in filtered] == ["FAILED"]


def test_archive_only_field_without_in_archive_is_a_scope_hint() -> None:
    agents = [_agent()]
    _filtered, _facade, error = apply_agents_live_query_filter(
        "restorable:true",
        agents,
    )
    assert error is not None
    assert "Archive field" in error
    assert "in:archive" in error


def test_inbox_only_field_with_in_archive_is_a_scope_hint() -> None:
    agents = [_agent()]
    _filtered, _facade, error = apply_agents_live_query_filter(
        "in:archive unread:true",
        agents,
    )
    assert error is not None
    assert "Inbox field" in error


def test_agents_live_profile_rejects_removed_legacy_row_adapter_terms() -> None:
    profile = compile_query_profile(agents_live_query_schema())

    for query in ("age:2h", "age>2h", "type:run", "type:workflow"):
        with pytest.raises(ProfileQueryError):
            parse_query_for_profile(query, profile)
