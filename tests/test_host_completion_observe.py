"""``observe``: many sessions and clans answered by one read of the artifact index."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from sase.agent import (
    _host_completion_history,
    _host_completion_research,
    _host_completion_verdict,
    host_completion,
)
from tests._host_completion_fakes import patch_projects_root, snapshot


def _record(name: str, *, project: str = "demo", clan: str | None = None) -> Any:
    return SimpleNamespace(
        artifact_dir=f"/projects/{project}/artifacts/ace-run/{name}",
        project_name=project,
        agent_meta=SimpleNamespace(name=name, agent_session=None, agent_clan=clan),
    )


class _Host:
    """An artifact index whose verdict names the records that decided it."""

    def __init__(self, records: list[Any]) -> None:
        self.records = records
        self.queries: list[dict[str, Any]] = []
        self.name_reads: list[tuple[str, ...]] = []
        self.unprovable: set[str] = set()
        self.unreadable: set[str] = set()

    def agent(self, name: str) -> Any:
        if name in self.unprovable:
            raise RuntimeError("index busy")
        for record in self.records:
            if record.agent_meta.name == name:
                return SimpleNamespace(name=name, artifacts_dir=record.artifact_dir)
        return None

    def find_one(self, name: str, **_kwargs: Any) -> Any:
        self.name_reads.append((name,))
        return self.agent(name)

    def find_many(self, names: Any, **_kwargs: Any) -> dict[str, Any]:
        self.name_reads.append(tuple(names))
        return {name: self.agent(name) for name in names}

    def scan(self, _root: Any, dirs: list[str]) -> Any:
        return snapshot(records=[r for r in self.records if r.artifact_dir in dirs])

    def query(self, _path: Any, _root: Any, query: Any) -> Any:
        wanted = query.candidate_filter
        self.queries.append(wanted)
        text = repr(wanted)
        return snapshot(
            records=list(self.records),
            complete=not any(name in text for name in self.unreadable),
        )


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch) -> _Host:
    fake = _Host(
        [
            _record("alpha"),
            _record("alpha--1"),
            _record("alpha", project="other"),
            _record("beta"),
            _record("swarm.final", clan="swarm"),
            _record("swarm.one", clan="swarm"),
            _record("helper", clan="swarm"),
        ]
    )
    patch_projects_root(monkeypatch, "/projects")
    monkeypatch.setattr(host_completion, "find_named_agent", fake.find_one)
    monkeypatch.setattr(host_completion, "find_named_agents", fake.find_many)
    monkeypatch.setattr(
        host_completion, "named_agent_process_alive", lambda agent: agent.name == "beta"
    )
    monkeypatch.setattr(host_completion, "scan_agent_artifact_dirs", fake.scan)
    monkeypatch.setattr(
        _host_completion_history, "query_agent_artifact_index", fake.query
    )
    monkeypatch.setattr(
        _host_completion_research,
        "query_artifact_file_associations",
        lambda **_k: ([], SimpleNamespace(missing=False)),
    )
    monkeypatch.setattr(
        _host_completion_verdict,
        "agent_scan_wire_to_json_dict",
        lambda records: [record.artifact_dir for record in records],
    )
    monkeypatch.setattr(
        _host_completion_verdict,
        "require_rust_binding",
        lambda _name: lambda dirs: {"verdict": "settled", "artifacts": dirs},
    )
    return fake


def test_one_read_answers_every_agent_and_clan(host: _Host) -> None:
    seen = host_completion.observe(
        ["alpha", " beta ", "missing", "alpha", ""], clans=["swarm", "nobody"]
    )

    assert len(host.queries) == 1
    assert host.name_reads == [("alpha", "beta", "missing")]
    assert set(seen.agents) == {"alpha", "beta", "missing"}
    alpha = seen.agents["alpha"]
    assert alpha.agent is not None and alpha.agent.name == "alpha"
    assert alpha.completion is not None
    assert alpha.completion.artifacts == (
        "/projects/demo/artifacts/ace-run/alpha",
        "/projects/demo/artifacts/ace-run/alpha--1",
    )
    assert [name for name, found in seen.agents.items() if found.alive] == ["beta"]
    missing = seen.agents["missing"]
    assert (missing.agent, missing.completion) == (None, None)
    assert not missing.unavailable
    assert seen.clans["nobody"] is None

    for name, found in seen.agents.items():
        assert found.completion == host_completion.lookup(name)
    for clan, status in seen.clans.items():
        assert status == host_completion.lookup_research_clan(clan)


def test_nothing_to_follow_reads_no_history(host: _Host) -> None:
    nothing = host_completion.observe()
    assert (nothing.agents, nothing.clans) == ({}, {})
    seen = host_completion.observe(["missing"])
    assert seen.agents["missing"].completion is None
    assert host.queries == []


def test_an_unreadable_session_does_not_hide_the_others(host: _Host) -> None:
    host.unreadable = {"beta"}
    seen = host_completion.observe(["alpha", "beta"], clans=["swarm"])

    verdicts = {name: item.completion for name, item in seen.agents.items()}
    assert verdicts["alpha"] is not None and verdicts["alpha"].verdict == "settled"
    assert verdicts["beta"] is not None and verdicts["beta"].verdict == "unknown"
    swarm = seen.clans["swarm"]
    assert swarm is not None and swarm.lead is not None
    assert swarm.lead.verdict == "settled"
    assert len(host.queries) == 4  # the shared read, then each one by itself


def test_an_unprovable_name_does_not_hide_the_others(host: _Host) -> None:
    host.unprovable = {"beta"}
    seen = host_completion.observe(["alpha", "beta"])

    assert seen.agents["alpha"].unavailable is False
    assert seen.agents["alpha"].agent is not None
    beta = seen.agents["beta"]
    assert beta.unavailable is True and beta.agent is None
    assert beta.completion is not None and beta.completion.verdict == "unknown"
