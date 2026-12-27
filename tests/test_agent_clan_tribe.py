"""Every member of a launch keeps the tribe that the launch declared for its clan."""

from __future__ import annotations

from collections.abc import Mapping
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from sase.agent.clan_membership import (
    AGENT_CLAN_FIELD,
    AGENT_CLAN_GENERATION_FIELD,
    AGENT_CLAN_TRIBE_FIELD,
    CLAN_MEMBERSHIP_ENV,
    CLAN_TRIBE_HANDOFF_ENV,
    ClanMembershipPlan,
    clan_tribe_handoff_env,
    continued_clan_tribe_env,
    decode_clan_membership_plan,
    encode_clan_membership_plan,
    preserved_clan_membership_plan,
    with_launch_tribe,
)
from sase.agent.launch_admission_clans import (
    record_declared_clan_tribes,
    unit_clan_tribe_env,
)
from sase.agent.launch_admission_runtime import dispatch_agent_unit
from sase.agent.detached_child import agent_session_attach_env, spawn_detached_child
from sase.axe.run_agent_helpers import create_followup_artifacts
from sase.bead.changes.origin import bead_event_origin
from sase.core.agent_clan_record import load_clan_record
from sase.core.agent_launch_facade import plan_typed_launch_units
from sase.instructions._readout_build import _is_research_run
from tests.test_launch_bead import _attach_plan, _write_meta
from tests.test_parallel_agent_session_launch import (
    _launch_with_captured_spawns,
    _persist_first_clan_member,
)
from tests.test_parallel_agent_session_metadata import _extract_runner_metadata

GENERATION = "20260716010101"
MEMBER = {
    "name": "sase-9.cdx",
    AGENT_CLAN_FIELD: "sase-9",
    AGENT_CLAN_GENERATION_FIELD: GENERATION,
    AGENT_CLAN_TRIBE_FIELD: "research",
}
HANDOFF = {
    CLAN_TRIBE_HANDOFF_ENV: json.dumps(
        {"clan_name": "sase-9", "generation": GENERATION, "tribe": "research"},
        sort_keys=True,
    )
}


@pytest.fixture(autouse=True)
def sase_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / ".sase"
    monkeypatch.setenv("SASE_HOME", str(home))
    monkeypatch.delenv(CLAN_MEMBERSHIP_ENV, raising=False)
    monkeypatch.delenv(CLAN_TRIBE_HANDOFF_ENV, raising=False)
    return home


