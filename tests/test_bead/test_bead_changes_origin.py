"""Who SASE records behind each bead write."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from sase.agent.env_hygiene import scrub_executor_ownership_env
from sase.bead.changes.origin import (
    bead_event_origin,
    bead_event_origin_env,
    resolve_bead_event_origin,
)
from sase.bead.model import BeadTier, IssueType
from sase.bead.project import BeadProject
from sase.env_contracts import SASE_BEAD_EVENT_ORIGIN_ENV


def _events(project: BeadProject) -> list[dict[str, object]]:
    return [
        json.loads(line)
        for path in sorted((project.beads_dir / "events" / "streams").glob("*.jsonl"))
        for line in path.read_text(encoding="utf-8").splitlines()
        if "event_id" in json.loads(line)
    ]


def test_the_innermost_explicit_scope_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    assert resolve_bead_event_origin() == "human"
    monkeypatch.setenv("SASE_AGENT_NAME", "worker")
    assert resolve_bead_event_origin() == "agent"
    monkeypatch.setenv(SASE_BEAD_EVENT_ORIGIN_ENV, "host")
    assert resolve_bead_event_origin() == "host"
    with bead_event_origin("bridge"):
        with bead_event_origin("human"):
            assert resolve_bead_event_origin() == "human"
        assert resolve_bead_event_origin() == "bridge"
    assert resolve_bead_event_origin() == "host"


def test_a_monitored_command_is_not_a_person(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SASE_MONITOR_ID", "worker--mon")
    assert resolve_bead_event_origin() == "agent"


def test_a_service_process_is_not_evidence_of_the_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SASE_SERVICE_PROC", "scheduler")
    assert resolve_bead_event_origin() == "human"
    monkeypatch.setenv("SASE_AGENT_NAME", "worker")
    assert resolve_bead_event_origin() == "agent"


def test_unknown_origins_are_refused_or_ignored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ValueError, match="robot"), bead_event_origin("robot"):  # type: ignore[arg-type]
        pass
    with pytest.raises(ValueError, match="robot"):
        bead_event_origin_env("robot")  # type: ignore[arg-type]
    monkeypatch.setenv(SASE_BEAD_EVENT_ORIGIN_ENV, "robot")
    assert resolve_bead_event_origin() == "human"


def test_a_scope_reaches_child_processes_but_not_launched_agents() -> None:
    env = {**os.environ, **bead_event_origin_env("host")}
    script = "from sase.bead.changes.origin import resolve_bead_event_origin as r; print(r())"
    printed = subprocess.run(
        [sys.executable, "-c", script], env=env, capture_output=True, text=True
    )
    assert printed.stdout.strip() == "host", printed.stderr

    scrub_executor_ownership_env(env)
    assert SASE_BEAD_EVENT_ORIGIN_ENV not in env


def test_writes_carry_the_origin_and_name_the_acting_agent(
    project: BeadProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    epic = project.create("Epic", IssueType.PLAN, tier=BeadTier.EPIC)
    monkeypatch.setenv("SASE_AGENT_NAME", "worker")
    project.update(epic.id, title="Retitled")
    project.append_note(epic.id, "No author given.")

    created, *mine = _events(project)

    assert created["origin"] == "human"
    assert {(event["origin"], event["actor"]) for event in mine} == {
        ("agent", "worker")
    }


def test_a_person_is_never_recorded_under_an_agents_name(
    project: BeadProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    epic = project.create("Epic", IssueType.PLAN, tier=BeadTier.EPIC)
    monkeypatch.setenv("SASE_AGENT_NAME", "worker")
    with bead_event_origin("human"):
        project.update(epic.id, title="Retitled")

    assert _events(project)[-1]["actor"] != "worker"


def test_claims_always_come_from_the_host(
    project: BeadProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    epic = project.create("Epic", IssueType.PLAN, tier=BeadTier.EPIC)
    phase = project.create("Phase", IssueType.PHASE, epic.id)
    before = len(_events(project))
    monkeypatch.setenv("SASE_AGENT_NAME", "worker")
    project.claim_for_agent_wait(phase.id, "worker")
    project.release_agent_claim(phase.id, "worker")
    project.claim_for_agent_launch(phase.id, "worker")

    claims = _events(project)[before:]

    assert len(claims) >= 3
    assert {event["origin"] for event in claims} == {"host"}


@pytest.mark.parametrize(
    ("module", "name", "origin"),
    [
        ("sase.finalizers.controller_run", "_run_finalizers", "host"),
        ("sase.bead._task_gate_actions", "_resolve_task_triage_project_cwd", "human"),
    ],
)
def test_entry_points_set_their_scope(
    monkeypatch: pytest.MonkeyPatch, module: str, name: str, origin: str
) -> None:
    from importlib import import_module
    from types import SimpleNamespace

    monkeypatch.setenv("SASE_AGENT_NAME", "worker")
    seen: list[str] = []

    class Stop(Exception):
        pass

    def observe(*_args: object, **_kwargs: object) -> object:
        seen.append(resolve_bead_event_origin())
        raise Stop

    target = import_module(module)
    monkeypatch.setattr(target, name, observe)
    if origin == "host":
        monkeypatch.setattr(
            "sase.finalizers.failed_close_recovery.coordinate_failed_close_recovery",
            lambda *_args, **_kwargs: seen.append(resolve_bead_event_origin()),
        )
        with pytest.raises(Stop):
            target.run_finalizers(
                provider=None,
                original_prompt="",
                invoke_result=None,
                model_tier="large",
                suppress_output=True,
                model_override=None,
                artifacts_dir=None,
            )
        assert seen == ["host", "host"]
    else:
        with pytest.raises(Stop):
            target.close_task_triage(
                SimpleNamespace(
                    action="close", feedback="No longer needed", project="p"
                )
            )
        assert seen == ["human"]
    assert resolve_bead_event_origin() == "agent"


def test_the_commit_finalizer_hands_its_scope_to_the_stitch_process(
    tmp_path: Path,
) -> None:
    from types import SimpleNamespace

    from sase.finalizers.commit_repair_stitch import run_stitch_resume
    from sase.llm_provider.commit_finalizer_types import DirtyRepo

    environments: list[dict[str, str]] = []

    def run(_argv: list[str], **kwargs: object) -> object:
        environments.append(kwargs["env"])  # type: ignore[arg-type]
        return SimpleNamespace(
            returncode=0,
            stdout=b"",
            stderr=b"",
            duration_seconds=0.0,
            timed_out=False,
            stdout_truncated=False,
            stderr_truncated=False,
        )

    run_stitch_resume(
        DirtyRepo(path=str(tmp_path), name="repo", kind="main", changed_files=()),
        SimpleNamespace(artifacts_dir=None, assigned_bead_id=None, journal=None),  # type: ignore[arg-type]
        subprocess_runner=run,
    )

    assert environments[0][SASE_BEAD_EVENT_ORIGIN_ENV] == "host"
