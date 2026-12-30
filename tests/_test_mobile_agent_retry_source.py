"""Tests for what a mobile retry inherits from its source agent."""

from __future__ import annotations

from dataclasses import dataclass, field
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
from sase.agent.running import KillResult
from sase.axe.queue_weight_stamp import SASE_QUEUE_WEIGHT_ROLE_ENV
import sase.instructions._readout_build as readout
import sase.integrations._mobile_agent_deps as deps
from sase.integrations import mobile_agents
from sase.integrations._mobile_agent_common import MobileAgentBridgeError
from sase.integrations._mobile_agent_lifecycle import retry_mobile_agent
from tests import test_parallel_agent_session_metadata as session_metadata
from tests._multi_prompt_launcher_launch_helpers import spawn_result_with_planned_name
from tests._queue_role_weight_helpers import RELAUNCHED_ROLES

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
        payload = retry_mobile_agent({"schema_version": 1, "name": name, **request})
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
        info = session_metadata._extract_runner_metadata(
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
    swarm = clan and (tribe == "research" or clan.startswith("research."))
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
    assert readout._is_research_run(meta["name"], meta)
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

    def _kill(name: str, **_kwargs: Any) -> KillResult:
        shutil.rmtree(run)
        return KillResult(True, f"Killed agent '{name}'", status="killed")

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


@pytest.mark.parametrize("override", [None, "%id:sase-9.cdx.r0\nOn its own"])
@pytest.mark.parametrize("case", RELAUNCHED_ROLES)
def test_a_retry_keeps_the_weight_role_inside_and_outside_its_clan(
    phone: _PhoneRetries, case: str, override: str | None
) -> None:
    facts, role = RELAUNCHED_ROLES[case]
    phone.member("cdx", "%id(!cdx, clan=sase-9)\nWork", **facts)
    phone.retry("sase-9.cdx", **({"prompt_override": override} if override else {}))
    [spawn] = phone.spawns
    assert spawn["extra_env"].get(SASE_QUEUE_WEIGHT_ROLE_ENV) == role


def test_a_dry_run_validates_the_joined_name_and_starts_nothing(
    phone: _PhoneRetries,
) -> None:
    phone.member("cdx", "%id(!cdx, clan=sase-9)\nStudy")
    payload = retry_mobile_agent(
        {"schema_version": 1, "name": "sase-9.cdx", "dry_run": True}
    )
    assert payload["launch"]["primary"]["name"] == "sase-9.cdx.r0"
    assert phone.launches == []