def _payloads(calls: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {
        call["extra_env"]["SASE_AGENT_PLANNED_NAME"]: json.loads(
            call["extra_env"][CLAN_MEMBERSHIP_ENV]
        )
        for call in calls
    }


def _handoff(env: Mapping[str, str] | None) -> dict[str, str]:
    return {
        key: value
        for key, value in (env or {}).items()
        if key == CLAN_TRIBE_HANDOFF_ENV
    }


# --- The launch that declares it --------------------------------------------


def test_a_declared_launch_names_its_tribe_on_every_member(sase_home: Path) -> None:
    calls = _launch_with_captured_spawns(
        [
            "%id(cdx, clan=sase-9)\nStudy",
            "%clan(sase-9, tribe=research)\n%id:sase-9.final\nLead",
        ]
    )
    # An already expanded swarm has no member list, but it still has a tribe.
    assert {
        name: (payload.get("tribe"), payload.get("members"))
        for name, payload in _payloads(calls).items()
    } == {"sase-9.cdx": ("research", None), "sase-9.final": ("research", None)}

    runs = sase_home / "projects/sase/artifacts/ace-run"
    metas = [
        _extract_runner_metadata(
            str(call["prompt"]),
            artifacts_dir=runs / f"2026071601010{index}",
            env={CLAN_MEMBERSHIP_ENV: call["extra_env"][CLAN_MEMBERSHIP_ENV]},  # type: ignore[index]
        ).meta
        for index, call in enumerate(calls)
    ]
    assert [meta[AGENT_CLAN_TRIBE_FIELD] for meta in metas] == ["research"] * 2
    # The launch fact leaves the effective tribe where it was.
    assert [meta.get("clan_tribe") for meta in metas] == [None, "research"]


def test_a_member_that_a_typed_plan_starts_alone_gets_the_declared_tribe(
    tmp_path: Path,
) -> None:
    plan = plan_typed_launch_units(
        "%id(cdx, clan=sase-9)\nStudy\n---\n"
        "%clan(sase-9, tribe=research)\n%id:sase-9.final\nLead\n---\n"
        "%id(solo, clan=other)\nJoin",
        selected_project="sase",
    )
    joiner, declarer, stranger = plan.units
    assert unit_clan_tribe_env(tmp_path, joiner) == {}
    record_declared_clan_tribes(tmp_path, plan)
    assert unit_clan_tribe_env(tmp_path, joiner) == clan_tribe_handoff_env(
        "sase-9", "research"
    )
    # The declarer names its tribe itself, and nobody declared the other clan.
    assert unit_clan_tribe_env(tmp_path, declarer) == {}
    assert unit_clan_tribe_env(tmp_path, stranger) == {}
    assert unit_clan_tribe_env(None, joiner) == {}

    sent: dict[str, str] = {}
    with patch(
        "sase.agent.launcher.launch_agents_from_cwd",
        side_effect=lambda _prompt, **kwargs: sent.update(kwargs["extra_env"]) or [],
    ):
        dispatch_agent_unit(joiner, "f" * 64, admission_dir=tmp_path)
    assert _handoff(sent) == clan_tribe_handoff_env("sase-9", "research")


def test_an_ordinary_joiner_has_no_launch_tribe(sase_home: Path) -> None:
    _launch_with_captured_spawns(["%clan(sase-9, tribe=research)\n%id:sase-9.a\nA"])
    [joiner] = _launch_with_captured_spawns(["%id(b, clan=sase-9)\nB"])
    payload = joiner["extra_env"][CLAN_MEMBERSHIP_ENV]  # type: ignore[index]
    assert "tribe" not in json.loads(payload)

    meta = _extract_runner_metadata(
        "%id(b, clan=sase-9)\nB",
        artifacts_dir=sase_home / "projects/sase/artifacts/ace-run/20260716010109",
        env={CLAN_MEMBERSHIP_ENV: payload},
    ).meta
    assert AGENT_CLAN_TRIBE_FIELD not in meta


def test_an_undeclared_tribe_stays_out_of_the_payload() -> None:
    calls = _launch_with_captured_spawns(["%clan:sase-9\n%id:sase-9.a\nA"])
    assert "tribe" not in _payloads(calls)["sase-9.a"]


@pytest.mark.parametrize(("stored", "tribe"), [("research", "research"), (7, None)])
def test_a_plan_round_trips_and_ignores_a_malformed_tribe(
    stored: object, tribe: str | None
) -> None:
    expected = ClanMembershipPlan("sase-9", GENERATION, tribe=tribe)
    assert preserved_clan_membership_plan(
        {**MEMBER, AGENT_CLAN_TRIBE_FIELD: stored}
    ) == (expected)
    raw = {"clan_name": "sase-9", "generation": GENERATION, "tribe": stored}
    assert decode_clan_membership_plan(json.dumps(raw)) == expected
    assert (
        decode_clan_membership_plan(encode_clan_membership_plan(expected)) == expected
    )


def test_a_bare_auto_named_swarm_names_members_prose_and_the_next_agents(
    sase_home: Path,
) -> None:
    swarm = [
        "%id(cdx, clan={@1})\nStudy.",
        "%clan({@1}, tribe=research)\n%id:{@1}.final\n%wait:{@1}.cdx\nRead `{@1}.cdx`.",
    ]
    groups: list[str | None] = ["macro:research_swarm:0"] * 2
    first = _launch_with_captured_spawns(swarm, template_groups=groups)
    _persist_first_clan_member(sase_home, first[0])
    second = _launch_with_captured_spawns(swarm, template_groups=groups)
    _persist_first_clan_member(sase_home, second[0])
    [plain] = _launch_with_captured_spawns(["Just one agent."])

    names = [list(_payloads(calls)) for calls in (first, second)]
    clans = [members[0].removesuffix(".cdx") for members in names]
    assert names == [[f"{clan}.cdx", f"{clan}.final"] for clan in clans]
    assert len(set(clans)) == 2 and not any("." in clan for clan in clans)
    for clan, calls in zip(clans, (first, second), strict=True):
        assert f"%wait:{clan}.cdx" in str(calls[1]["prompt"])
        assert f"Read `{clan}.cdx`." in str(calls[1]["prompt"])
        assert all(p["tribe"] == "research" for p in _payloads(calls).values())
    plain_name = plain["extra_env"]["SASE_AGENT_PLANNED_NAME"]  # type: ignore[index]
    assert plain_name not in clans


# --- Later turns and relaunches ---------------------------------------------


def test_a_runner_refresh_keeps_the_launch_tribe(sase_home: Path) -> None:
    run = sase_home / "projects/sase/artifacts/ace-run" / GENERATION
    plan = ClanMembershipPlan("sase-9", GENERATION, tribe="research")
    prompt = "%id(cdx, clan=sase-9)\nStudy"
    first = _extract_runner_metadata(
        prompt,
        artifacts_dir=run,
        env={CLAN_MEMBERSHIP_ENV: encode_clan_membership_plan(plan)},
    )
    assert first.meta[AGENT_CLAN_TRIBE_FIELD] == "research"
    again = _extract_runner_metadata(prompt, artifacts_dir=run)
    assert again.meta[AGENT_CLAN_TRIBE_FIELD] == "research"
    record = load_clan_record("sase-9") or {}
    assert not any("tribe" in item for item in record.get("generations", {}).values())


def test_an_in_process_follow_up_is_still_a_research_run() -> None:
    base = {**MEMBER, "name": "sase-9.audio--0", "agent_session": "sase-9.audio"}
    created = create_followup_artifacts(
        "proj",
        base,
        "--next",
        GENERATION,
        agent_name_override="sase-9.audio--next",
    )
    meta = json.loads((Path(created) / "agent_meta.json").read_text("utf-8"))
    assert meta["name"] == "sase-9.audio--next"
    assert _is_research_run(meta["name"], meta)


@pytest.mark.parametrize("known_to_launcher", [True, False])
def test_an_attached_turn_takes_the_tribe_of_the_clan_it_inherits(
    tmp_path: Path, known_to_launcher: bool
) -> None:
    from sase.axe.run_agent_directive_metadata_build import _add_agent_session_metadata

    parent = _write_meta(tmp_path / "parent", {} if known_to_launcher else MEMBER)
    plan = _attach_plan(
        parent,
        parent_agent_clan="sase-9",
        parent_agent_clan_generation=GENERATION,
        parent_agent_clan_tribe="research" if known_to_launcher else None,
    )
    sent = json.loads(agent_session_attach_env(plan)["SASE_AGENT_SESSION_ATTACH"])
    assert sent["parent_agent_clan_tribe"] == plan.parent_agent_clan_tribe
    meta: dict[str, Any] = {}
    with patch(
        "sase.agent.agent_session_attach.promote_agent_session_parent_for_attach"
    ):
        _add_agent_session_metadata(meta, plan)
    assert meta[AGENT_CLAN_TRIBE_FIELD] == "research"
    assert "clan_tribe" not in meta


def test_a_detached_retry_a_restart_and_a_start_over_hand_the_tribe_on(
    tmp_path: Path,
) -> None:
    from sase.agent.hijack._release_effects import _carry_launch_bead
    from sase.agent.restart import execute_agent_restart
    from tests._agent_restart_helpers import (
        dummy_plan,
        make_restartable_agent,
        successful_kill,
    )

    failed = _write_meta(tmp_path / "failed", MEMBER)
    spawned: dict[str, Any] = {}
    with patch(
        "sase.agent.hijack.spawn_guard.latch_guard_from_predecessor", return_value=None
    ):
        spawn_detached_child(
            project_name="proj",
            project_file=str(tmp_path / "proj.sase"),
            prompt="%id(cdx, clan=sase-9)\nTry again",
            workspace_dir=str(tmp_path),
            workspace_num=1,
            cl_name="proj",
            transfer_from_pid=None,
            timestamp="20261223120000",
            spawn_fn=lambda **kwargs: spawned.update(kwargs),  # type: ignore[arg-type,func-returns-value]
            predecessor_artifacts_dir=str(failed),
        )
    assert _handoff(spawned["extra_env"]) == HANDOFF

    launched: dict[str, Any] = {}

    def launch(_prompt: object, **kwargs: Any) -> list[Any]:
        launched.update(kwargs)
        return []

    artifacts = make_restartable_agent(tmp_path / "restart")
    with (
        bead_event_origin("host"),
        patch("sase.agent.running.kill_named_agent", return_value=successful_kill()),
        patch("sase.agent.force_reuse_launch.apply_force_reuse_launch"),
        patch("sase.agent.launch_cwd.launch_agents_from_cwd", side_effect=launch),
    ):
        execute_agent_restart(dummy_plan(artifacts, meta=dict(MEMBER)))
    assert [_handoff(env) for env in launched["segment_extra_env"]] == [HANDOFF]

    reuse_plan = SimpleNamespace(segment_envs=[None])
    record = {
        "artifacts_dir": str(failed),
        "project_file": str(tmp_path / "proj" / "proj.sase"),
    }
    _carry_launch_bead(record, reuse_plan)
    assert reuse_plan.segment_envs == [HANDOFF]


@pytest.mark.parametrize(
    ("prompt", "expected"),
    [
        ("%id(!cdx, clan=sase-9)\nStudy", HANDOFF),
        # The runner records a bead the prompt names, but nothing names the tribe.
        ("%id(!cdx, clan=sase-9, bead=sase-9)\nStudy", HANDOFF),
        ("%id(!cdx, clan=other)\nStudy", {}),
        ("%id(!sase-9.cdx)\nStudy", {}),
    ],
)
def test_a_relaunch_from_the_tui_keeps_the_tribe_only_inside_the_clan(
    sase_home: Path, prompt: str, expected: dict[str, str]
) -> None:
    from sase.agent.relaunch_bead import with_relaunched_launch_beads

    replaced = _write_meta(
        sase_home / "projects/proj/artifacts/ace-run" / GENERATION, MEMBER
    )
    with patch(
        "sase.agent.names.find_named_agent",
        return_value=SimpleNamespace(artifacts_dir=str(replaced)),
    ):
        envs = with_relaunched_launch_beads(prompt)
    assert [_handoff(env) for env in envs or [None]] == [expected]


def test_a_handoff_applies_once_and_only_to_the_generation_it_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    joined = ClanMembershipPlan("sase-9", GENERATION)
    assert continued_clan_tribe_env(MEMBER) == HANDOFF
    assert continued_clan_tribe_env({"name": "solo"}) == {}
    assert clan_tribe_handoff_env("sase-9", None) == {}

    def boot(env: dict[str, str], plan: ClanMembershipPlan) -> str | None:
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        filled = with_launch_tribe(plan, declared_tribe=None)
        assert CLAN_TRIBE_HANDOFF_ENV not in os.environ
        return None if filled is None else filled.tribe

    assert boot(HANDOFF, joined) == "research"
    assert boot({}, joined) is None, "a nested launch must not inherit it"
    assert boot(HANDOFF, ClanMembershipPlan("sase-9", "20270101000000")) is None
    assert boot(HANDOFF, ClanMembershipPlan("other", GENERATION)) is None
    assert boot({CLAN_TRIBE_HANDOFF_ENV: "not json"}, joined) is None
    any_generation = clan_tribe_handoff_env("sase-9", "research")
    assert boot(any_generation, joined) == "research"


# --- Reading it back ---------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "meta", "expected"),
    [
        ("sase-9.cdx", {"agent_clan_tribe": "research"}, True),
        ("sase-9.final", {"clan_tribe": "research"}, True),
        ("sase-9.1.1", {"agent_clan_tribe": "epic", "clan_tribe": "epic"}, False),
        ("sase-9.cdx", {"agent_clan": "sase-9"}, False),
        # A later retag of the clan does not change what the run was.
        ("sase-9.cdx", {"agent_clan_tribe": "research", "clan_tribe": "misc"}, True),
        ("research.7.cdx", {"clan_tribe": "misc"}, True),
        ("km.cdx", {"agent_clan": "research.km"}, True),
    ],
)
def test_the_launch_tribe_decides_what_counts_as_research(
    name: str, meta: dict[str, Any], expected: bool
) -> None:
    assert _is_research_run(name, meta) is expected
