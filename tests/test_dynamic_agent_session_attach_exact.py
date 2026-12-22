"""Exact-name attach resolution agrees with the full-history resolver.

Both resolvers run over a real artifact tree, index, and name registry.
"""

from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
from typing import Any

import pytest

from sase.ace.dismissed_agents import add_dismissed_agents
from sase.ace.tui.models.agent import AgentType
from sase.agent import agent_session_attach as attach
from sase.agent.agent_session_attach import (
    AgentSessionAttachDirective,
    AgentSessionAttachError,
    AgentSessionAttachSibling,
)
from sase.agent.names import (
    claim_registered_name,
    rebuild_name_registry,
    reset_name_registry_caches_for_tests,
)
from sase.agent.strand_escalation_launch import _resolve_attachable_strand_session
from sase.core.agent_identity_facade import AgentIdentitySnapshot, AgentOwnerIdentity
from sase.core.agent_scan_facade import (
    default_agent_artifact_index_path,
    rebuild_agent_artifact_index,
)
from sase.core.paths import sase_projects_dir
from tests._agent_names_fixtures import make_agent
from tests._dynamic_agent_session_attach_helpers import in_batch_sibling

PROJECT = "proj"
MakeAgent = Callable[..., Path]


@pytest.fixture(name="agent")
def _agent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MakeAgent:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.setattr(
        AgentIdentitySnapshot,
        "current",
        classmethod(
            lambda _cls: AgentIdentitySnapshot(
                AgentOwnerIdentity("alice", "athena"), ("athena", "zeus")
            )
        ),
    )
    reset_name_registry_caches_for_tests()

    def _make(suffix: str, name: str, **kwargs: Any) -> Path:
        project = kwargs.pop("project", PROJECT)
        return make_agent(tmp_path, project, suffix, name, **{"done": True, **kwargs})

    return _make


def _index() -> None:
    rebuild_agent_artifact_index(
        default_agent_artifact_index_path(), sase_projects_dir()
    )
    rebuild_name_registry()


def _resolve(
    parent: str,
    suffix: str,
    *,
    exact: bool,
    siblings: list[AgentSessionAttachSibling] | None = None,
) -> Any:
    try:
        return attach.resolve_agent_session_attach_plan(
            AgentSessionAttachDirective(parent=parent, suffix=suffix),
            project_name=PROJECT,
            pending_agent_session_parents=siblings,
            exact_names_only=exact,
        )
    except AgentSessionAttachError as exc:
        return exc.reason, str(exc)


@pytest.fixture(name="agree")
def _agree(monkeypatch: pytest.MonkeyPatch) -> Callable[..., Any]:
    """Resolve both ways, assert one answer, and forbid any full read."""

    def _check(parent: str, suffix: str = "esc_1", **kwargs: Any) -> Any:
        def _forbidden(*_args: object, **_kwargs: object) -> Any:
            raise AssertionError("exact attach read the full history")

        with monkeypatch.context() as patch:
            patch.setattr(attach, "agent_session_snapshot", _forbidden)
            patch.setattr("sase.agent.names.get_reserved_agent_names", _forbidden)
            patch.setattr(
                "sase.agent.names._registry.rebuild_name_registry", _forbidden
            )
            exact = _resolve(parent, suffix, exact=True, **kwargs)
        assert exact == _resolve(parent, suffix, exact=False, **kwargs)
        return exact

    return _check


def _session(agent: MakeAgent) -> None:
    root = {"workflow_name": "foo", "agent_session": "foo"}
    agent("20260701010101", "foo--0", role_suffix="--0", **root)
    agent(
        "20260701010102",
        "foo--1",
        role_suffix="--1",
        parent_timestamp="20260701010101",
        **root,
    )
    agent("20260701010103", "unrelated")


def test_attachable_session_root(agent: MakeAgent, agree: Callable[..., Any]) -> None:
    _session(agent)
    _index()
    plan = agree("foo")
    assert (plan.parent_base, plan.agent_name) == ("foo", "foo--esc_1")
    assert plan.parent_needs_rename is False


def test_plain_agent_needs_a_rename(
    agent: MakeAgent, agree: Callable[..., Any]
) -> None:
    agent("20260701010101", "solo")
    _index()
    plan = agree("solo")
    assert plan.parent_agent_session_member_name == "solo--0"
    assert plan.parent_needs_rename is True


@pytest.mark.parametrize("parent", ["foo", "athena.foo", "alice.athena.foo"])
def test_owned_spellings_reach_the_same_parent(
    agent: MakeAgent, agree: Callable[..., Any], parent: str
) -> None:
    _session(agent)
    _index()
    assert agree(parent).agent_name == "foo--esc_1"


def test_workflow_only_parent(agent: MakeAgent, agree: Callable[..., Any]) -> None:
    agent("20260701010101", "step-name", workflow_name="flow")
    _index()
    assert agree("flow").parent_timestamp == "20260701010101"


def test_missing_parent(agent: MakeAgent, agree: Callable[..., Any]) -> None:
    _session(agent)
    _index()
    assert "was not found" in agree("nobody")[1]


def test_member_named_as_parent_gets_the_session_hint(
    agent: MakeAgent, agree: Callable[..., Any]
) -> None:
    _session(agent)
    _index()
    assert "use session=foo" in agree("foo--1")[1]


def test_parent_in_another_project_is_absent(
    agent: MakeAgent, agree: Callable[..., Any]
) -> None:
    agent("20260701010101", "elsewhere", project="other")
    agent("20260701010102", "unrelated")
    _index()
    assert "was not found" in agree("elsewhere")[1]


