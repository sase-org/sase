"""Which approved launch requests go through typed admission, and which do not."""

from __future__ import annotations

import io
import json
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from sase.agent.clan_membership import CLAN_MEMBERSHIP_ENV
from sase.agent.launch_request import (
    StagedLaunchRequestCreationResult,
    create_launch_approval_request,
    execute_launch_gate_command,
)
from sase.agent.launch_request_followup import launch_next_action
from sase.agent.launch_request_response import dispatch_approved_launch_request
from sase.agent.launch_request_types import LaunchRequestError
from sase.agent.launch_types import AgentLaunchResult
from sase.agent.staged_handoff import read_staged_handoff
from sase.gate_turn.publisher import publish_staged_gate
from sase.macro.directives import extract_prompt_directives
from sase.macro.models import InputArg, Macro
from tests._macro_swarm_helpers import patch_catalog, xp
from tests._multi_prompt_launcher_launch_helpers import spawn_result_with_planned_name
from tests.monitor._fixtures import make_starter_agent, write_project_file

_CONDITION = "%if::\n```bash\ntest -f x\n```\n"


@pytest.fixture(autouse=True)
def _home(gate_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sase.agent.names import reset_name_registry_caches_for_tests

    del gate_home
    pytest.importorskip("sase_core_rs")
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.setenv("SASE_PROMPT_AUTHORSHIP", "human")
    monkeypatch.delenv("SASE_AGENT", raising=False)
    monkeypatch.chdir(tmp_path)
    reset_name_registry_caches_for_tests()


@pytest.fixture
def spawned() -> Iterator[list[dict[str, Any]]]:
    """Run real launches up to the spawn, recording what each would start."""
    calls: list[dict[str, Any]] = []

    def _spawn(**kwargs: Any) -> AgentLaunchResult:
        calls.append(kwargs)
        return spawn_result_with_planned_name(**kwargs)

    with (
        patch("sase.agent.launcher.spawn_agent_subprocess", side_effect=_spawn),
        patch(
            "sase.main.utils.ensure_project_file_and_get_workspace_num",
            return_value=(None, None, None),
        ),
    ):
        yield calls


@contextmanager
def _catalog(*macros: Macro) -> Iterator[None]:
    """Serve *macros* to swarm expansion and to ordinary expansion."""
    catalog = {macro.name: macro for macro in macros}
    with (
        patch_catalog(catalog),
        patch("sase.macro.processor.get_all_macros", return_value=catalog),
    ):
        yield


def _request(prompt: str, *, max_slots: int = 9) -> tuple[dict[str, Any], Path]:
    """Create a request, returning its payload and bundle."""
    result = create_launch_approval_request(
        {
            "schema_version": 1,
            "prompt": prompt,
            "reason": "pick a route",
            "max_slots": max_slots,
        }
    )
    payload = json.loads(result.request_path.read_text(encoding="utf-8"))["payload"]
    return payload, result.response_dir


# --- The regression ------------------------------------------------------------

_RESEARCH = xp(
    "research",
    "%id(a, clan=research.{@1})\nResearch {{ topic }} one way\n"
    "---\n%id(b, clan=research.{@1})\nResearch {{ topic }} another way\n"
    "---\n%clan(research.{@1}, tribe=research)\n%id:research.{@1}.final\n"
    "%wait:research.{@1}.a\n%wait:research.{@1}.b\nMerge the reports\n"
    "---\n%id(image, clan=research.{@1})\n%wait:research.{@1}.final\nDraw it",
    inputs=[InputArg(name="topic")],
)


def _become_agent(monkeypatch: pytest.MonkeyPatch) -> str:
    """Run the request inside an agent's turn, returning its artifacts dir."""
    write_project_file("requester")
    artifacts_dir = make_starter_agent(
        "requester",
        "20261214070000",
        "lane",
        agent_session="lane",
        agent_session_role="root",
    )
    monkeypatch.setenv("SASE_AGENT", "1")
    monkeypatch.setenv("SASE_AGENT_NAME", "lane")
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", artifacts_dir)
    monkeypatch.setenv("SASE_PROMPT_AUTHORSHIP", "agent")
    monkeypatch.delenv("SASE_FINALIZER_OWNED_TURN", raising=False)
    monkeypatch.delenv("SASE_NATIVE_HELPER", raising=False)
    return artifacts_dir


def _leave_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    """Return to the approver's environment, which marks no prompt as an agent's."""
    for key in (
        "SASE_AGENT",
        "SASE_AGENT_NAME",
        "SASE_ARTIFACTS_DIR",
        "SASE_PROMPT_AUTHORSHIP",
    ):
        monkeypatch.delenv(key)


def _approve_agent_request(
    prompt: str,
    *,
    max_slots: int,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Request *prompt* as an agent and approve it, as the gate command does.

    Returns the published gate envelope and the approve command's result.
    """
    artifacts_dir = _become_agent(monkeypatch)
    staged = create_launch_approval_request(
        {
            "schema_version": 1,
            "prompt": prompt,
            "reason": "need helpers",
            "max_slots": max_slots,
        }
    )
    assert isinstance(staged, StagedLaunchRequestCreationResult)
    handoff = read_staged_handoff(artifacts_dir)
    assert handoff is not None
    gate = publish_staged_gate(
        handoff["payload"],
        staged_id=str(handoff["staged_id"]),
        artifacts_dir=artifacts_dir,
    ).gate
    _leave_agent(monkeypatch)

    capsys.readouterr()
    monkeypatch.chdir(gate.bundle_path)
    monkeypatch.setattr(sys, "stdin", io.StringIO("{}"))
    assert execute_launch_gate_command("approve") == 0
    envelope = json.loads(gate.request_path.read_text(encoding="utf-8"))
    return envelope, json.loads(capsys.readouterr().out)


def test_an_agent_launched_swarm_starts_every_member_in_one_clan(
    spawned: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Regression: admission started the first two, then the lead crashed."""
    with _catalog(_RESEARCH):
        envelope, result = _approve_agent_request(
            "#research: swarms", max_slots=4, monkeypatch=monkeypatch, capsys=capsys
        )

    assert result == {
        "action": "approve",
        "dispatch_status": "launched",
        "launched_count": 4,
    }
    names = [call["extra_env"]["SASE_AGENT_PLANNED_NAME"] for call in spawned]
    clan = names[0].removesuffix(".a")
    assert names == [f"{clan}.{member}" for member in ("a", "b", "final", "image")]
    memberships = {call["extra_env"][CLAN_MEMBERSHIP_ENV] for call in spawned}
    assert [json.loads(raw)["clan_name"] for raw in memberships] == [clan]
    waits = [extract_prompt_directives(call["prompt"])[1].wait for call in spawned]
    assert waits == [[], [], [f"{clan}.a", f"{clan}.b"], [f"{clan}.final"]]

    followup = launch_next_action(
        envelope=envelope,
        response={
            "selected_option_ids": ["approve"],
            "option_results": [{"id": "approve", "result": result}],
        },
        gate_state="answered",
    )
    assert followup is not None
    assert "helpers were launched" in followup
    assert "partial or uncertain" not in followup


def test_an_approved_wait_becomes_a_waiting_agent(
    spawned: list[dict[str, Any]],
) -> None:
    _payload, bundle = _request("%wait:builder do x")

    assert dispatch_approved_launch_request(bundle).launched_count == 1
    assert spawned[0]["deferred_workspace"] is True
    assert "%wait:builder" in spawned[0]["prompt"]


def test_approval_runs_no_command_an_agent_wrote(
    spawned: list[dict[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The launcher expands macros in the approver's process, not the agent's."""
    say = xp("say", "{{ text }}", inputs=[InputArg(name="text")])
    ran = tmp_path / "ran"
    with _catalog(say):
        _approve_agent_request(
            f"do #say($(touch {ran}))\n---\ndo y",
            max_slots=2,
            monkeypatch=monkeypatch,
            capsys=capsys,
        )

    assert len(spawned) == 2
    assert not ran.exists()
    assert "SASE_PROMPT_AUTHORSHIP" not in os.environ


# --- Routing -------------------------------------------------------------------


@pytest.mark.parametrize(
    "prompt",
    [
        f"{_CONDITION}do x",
        '%proc("make all", cwd=/tmp)',
        "%hold(pending) do x",
        "%dispatch:apollo do x",
        "%wait(proc=build) do x",
        "do x\n---\n%w(unit=unit-1) do y",
        "#remote do x",
    ],
    ids=["if", "proc", "hold", "dispatch", "wait-proc", "wait-unit", "from-a-macro"],
)
def test_only_admission_can_launch_these(prompt: str) -> None:
    with _catalog(xp("remote", "%dispatch:apollo")):
        payload, _bundle = _request(prompt)

    assert len(payload["typed_plan"]["units"]) == payload["slot_count"]
    assert "launch_units" not in payload


@pytest.mark.parametrize(
    "prompt",
    [
        "do x",
        "do x\n---\ndo y",
        "%wait:builder do x",
        "%wait(time=5m) do x",
        "%wait(bead=sase-1) do x",
        "%clan:crew %id:crew.lead do x\n---\n%id(b, clan=crew) %wait:crew.lead do y",
        "%queue(capacity=2) do x",
        "%{%m:opus | %m:sonnet} do x",
        "%r:2 do x",
        "%hold(pending) %{%m:opus | %m:sonnet} do x",
        "explain `%dispatch:apollo`",
        "do x\n```\n%wait(proc=build)\n```",
    ],
)
def test_everything_else_launches_directly(prompt: str) -> None:
    payload, _bundle = _request(prompt)

    assert "typed_plan" not in payload
    assert payload["launch_units"]


@pytest.mark.parametrize(
    ("prompt", "directive"),
    [
        ("%dispatch:apollo %{%m:opus | %m:sonnet} do x", r"%dispatch"),
        ("%{%dispatch:apollo | %dispatch:mac} do x", r"%dispatch"),
        ("%dispatch:apollo do x\n---\n%{a | b} do y", r"%dispatch"),
        ("%wait(proc=build) %{a | b} do x", r"%wait\(proc=\.\.\.\)"),
        ("%wait(proc=build) %r:2 do x", r"%wait\(proc=\.\.\.\)"),
        ("do x\n---\n%wait(unit=unit-1) %{a | b} y", r"%wait\(unit=\.\.\.\)"),
        ("%hold(pending) %dispatch:apollo %{a | b} do x", r"%dispatch"),
    ],
)
def test_a_fan_out_neither_route_can_launch_is_refused(
    prompt: str, directive: str
) -> None:
    """The ordinary launcher would ignore the directive and start them all here."""
    with pytest.raises(
        LaunchRequestError, match=rf"^{directive} cannot .* one agent per `---` segment"
    ):
        _request(prompt)


# --- Errors an agent can still fix ---------------------------------------------


@pytest.mark.parametrize(
    ("prompt", "message"),
    [
        ("%id:a %wait:b do x\n---\n%id:b %wait:a do y", "waits contain a cycle"),
        ("%wait(builder, target=soon) do x", "expects one of session"),
    ],
)
def test_a_bad_wait_fails_the_request(prompt: str, message: str) -> None:
    with pytest.raises(LaunchRequestError, match=message):
        _request(prompt)


def test_checking_a_request_reserves_no_name_and_runs_no_command(
    tmp_path: Path,
) -> None:
    from sase.agent.names import get_reserved_agent_names, get_reserved_clan_names

    touching = xp("touching", "$(touch ran) then")
    with _catalog(_RESEARCH, touching):
        first, _bundle = _request("#research: swarms")
        _request("#touching do x")

    assert "typed_plan" not in first
    assert not (tmp_path / "ran").exists()
    assert get_reserved_agent_names() == get_reserved_clan_names() == set()


# --- Launching what was reviewed -----------------------------------------------


def test_editing_a_macro_after_the_request_does_not_change_the_launch(
    spawned: list[dict[str, Any]],
) -> None:
    with _catalog(xp("crew", "reviewed one\n---\nreviewed %{a | b}")):
        payload, bundle = _request("#crew")
    assert [unit["swarm_macros"] for unit in payload["launch_units"]] == [["crew"]] * 2

    with _catalog(xp("crew", "edited\n---\nedited\n---\nedited\n---\nedited")):
        result = dispatch_approved_launch_request(bundle)

    assert result.launched_count == payload["slot_count"] == 3
    assert all("reviewed" in call["prompt"] for call in spawned)


def test_a_request_without_stored_units_expands_at_launch(
    spawned: list[dict[str, Any]],
) -> None:
    """Requests made before the field existed must still launch."""
    with _catalog(xp("crew", "one\n---\ntwo")):
        _payload, bundle = _request("#crew")
        request_path = bundle / "request.json"
        envelope = json.loads(request_path.read_text(encoding="utf-8"))
        del envelope["payload"]["launch_units"]
        request_path.write_text(json.dumps(envelope), encoding="utf-8")
        result = dispatch_approved_launch_request(bundle)

    assert result.launched_count == len(spawned) == 2


def test_a_prompt_that_runs_a_command_is_expanded_at_launch(
    spawned: list[dict[str, Any]], tmp_path: Path
) -> None:
    with _catalog(xp("crew", "one $(touch ran)\n---\ntwo")):
        payload, bundle = _request("#crew")
        assert "launch_units" not in payload
        assert not (tmp_path / "ran").exists()
        dispatch_approved_launch_request(bundle)

    assert len(spawned) == 2
    assert (tmp_path / "ran").exists()


def test_malformed_stored_units_fail_the_launch(
    spawned: list[dict[str, Any]],
) -> None:
    _payload, bundle = _request("do x")
    request_path = bundle / "request.json"
    envelope = json.loads(request_path.read_text(encoding="utf-8"))
    envelope["payload"]["launch_units"] = [{"prompt": "do x"}]
    request_path.write_text(json.dumps(envelope), encoding="utf-8")

    with pytest.raises(LaunchRequestError, match="exactly keys"):
        dispatch_approved_launch_request(bundle)
    assert spawned == []
