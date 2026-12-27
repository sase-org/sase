"""Tests for killing and retrying mobile agents."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import io
import json
from pathlib import Path
import shutil
from typing import Any

import pytest

from sase.agent.clan_membership import (
    AGENT_CLAN_FIELD,
    AGENT_CLAN_GENERATION_FIELD,
    AGENT_CLAN_TRIBE_FIELD,
    CLAN_MEMBERSHIP_ENV,
    CLAN_TRIBE_HANDOFF_ENV,
)
from sase.agent.launch_bead import (
    SASE_LAUNCH_BEAD_CLOSE_EVENT_ENV,
    SASE_LAUNCH_BEAD_ID_ENV,
    launch_bead_fields_from_env,
)
from sase.agent.launcher import AgentLaunchResult
from sase.agent.names import rebuild_name_registry
from sase.agent.running import _KillResult
from sase.instructions._readout_build import _is_research_run
from sase.integrations import _mobile_agent_deps as deps
from sase.integrations import _mobile_agent_lifecycle as lifecycle
from sase.integrations import mobile_agents
from sase.integrations._mobile_agent_common import MobileAgentBridgeError
from sase.integrations.mobile_agents import (
    _kill_mobile_agent,
    _retry_mobile_agent,
    handle_mobile_agent_bridge,
)
from tests._mobile_agents_fixtures import _agent
from tests._multi_prompt_launcher_launch_helpers import spawn_result_with_planned_name
from tests.test_parallel_agent_session_metadata import _extract_runner_metadata


def test_kill_mobile_agent_returns_result_and_persists_context(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path))
    agent = _agent(tmp_path, name="alpha")
    monkeypatch.setattr(mobile_agents, "list_all_agents", lambda: [agent])
    monkeypatch.setattr(
        mobile_agents,
        "kill_named_agent",
        lambda name, *, exact_name, retain_for_retry=False: _KillResult(
            True,
            f"Killed agent '{name}' (PID 1234)",
            status="killed",
            pid=1234,
            changed=True,
            artifacts_dir=agent.artifacts_dir,
            project="sase",
            timestamp="20260506143000",
        ),
    )

    payload = _kill_mobile_agent(
        {
            "schema_version": 1,
            "name": "alpha",
            "reason": "mobile",
            "device_id": "device_123",
        }
    )

    assert payload == {
        "schema_version": 1,
        "name": "alpha",
        "status": "killed",
        "pid": 1234,
        "changed": True,
        "message": "Killed agent 'alpha' (PID 1234)",
    }
    context_path = tmp_path / "mobile_gateway" / "agent_kill_contexts" / "alpha.json"
    context = json.loads(context_path.read_text(encoding="utf-8"))
    assert context["agent_name"] == "alpha"
    assert context["artifact_dir"] == agent.artifacts_dir
    assert context["project"] == "sase"
    assert context["raw_prompt"] == "Line one\nLine two"
    assert context["killed_pid"] == 1234
    assert context["device_id"] == "device_123"


def test_kill_mobile_agent_bridge_returns_success_for_stale_cleanup(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path))
    agent = _agent(tmp_path, name="stale")
    monkeypatch.setattr(lifecycle, "find_mobile_agent_summary", lambda _name: agent)
    monkeypatch.setattr(
        lifecycle,
        "kill_named_agent",
        lambda name, *, exact_name, retain_for_retry=False: _KillResult(
            True,
            f"Agent '{name}' was not running; cleaned up stale state",
            status="not_running",
            changed=True,
            artifacts_dir=agent.artifacts_dir,
            project="sase",
            timestamp="20260506143000",
        ),
    )
    stdout = io.StringIO()
    stderr = io.StringIO()

    code = handle_mobile_agent_bridge(
        argparse.Namespace(mobile_agent_bridge_subcommand="kill-agent"),
        stdin=io.StringIO('{"schema_version":1,"name":"stale"}'),
        stdout=stdout,
        stderr=stderr,
    )

    assert code == 0
    assert stderr.getvalue() == ""
    assert json.loads(stdout.getvalue()) == {
        "schema_version": 1,
        "name": "stale",
        "status": "not_running",
        "pid": None,
        "changed": True,
        "message": "Agent 'stale' was not running; cleaned up stale state",
    }


def test_kill_mobile_agent_threads_retain_for_retry(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path))
    agent = _agent(tmp_path, name="alpha")
    monkeypatch.setattr(mobile_agents, "list_all_agents", lambda: [agent])
    captured: dict[str, object] = {}

    def _kill(
        name: str, *, exact_name: bool, retain_for_retry: bool = False
    ) -> _KillResult:
        captured["retain_for_retry"] = retain_for_retry
        return _KillResult(
            True,
            f"Killed agent '{name}' (PID 1234)",
            status="killed",
            pid=1234,
            changed=True,
            artifacts_dir=agent.artifacts_dir,
            project="sase",
            timestamp="20260506143000",
        )

    monkeypatch.setattr(mobile_agents, "kill_named_agent", _kill)
    monkeypatch.setattr(lifecycle, "find_mobile_agent_summary", lambda _name: agent)
    payload = _kill_mobile_agent(
        {
            "schema_version": 1,
            "name": "alpha",
            "retain_for_retry": True,
        }
    )
    assert payload["status"] == "killed"
    assert captured["retain_for_retry"] is True


@pytest.mark.parametrize(
    ("result", "expected_code", "expected_message"),
    [
        (
            _KillResult(
                False,
                "No agent found with name 'missing'",
                reason="not_found",
            ),
            4,
            "No agent found",
        ),
        (
            _KillResult(
                False,
                "Agent 'done' already completed",
                reason="already_completed",
            ),
            5,
            "already completed",
        ),
        (
            _KillResult(
                False,
                "Could not find PID for agent 'stale'",
                reason="missing_pid",
            ),
            5,
            "Could not find PID",
        ),
        (
            _KillResult(
                False,
                "Permission denied killing agent 'alpha' (PID 1234)",
                reason="permission_denied",
            ),
            6,
            "Permission denied",
        ),
    ],
)
def test_kill_mobile_agent_maps_lifecycle_errors(
    monkeypatch,
    result: _KillResult,
    expected_code: int,
    expected_message: str,
) -> None:
    monkeypatch.setattr(mobile_agents, "kill_named_agent", lambda *_a, **_k: result)
    stderr = io.StringIO()

    code = handle_mobile_agent_bridge(
        argparse.Namespace(mobile_agent_bridge_subcommand="kill-agent"),
        stdin=io.StringIO('{"schema_version":1,"name":"alpha"}'),
        stderr=stderr,
    )

    assert code == expected_code
    assert expected_message in stderr.getvalue()


def test_fork_mobile_agent_composes_fork_prompt_and_launches(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    agent = _agent(tmp_path, name="athena.worker")
    captured: dict[str, object] = {}

    def fake_launch(prompt: str, request: dict, **kwargs: object) -> dict[str, object]:
        captured["prompt"] = prompt
        return {"schema_version": 1, "primary": {"name": "athena.fork"}}

    monkeypatch.setattr(lifecycle, "find_mobile_agent_summary", lambda name: agent)
    monkeypatch.setattr(lifecycle, "launch_mobile_prompt", fake_launch)
    monkeypatch.setattr(
        lifecycle, "persist_last_mobile_project_context", lambda *_a, **_k: None
    )
    payload = lifecycle.fork_mobile_agent(
        {"schema_version": 1, "name": "athena.worker", "prompt": "continue"}
    )
    assert captured["prompt"] == "#fork:athena.worker continue"
    assert payload["source_agent"] == "athena.worker"
    assert payload["launch"]["primary"]["name"] == "athena.fork"


def test_retry_mobile_agent_prefers_artifact_prompt_and_allocates_name(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path))
    monkeypatch.setattr(mobile_agents, "list_all_agents", lambda: [])
    artifact_dir = tmp_path / "projects" / "sase" / "artifacts" / "ace-run" / "ts1"
    artifact_dir.mkdir(parents=True)
    (artifact_dir / "raw_xprompt.md").write_text("%id:alpha\nDo work", encoding="utf-8")
    store = tmp_path / "mobile_gateway" / "agent_launch_contexts.jsonl"
    store.parent.mkdir(parents=True)
    store.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "agent_name": "alpha",
                "artifact_dir": str(artifact_dir),
                "artifacts_timestamp": "ts1",
                "project": "sase",
                "prompt_snapshot": "fallback prompt",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    captured: list[str] = []

    def fake_launch(prompt: str) -> list[AgentLaunchResult]:
        captured.append(prompt)
        return [
            AgentLaunchResult(
                pid=333,
                workspace_num=0,
                workspace_dir="/tmp/ws",
                output_path="/tmp/out",
                project_name="sase",
                timestamp="260506_150000",
            )
        ]

    monkeypatch.setattr(mobile_agents, "launch_agents_from_cwd", fake_launch)
    monkeypatch.setattr(mobile_agents, "allocate_retry_name", lambda _name: "alpha.r0")

    payload = _retry_mobile_agent(
        {"schema_version": 1, "name": "alpha", "request_id": "req-retry-1"}
    )

    assert captured == ["%id:alpha.r0\nDo work"]
    assert payload["source_agent"] == "alpha"
    assert payload["launch"]["primary"]["name"] == "alpha.r0"
    contexts = store.read_text(encoding="utf-8")
    assert '"agent_name": "alpha.r0"' in contexts
    assert '"source_agent_name": "alpha"' in contexts
    assert '"request_id": "req-retry-1"' in contexts


def test_retry_mobile_agent_session_phase_allocates_base_and_preserves_source(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path))
    monkeypatch.setattr(mobile_agents, "list_all_agents", lambda: [])
    artifact_dir = tmp_path / "projects" / "sase" / "artifacts" / "ace-run" / "ts1"
    artifact_dir.mkdir(parents=True)
    (artifact_dir / "raw_xprompt.md").write_text(
        "%id:alpha\n%auto\nDo work",
        encoding="utf-8",
    )
    store = tmp_path / "mobile_gateway" / "agent_launch_contexts.jsonl"
    store.parent.mkdir(parents=True)
    store.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "agent_name": "alpha--plan",
                "artifact_dir": str(artifact_dir),
                "artifacts_timestamp": "ts1",
                "project": "sase",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    allocated_from: list[str] = []
    launched_prompts: list[str] = []
    monkeypatch.setattr(
        mobile_agents,
        "allocate_retry_name",
        lambda name: allocated_from.append(name) or "alpha.r0",
    )
    monkeypatch.setattr(
        mobile_agents,
        "launch_agents_from_cwd",
        lambda prompt: (
            launched_prompts.append(prompt)
            or [
                AgentLaunchResult(
                    pid=335,
                    workspace_num=0,
                    workspace_dir="/tmp/ws",
                    output_path="/tmp/out",
                    project_name="sase",
                    timestamp="260506_150002",
                )
            ]
        ),
    )

    payload = _retry_mobile_agent(
        {
            "schema_version": 1,
            "name": "alpha--plan",
            "request_id": "agent-session-retry",
        }
    )

    assert allocated_from == ["alpha"]
    assert launched_prompts == ["%id:alpha.r0\n%auto\nDo work"]
    assert payload["source_agent"] == "alpha--plan"
    assert payload["launch"]["primary"]["name"] == "alpha.r0"
    retry_context = json.loads(store.read_text(encoding="utf-8").splitlines()[-1])
    assert retry_context["source_agent_name"] == "alpha--plan"
    assert retry_context["retry_of_agent"] == "alpha--plan"


def test_retry_mobile_agent_falls_back_to_mobile_kill_context(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path))
    monkeypatch.setattr(mobile_agents, "list_all_agents", lambda: [])
    context_dir = tmp_path / "mobile_gateway" / "agent_kill_contexts"
    context_dir.mkdir(parents=True)
    (context_dir / "killed.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "agent_name": "killed",
                "raw_prompt": "Do killed work",
            }
        ),
        encoding="utf-8",
    )
    captured: list[str] = []
    monkeypatch.setattr(
        mobile_agents,
        "allocate_retry_name",
        lambda _name: "killed.r0",
    )
    monkeypatch.setattr(
        mobile_agents,
        "launch_agents_from_cwd",
        lambda prompt: (
            captured.append(prompt)
            or [
                AgentLaunchResult(
                    pid=334,
                    workspace_num=0,
                    workspace_dir="/tmp/ws",
                    output_path="/tmp/out",
                    project_name="sase",
                    timestamp="260506_150001",
                )
            ]
        ),
    )

    payload = _retry_mobile_agent({"schema_version": 1, "name": "killed"})

    assert captured == ["%id:killed.r0\nDo killed work"]
    assert payload["source_agent"] == "killed"


def test_retry_mobile_agent_missing_context_returns_not_found(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path))
    monkeypatch.setattr(mobile_agents, "list_all_agents", lambda: [])
    stderr = io.StringIO()

    code = handle_mobile_agent_bridge(
        argparse.Namespace(mobile_agent_bridge_subcommand="retry-agent"),
        stdin=io.StringIO('{"schema_version":1,"name":"missing"}'),
        stderr=stderr,
    )

    assert code == 4
    assert "No retry context found" in stderr.getvalue()


# --- What a retry keeps from its source --------------------------------------

_GENERATION = "20260716010101"


@dataclass
class _PhoneRetries:
    """Retries that run for real up to the process start."""

    home: Path
    launches: list[dict[str, Any]] = field(default_factory=list)
    spawns: list[dict[str, Any]] = field(default_factory=list)

    def source(self, prompt: str, *, when: str = _GENERATION, **meta: Any) -> Path:
        """Write a finished agent and the phone's stored launch of it."""
        run = self.home / "projects/proj/artifacts/ace-run" / when
        run.mkdir(parents=True)
        (run / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")
        (run / "done.json").write_text('{"outcome": "failed"}', encoding="utf-8")
        (run / "raw_prompt.md").write_text(prompt, encoding="utf-8")
        store = self.home / "mobile_gateway/agent_launch_contexts.jsonl"
        store.parent.mkdir(parents=True, exist_ok=True)
        with store.open("a", encoding="utf-8") as handle:
            row = {"agent_name": meta["name"], "artifact_dir": str(run)}
            handle.write(json.dumps(row) + "\n")
        rebuild_name_registry()
        return run

    def member(
        self, role: str, prompt: str, *, clan: str = "sase-9", **meta: Any
    ) -> Path:
        facts = {
            "name": f"{clan}.{role}",
            AGENT_CLAN_FIELD: clan,
            AGENT_CLAN_GENERATION_FIELD: _GENERATION,
            AGENT_CLAN_TRIBE_FIELD: "research",
            "launch_bead_id": "sase-9",
        }
        return self.source(prompt, **{**facts, **meta})

    def retry(self, name: str, **request: Any) -> list[dict[str, Any]]:
        """Retry *name* and return the metadata each started runner would write."""
        self.launches.clear()
        self.spawns.clear()
        payload = _retry_mobile_agent({"schema_version": 1, "name": name, **request})
        assert payload["source_agent"] == name
        metas = [
            self._boot(
                spawn, self.home / f"projects/home/artifacts/ace-run/2027{index}"
            )
            for index, spawn in enumerate(self.spawns)
        ]
        if metas:
            assert payload["launch"]["primary"]["name"] in {
                meta["name"] for meta in metas
            }
        return metas

    def _boot(self, spawn: dict[str, Any], run: Path) -> dict[str, Any]:
        env = spawn["extra_env"]
        info = _extract_runner_metadata(
            spawn["prompt"],
            artifacts_dir=run,
            env={key: env[key] for key in _RUNNER_ENV & set(env)},
        )
        # The bootstrap records the launch bead before it reads the prompt.
        return {**launch_bead_fields_from_env(env), **info.meta}


_RUNNER_ENV = {
    CLAN_MEMBERSHIP_ENV,
    CLAN_TRIBE_HANDOFF_ENV,
    SASE_LAUNCH_BEAD_ID_ENV,
    SASE_LAUNCH_BEAD_CLOSE_EVENT_ENV,
}


@pytest.fixture
def phone(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _PhoneRetries:
    home = tmp_path / ".sase"
    monkeypatch.setenv("SASE_HOME", str(home))
    for name in _RUNNER_ENV:
        monkeypatch.delenv(name, raising=False)
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.chdir(outside)
    phone = _PhoneRetries(home)
    real_launch = deps._real_launch_agents_from_cwd

    def _launch(prompt: str, **kwargs: Any) -> list[AgentLaunchResult]:
        phone.launches.append({"prompt": prompt, **kwargs})
        return real_launch(prompt, **kwargs)

    def _spawn(**kwargs: Any) -> AgentLaunchResult:
        phone.spawns.append(kwargs)
        return spawn_result_with_planned_name(**kwargs)

    monkeypatch.setattr(deps, "_real_launch_agents_from_cwd", _launch)
    monkeypatch.setattr("sase.agent.launcher.spawn_agent_subprocess", _spawn)
    monkeypatch.setattr(
        "sase.agent.names.ensure_historical_auto_name_migration", lambda: None
    )
    monkeypatch.setattr(mobile_agents, "list_all_agents", lambda: [])
    return phone


def _bob_binds(meta: dict[str, Any]) -> bool:
    """Bob's rule: only the swarm's owner binds, and a clan of no kind is no swarm."""
    clan = meta.get(AGENT_CLAN_FIELD)
    tribe = meta.get(AGENT_CLAN_TRIBE_FIELD) or meta.get("clan_tribe")
    swarm = bool(clan) and (tribe == "research" or clan.startswith("research."))
    return not swarm or meta["name"] in {f"{clan}.final", f"{clan}.plan"}


@pytest.mark.parametrize("clan", ["sase-9", "km", "research.sase-9"])
def test_a_retried_researcher_stays_in_its_swarm(
    phone: _PhoneRetries, clan: str
) -> None:
    phone.member("cdx", f"%id(!cdx, clan={clan}) Study", clan=clan)

    [meta] = phone.retry(f"{clan}.cdx")

    [launch] = phone.launches
    assert launch["prompt"] == f"%id(cdx.r0, clan={clan})\nStudy"
    assert launch["origin"] == "typed"
    assert meta["name"] == f"{clan}.cdx.r0"
    assert meta[AGENT_CLAN_FIELD] == clan
    assert meta[AGENT_CLAN_GENERATION_FIELD] == _GENERATION
    assert meta[AGENT_CLAN_TRIBE_FIELD] == "research"
    # It only joins, so it neither sets the clan's tribe nor owns the bead.
    assert "clan_tribe" not in meta and "bead_id" not in meta
    assert meta["launch_bead_id"] == "sase-9"
    assert _is_research_run(meta["name"], meta)
    assert not _bob_binds(meta)


def test_a_templated_clan_resolves_to_the_one_the_source_ran_in(
    phone: _PhoneRetries,
) -> None:
    phone.member("cdx", "%id(cdx, clan={@1})\nStudy", clan="km")
    [meta] = phone.retry("km.cdx")
    assert (meta["name"], meta[AGENT_CLAN_FIELD]) == ("km.cdx.r0", "km")
    assert meta[AGENT_CLAN_GENERATION_FIELD] == _GENERATION


def test_a_retried_declarer_joins_the_generation_it_declared(
    phone: _PhoneRetries,
) -> None:
    phone.member(
        "final",
        "%clan(sase-9, tribe=research) %id(!sase-9.final, bead=sase-9)\nLead",
        clan_tribe="research",
        bead_id="sase-9",
    )

    [meta] = phone.retry("sase-9.final")

    [launch] = phone.launches
    assert launch["prompt"] == "%id(final.r0, clan=sase-9, bead=sase-9)\nLead"
    assert meta["name"] == "sase-9.final.r0"
    assert meta[AGENT_CLAN_GENERATION_FIELD] == _GENERATION
    assert meta[AGENT_CLAN_TRIBE_FIELD] == "research"
    assert meta["bead_id"] == "sase-9"
    [env] = launch["segment_extra_env"]
    # The runner records the bead that the prompt names.
    assert set(env) == {CLAN_TRIBE_HANDOFF_ENV}


@pytest.mark.parametrize(
    ("name", "prompt", "expected"),
    [
        ("sase-9.plan", "%id(!plan, clan=sase-9, bead=sase-9)\nPlan", "sase-9"),
        # A later turn's prompt names neither its agent nor the clan.
        ("sase-9.plan--code", "Implement the approved plan.", None),
    ],
)
def test_a_planner_is_a_clan_member_and_not_a_turn_of_a_session(
    phone: _PhoneRetries, name: str, prompt: str, expected: str | None
) -> None:
    turn = {"agent_session": "sase-9.plan"} if "--" in name else {}
    phone.member("plan", prompt, name=name, bead_id="sase-9", **turn)

    [meta] = phone.retry(name)

    assert meta["name"] == "sase-9.plan.r0"
    assert meta[AGENT_CLAN_FIELD] == "sase-9"
    assert meta[AGENT_CLAN_GENERATION_FIELD] == _GENERATION
    assert meta[AGENT_CLAN_TRIBE_FIELD] == "research"
    assert meta.get("bead_id") == expected


def test_the_facts_are_read_before_the_source_is_killed(
    phone: _PhoneRetries, monkeypatch: pytest.MonkeyPatch
) -> None:
    phone.source("%id(final, clan=sase-9)\nLead", when="20260716010100", **_FINAL)
    run = phone.member("cdx", "%id(!cdx, clan=sase-9)\nStudy")

    def _kill(name: str, **_kwargs: Any) -> _KillResult:
        shutil.rmtree(run)
        return _KillResult(True, f"Killed agent '{name}'", status="killed")

    monkeypatch.setattr(mobile_agents, "kill_named_agent", _kill)
    [meta] = phone.retry("sase-9.cdx", kill_source_first=True)
    assert not run.exists()
    assert meta["launch_bead_id"] == "sase-9"
    assert meta[AGENT_CLAN_TRIBE_FIELD] == "research"


_FINAL = {
    "name": "sase-9.final",
    AGENT_CLAN_FIELD: "sase-9",
    AGENT_CLAN_GENERATION_FIELD: _GENERATION,
}


def test_a_prompt_that_cannot_be_retried_does_not_cost_the_source(
    phone: _PhoneRetries, monkeypatch: pytest.MonkeyPatch
) -> None:
    phone.member("cdx", "%id(!cdx, clan=sase-9)\nStudy")
    monkeypatch.setattr(
        mobile_agents,
        "kill_named_agent",
        lambda *_a, **_k: pytest.fail("killed before the retry was ready"),
    )
    with pytest.raises(MobileAgentBridgeError, match="Cannot retry 'sase-9.cdx'"):
        phone.retry(
            "sase-9.cdx",
            kill_source_first=True,
            prompt_override="%id(!cdx, clan=sase-9)\n%id(!cld, clan=sase-9)\nBoth",
        )
    assert phone.launches == []


@pytest.mark.parametrize(
    ("override", "name", "env"),
    [
        # Still the same agent, with other words or another bead.
        ("%id(!cdx, clan=sase-9)\nLess", "sase-9.cdx.r0", {"tribe", "bead"}),
        ("Just less", "sase-9.cdx.r0", {"tribe", "bead"}),
        ("%id(cdx, clan=sase-9, bead=other-1)\nX", "sase-9.cdx.r0", {"tribe"}),
        # Moved to another clan, or taken out of its own.
        ("%id(!cdx, clan=other)\nX", "other.cdx.r0", set()),
        ("%id:sase-9.cdx\nX", "sase-9.cdx.r0", set()),
        ("%id:solo\nX", "sase-9.cdx.r0", set()),
    ],
)
def test_an_edited_retry_keeps_only_what_the_edit_leaves(
    phone: _PhoneRetries, override: str, name: str, env: set[str]
) -> None:
    phone.member("cdx", "%id(!cdx, clan=sase-9)\nStudy")

    [meta] = phone.retry("sase-9.cdx", prompt_override=override)

    assert meta["name"] == name
    assert (AGENT_CLAN_TRIBE_FIELD in meta) is ("tribe" in env)
    assert (meta.get("launch_bead_id") == "sase-9") is ("bead" in env)
    assert (meta.get("bead_id") == "other-1") is ("bead=other-1" in override)
    if not env:
        assert "segment_extra_env" not in phone.launches[0]


def test_only_the_segment_of_the_source_becomes_the_retry(
    phone: _PhoneRetries,
) -> None:
    phone.member("cdx", "%id(!cdx, clan=sase-9)\nStudy")
    other = "%id:solo\nSomething else"

    phone.retry(
        "sase-9.cdx",
        prompt_override=f"{other}\n---\n%id(!cdx, clan=sase-9)\nStudy again",
    )

    [launch] = phone.launches
    assert launch["prompt"] == (f"{other}\n---\n%id(cdx.r0, clan=sase-9)\nStudy again")
    unrelated, retried = launch["segment_extra_env"]
    assert unrelated is None
    assert retried[SASE_LAUNCH_BEAD_ID_ENV] == "sase-9"
    solo, member = phone.spawns
    assert SASE_LAUNCH_BEAD_ID_ENV not in solo["extra_env"]
    assert member["extra_env"][SASE_LAUNCH_BEAD_ID_ENV] == "sase-9"


def test_a_directory_that_now_holds_another_agent_proves_nothing(
    phone: _PhoneRetries,
) -> None:
    run = phone.member("cdx", "%id(!cdx, clan=sase-9)\nStudy")
    meta = json.loads((run / "agent_meta.json").read_text("utf-8"))
    (run / "agent_meta.json").write_text(json.dumps({**meta, "name": "someone"}))

    phone.retry("sase-9.cdx")

    [launch] = phone.launches
    assert launch["prompt"] == "%id(cdx.r0, clan=sase-9)\nStudy"
    assert "segment_extra_env" not in launch


def test_a_retry_outside_any_clan_keeps_its_launch_bead(phone: _PhoneRetries) -> None:
    phone.source("%id:alpha\nWork", name="alpha", launch_bead_id="sase-9")
    [meta] = phone.retry("alpha")
    assert (meta["name"], meta["launch_bead_id"]) == ("alpha.r0", "sase-9")
    [unrelated] = phone.retry("alpha", prompt_override="%id:solo\nOther work")
    assert "launch_bead_id" not in unrelated


def test_a_dry_run_validates_the_joined_name_and_starts_nothing(
    phone: _PhoneRetries,
) -> None:
    phone.member("cdx", "%id(!cdx, clan=sase-9)\nStudy")
    payload = _retry_mobile_agent(
        {"schema_version": 1, "name": "sase-9.cdx", "dry_run": True}
    )
    assert payload["launch"]["primary"]["name"] == "sase-9.cdx.r0"
    assert phone.launches == []