def test_dismissed_parent(agent: MakeAgent, agree: Callable[..., Any]) -> None:
    _session(agent)
    _index()
    add_dismissed_agents(
        [
            (AgentType.RUNNING, PROJECT, "20260701010101"),
            (AgentType.RUNNING, PROJECT, "20250101000000"),
        ]
    )
    assert "dismissed parent" in agree("foo")[1]


def test_name_already_taken(agent: MakeAgent, agree: Callable[..., Any]) -> None:
    _session(agent)
    _index()
    assert agree("foo", "1")[0] == "name_taken"


def test_newly_claimed_name_is_taken(
    agent: MakeAgent, agree: Callable[..., Any]
) -> None:
    _session(agent)
    _index()
    assert agree("foo").agent_name == "foo--esc_1"
    claimant = agent("20260701010104", "foo--esc_1", project="other")
    claim_registered_name("foo--esc_1", claimant)
    assert agree("foo")[0] == "name_taken"


def test_unregistered_new_artifact_takes_the_name(
    agent: MakeAgent, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An artifact directory no registry write has seen still owns its name."""
    _session(agent)
    _index()
    agent("20260701010104", "foo--esc_1", project="other")
    with monkeypatch.context() as patch:
        patch.setattr(
            "sase.agent.names._registry.rebuild_name_registry",
            lambda: pytest.fail("exact attach rebuilt the registry"),
        )
        exact = _resolve("foo", "esc_1", exact=True)
    assert exact == _resolve("foo", "esc_1", exact=False)
    assert exact[0] == "name_taken"


def test_parent_not_yet_indexed_is_found(
    agent: MakeAgent, agree: Callable[..., Any]
) -> None:
    agent("20260701010103", "unrelated")
    _index()
    agent("20260701010101", "late", done=False)
    plan = agree("late")
    assert plan.parent_is_running is True


def test_pending_siblings(agent: MakeAgent, agree: Callable[..., Any]) -> None:
    _session(agent)
    _index()
    parent = in_batch_sibling(
        name="bar", agent_session_base_name="bar", project_name=PROJECT
    )
    taken = in_batch_sibling(
        name="bar--esc_1",
        agent_session_base_name="bar",
        project_name=PROJECT,
        can_attach_parent=False,
    )
    assert agree("bar", siblings=[parent]).agent_name == "bar--esc_1"
    assert agree("bar", siblings=[parent, taken])[0] == "name_taken"


def test_ambiguous_parent(agent: MakeAgent, agree: Callable[..., Any]) -> None:
    agent("20260701010101", "twin")
    _index()
    twin = in_batch_sibling(
        name="twin",
        agent_session_base_name="twin",
        timestamp="20260701010101",
        project_name=PROJECT,
    )
    assert "multiple newest" in agree("twin", siblings=[twin])[1]


@pytest.mark.parametrize("damage", ["missing", "corrupt"])
def test_unavailable_index_falls_back_to_the_full_read(
    agent: MakeAgent, damage: str
) -> None:
    _session(agent)
    _index()
    index = default_agent_artifact_index_path()
    for path in index.parent.glob(f"{index.name}*"):
        path.unlink()
    if damage == "corrupt":
        index.write_text("not a database", encoding="utf-8")
    exact = _resolve("foo", "esc_1", exact=True)
    assert exact == _resolve("foo", "esc_1", exact=False)
    assert exact.agent_name == "foo--esc_1"


@pytest.mark.parametrize("suffix", ["@", "--@", "code"])
def test_allocating_and_plan_inheriting_suffixes_keep_the_full_read(
    agent: MakeAgent, monkeypatch: pytest.MonkeyPatch, suffix: str
) -> None:
    _session(agent)
    _index()
    reads: list[str] = []
    snapshot = attach.agent_session_snapshot
    monkeypatch.setattr(
        attach,
        "agent_session_snapshot",
        lambda project: reads.append(project) or snapshot(project),
    )
    exact = _resolve("foo", suffix, exact=True)
    assert exact == _resolve("foo", suffix, exact=False)
    assert reads == [PROJECT, PROJECT]


def test_strand_session_uses_the_exact_read(
    agent: MakeAgent, monkeypatch: pytest.MonkeyPatch
) -> None:
    _session(agent)
    _index()
    monkeypatch.setattr(
        attach,
        "agent_session_snapshot",
        lambda _project: pytest.fail("strand attach read the full history"),
    )

    def _strand(session: str | None, suffix: str = "esc_1") -> tuple[str, str] | None:
        return _resolve_attachable_strand_session(
            project=PROJECT, candidate_session=session, suffix=suffix
        )

    assert _strand("foo") == ("foo", "esc_1")
    assert _strand("foo", "1") is None
    assert _strand("nobody") is None
    assert _strand("zeus.foo") is None
    assert _strand(None) is None


def test_abandoned_run_keeps_its_indexed_outcome(
    agent: MakeAgent, agree: Callable[..., Any]
) -> None:
    """The index, not the directory, knows that a run without a marker ended."""
    directory = agent("20260701010101", "gone", done=False, pid=99_999_999)
    _index()
    import sqlite3

    with sqlite3.connect(default_agent_artifact_index_path()) as conn:
        (raw,) = conn.execute(
            "SELECT record_json FROM agent_artifacts WHERE artifact_dir = ?",
            (str(directory),),
        ).fetchone()
        record = {**json.loads(raw), "has_done_marker": True}
        conn.execute(
            "UPDATE agent_artifacts SET record_json = ?, has_done_marker = 1 "
            "WHERE artifact_dir = ?",
            (json.dumps(record), str(directory)),
        )
    agree("gone")
