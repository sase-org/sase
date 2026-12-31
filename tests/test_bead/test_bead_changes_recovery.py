"""An agent that ends without reading a bead change gets one more turn to do it."""

from __future__ import annotations

import io
import json
import sys
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console

from sase.agent.bead_binding import bind_turn_bead
from sase.agent._user_kill_intent import write_user_kill_intent
from sase.agent.staged_handoff import build_plan_staged_record, write_staged_handoff
from sase.bead.changes import bead_event_origin
from sase.bead.changes.enforcement import (
    BeadChangeEnforcement,
    get_bead_change_enforcement,
)
from sase.bead.changes.gates import refuse_unread_changes
from sase.bead.changes.session import current_change_session
from sase.bead.changes.unread import start_finishing
from sase.finalizers.bead_change_recovery import BEAD_CHANGE_RECOVERY_PROMPT_FILENAME
from sase.finalizers.cli import handle_final_status
from sase.finalizers.controller import run_finalizers
from sase.finalizers.controller_context import FinalizerControllerError
from sase.finalizers.declaration import (
    SASE_FINAL_TURN_NONCE_ENV,
    publish_final_context,
    submit_final_manifest,
)
from sase.finalizers.owned_turn import finalizer_owned_turn_is_active
from sase.finalizers.plan import resolve_and_persist_finalizer_plan
from sase.llm_provider.commit_finalizer_types import DirtyRepo
from sase.llm_provider.types import InvokeResult
from sase.macro.directives import PromptDirectives
from tests._failed_close_recovery_helpers import commit_config, use_config
from tests.finalizers_live_e2e_test_helpers import command_instance
from tests.finalizers_protocol_harness_test_helpers import (
    dirty_repo,
    patch_dirty,
    prepare_agent_env,
    successful_stitch,
)
from tests.test_bead.bead_changes_test_helpers import (
    BeadChangesWorld,
    make_bead_changes_world,
)

NOTE = "Keep the existing JSON shape."
Turn = Callable[[str], None]


@dataclass
class FinishingAgent:
    """An agent whose turn has just ended, and what its extra turn would do."""

    world: BeadChangesWorld
    artifacts: Path
    repo: Path
    turn: Turn | None = None
    prompts: list[str] = field(default_factory=list)
    commits: list[str] = field(default_factory=list)

    def act(self) -> None:
        """Become the agent again after a person wrote something."""
        self.world.as_agent()
        self.world.monkeypatch.setenv("SASE_AGENT", "1")
        self.world.monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(self.artifacts))

    def person_notes(self, text: str = NOTE) -> None:
        with bead_event_origin("human"):
            self.world.person_notes(text)
        self.act()

    def enforce(self, value: BeadChangeEnforcement) -> None:
        self.world.monkeypatch.setattr(
            "sase.finalizers.bead_change_recovery.get_bead_change_enforcement",
            lambda: value,
        )

    def plan(self, *, commit: bool = False, command: bool = False) -> None:
        """Select the finalizers this run has. The default is none."""
        config = commit_config()
        instances = dict(config.instances) if commit else {}
        if command:
            instances["check"] = command_instance(
                "check", [sys.executable, "-c", "print('checked')"]
            )
        use_config(
            self.world.monkeypatch,
            type(config)(
                defaults=tuple(instances),
                required=(),
                instances=instances,
                provenance={},
            ),
        )
        resolve_and_persist_finalizer_plan(
            PromptDirectives(), artifacts_dir=str(self.artifacts)
        )

    def dirty(self) -> None:
        """Leave one uncommitted file that a declaration has to cover."""
        repos: dict[str, tuple[DirtyRepo, ...]] = {"repos": (dirty_repo(self.repo),)}
        patch_dirty(self.world.monkeypatch, self.repo, repos)
        self.world.monkeypatch.setattr(
            "sase.finalizers.commit_execution.run_stitch_create",
            successful_stitch(self.artifacts, repos, self.commits),
        )

    def declare(self) -> None:
        manifest = deepcopy(publish_final_context().payload["manifest_template"])
        for repository in manifest["payloads"][0]["payload"]["repositories"]:
            repository.update(
                action="commit",
                message="fix(final): do the work",
                bead_action="keep",
            )
        submit_final_manifest(manifest)

    def finish(self) -> InvokeResult:
        """Run the finalizers the way the runner does after the agent's turn."""
        self.act()
        return run_finalizers(
            provider=self,
            original_prompt="Do the work.",
            invoke_result=InvokeResult(content="done"),
            model_tier="large",
            suppress_output=True,
            model_override=None,
            artifacts_dir=str(self.artifacts),
        )

    def provider_name(self) -> str:
        return "fakey"

    def invoke(self, prompt: str, **_kwargs: object) -> InvokeResult:
        self.prompts.append(prompt)
        if self.turn is not None:
            # A real agent is another process, out of reach of the host's scope.
            with bead_event_origin("agent"):
                self.turn(prompt)
        return InvokeResult(content="extra turn")

    @property
    def log(self) -> Path:
        return self.world.tmp_path / ".sase" / "logs" / "bead_changes.jsonl"

    @property
    def would_fail(self) -> list[dict[str, Any]]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text("utf-8").splitlines()]

    @property
    def unread_ids(self) -> list[str]:
        return [
            event["event_id"]
            for event in self.world.events(self.world.person_store)
            if NOTE in json.dumps(event)
        ]

    def status(self) -> str:
        console = Console(file=io.StringIO(), width=500)
        assert (
            handle_final_status(artifacts_dir=str(self.artifacts), console=console) == 0
        )
        return console.file.getvalue()  # type: ignore[attr-defined, no-any-return]

    def result(self) -> dict[str, Any]:
        path = self.artifacts / "finalizer_result.json"
        return json.loads(path.read_text(encoding="utf-8"))  # type: ignore[no-any-return]


@pytest.fixture
def agent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> FinishingAgent:
    """An agent with a tracked bead, a clean tree and no finalizers."""
    world = make_bead_changes_world(tmp_path, monkeypatch, capsys)
    world.start_turn()
    artifacts, repo = tmp_path / "artifacts", tmp_path / "repo"
    artifacts.mkdir()
    repo.mkdir()
    prepare_agent_env(monkeypatch, artifacts, repo)
    patch_dirty(monkeypatch, repo, {"repos": ()})
    monkeypatch.setattr(
        "sase.finalizers.failed_close_recovery.coordinate_failed_close_recovery",
        lambda *_args, **_kwargs: None,
    )
    finishing = FinishingAgent(world=world, artifacts=artifacts, repo=repo)
    finishing.enforce("observe")
    finishing.plan()
    finishing.act()
    return finishing


@pytest.mark.parametrize("command", [False, True])
def test_observe_logs_an_agent_that_ignores_everything(
    agent: FinishingAgent, command: bool
) -> None:
    agent.plan(command=command)
    agent.person_notes()

    result = agent.finish()

    assert len(agent.prompts) == 1
    assert "done" in result.content and "extra turn" in result.content
    assert agent.result()["status"] == "success"
    assert len(agent.result()["instances"]) == int(command)
    [entry] = agent.would_fail
    assert entry["event"] == "would_fail"
    assert entry["run_id"] == "run-1"
    assert entry["bead_id"] == agent.world.bead_id
    assert [change["event_id"] for change in entry["changes"]] == agent.unread_ids
    status = agent.status()
    assert "would_fail" in status
    assert agent.world.bead_id in status and agent.unread_ids[0] in status


def test_the_extra_turn_counts_as_showing_the_change(agent: FinishingAgent) -> None:
    agent.person_notes()

    agent.finish()

    session = current_change_session()
    assert session is not None
    record = session.record()
    assert record is not None and record.shown == frozenset(agent.unread_ids)


@pytest.mark.parametrize("command", [False, True])
def test_enforce_fails_an_agent_that_ignores_everything(
    agent: FinishingAgent, command: bool
) -> None:
    agent.enforce("enforce")
    agent.plan(command=command)
    agent.person_notes()

    with pytest.raises(FinalizerControllerError) as failure:
        agent.finish()

    assert failure.value.code == "bead_changes_unread"
    assert agent.unread_ids[0] in str(failure.value)
    assert len(agent.prompts) == 1
    assert agent.would_fail == []
    assert agent.result()["status"] == "failed"
    assert "bead_changes_unread" in agent.status()
    assert not (agent.artifacts / "finalizers" / "check").exists()


def test_a_run_that_ignored_a_change_is_not_restarted(agent: FinishingAgent) -> None:
    from sase.core.agent_auto_restart_facade import classify_agent_failure
    from sase.core.agent_auto_restart_wire import (
        AutoRestartContextWire,
        AutoRestartWitnessesWire,
    )
    from sase.llm_provider.retry_config import is_host_finalizer_failure

    agent.enforce("enforce")
    agent.person_notes()
    with pytest.raises(FinalizerControllerError) as failure:
        agent.finish()

    # Neither the provider retry nor the auto-restart job may run it again.
    assert is_host_finalizer_failure(failure.value)
    verdict = classify_agent_failure(
        AutoRestartContextWire(
            outcome="failed",
            error_text=str(failure.value),
            traceback_text=f"FinalizerControllerError: {failure.value}",
            lifecycle_phase="finalizing",
        ),
        AutoRestartWitnessesWire(),
    )
    assert verdict.mode == "decline"


@pytest.mark.parametrize("enforcement", ["observe", "enforce"])
def test_reading_the_change_in_the_extra_turn_settles_it(
    agent: FinishingAgent, enforcement: BeadChangeEnforcement
) -> None:
    agent.enforce(enforcement)
    agent.person_notes()
    agent.turn = lambda _prompt: agent.world.read() and None

    agent.finish()

    assert len(agent.prompts) == 1
    assert agent.would_fail == []
    assert agent.result() == {**agent.result(), "status": "success", "diagnostics": []}


def test_the_extra_turn_may_edit_but_not_hand_off(agent: FinishingAgent) -> None:
    agent.person_notes()
    owned: list[bool] = []
    agent.turn = lambda _prompt: owned.append(finalizer_owned_turn_is_active())

    agent.finish()

    [prompt] = agent.prompts
    assert owned == [True]
    assert f"◈ BEAD CHANGED · {agent.world.bead_id} · 1 unread change" in prompt
    assert f"sase bead read {agent.world.bead_id}" in prompt
    assert "You may edit files" in prompt
    assert "/sase_final" in prompt
    assert "Do the work." in prompt
    manifest = json.loads(
        (agent.artifacts / "instructions" / "00-fakey.json").read_text("utf-8")
    )
    assert manifest["facts"]["purpose"] == "bead_change_recovery"


def test_the_note_text_stays_out_of_every_record(agent: FinishingAgent) -> None:
    agent.person_notes()

    agent.finish()

    written = [path for path in agent.artifacts.rglob("*") if path.is_file()]
    for path in (*written, *agent.world.ledger_files(), agent.log):
        assert "JSON shape" not in path.read_text("utf-8", "replace"), path


@pytest.mark.parametrize("enforcement", ["observe", "enforce"])
def test_a_change_during_the_extra_turn_is_too_late(
    agent: FinishingAgent, enforcement: BeadChangeEnforcement
) -> None:
    agent.enforce(enforcement)
    agent.person_notes()
    refused: list[bool] = []

    def turn(_prompt: str) -> None:
        agent.world.read()
        agent.person_notes("One more thing.")
        # The agent can still declare without reading this one.
        refused.append(refuse_unread_changes("sase final submit"))

    agent.turn = turn

    agent.finish()

    assert len(agent.prompts) == 1
    assert refused == [False]
    assert agent.would_fail == []
    assert agent.result()["status"] == "success"


def test_the_extra_turn_still_cannot_declare_past_the_change(
    agent: FinishingAgent,
) -> None:
    agent.person_notes()
    refused: list[bool] = []

    def turn(_prompt: str) -> None:
        refused.append(refuse_unread_changes("sase final submit"))
        agent.world.read()
        refused.append(refuse_unread_changes("sase final submit"))

    agent.turn = turn

    agent.finish()

    assert refused == [True, False]


def test_one_extra_turn_covers_a_missing_declaration_too(
    agent: FinishingAgent,
) -> None:
    agent.plan(commit=True)
    agent.dirty()
    agent.person_notes()

    def turn(_prompt: str) -> None:
        agent.world.read()
        agent.act()
        agent.declare()

    agent.turn = turn

    agent.finish()

    [prompt] = agent.prompts
    assert "Your finalizer declaration is missing or stale too" in prompt
    assert "src/app.py" in prompt
    assert len(agent.commits) == 1


def test_ignoring_the_combined_turn_uses_up_both_retries(
    agent: FinishingAgent,
) -> None:
    agent.plan(commit=True)
    agent.dirty()
    agent.person_notes()

    # The change alone would only be logged, but nothing says what to commit.
    with pytest.raises(FinalizerControllerError) as failure:
        agent.finish()

    assert failure.value.code == "stale_declaration"
    assert len(agent.prompts) == len(agent.would_fail) == 1
    assert agent.commits == []


def test_an_earlier_declaration_survives_an_ignored_turn(
    agent: FinishingAgent,
) -> None:
    agent.plan(commit=True)
    agent.dirty()
    agent.declare()
    agent.person_notes()

    agent.finish()

    assert len(agent.prompts) == len(agent.would_fail) == 1
    assert "Your finalizer declaration is missing" not in agent.prompts[0]
    assert len(agent.commits) == 1


def test_enforce_commits_nothing_even_with_a_declaration(
    agent: FinishingAgent,
) -> None:
    agent.enforce("enforce")
    agent.plan(commit=True)
    agent.dirty()
    agent.declare()
    agent.person_notes()

    with pytest.raises(FinalizerControllerError, match="nothing was committed"):
        agent.finish()

    assert agent.commits == []


def test_declaring_again_replaces_the_earlier_declaration(
    agent: FinishingAgent,
) -> None:
    import os

    agent.plan(commit=True)
    agent.dirty()
    agent.declare()
    agent.person_notes()
    nonces: list[str] = []

    def turn(_prompt: str) -> None:
        nonces.append(os.environ[SASE_FINAL_TURN_NONCE_ENV])
        agent.world.read()
        agent.act()
        agent.declare()

    agent.turn = turn

    agent.finish()

    assert nonces != ["nonce-1"]
    assert len(agent.prompts) == len(agent.commits) == 1


def test_a_turn_that_hands_off_leaves_the_change_to_the_next_one(
    agent: FinishingAgent,
) -> None:
    agent.person_notes()
    write_staged_handoff(
        build_plan_staged_record(
            plan_file=str(agent.artifacts / "plan.md"),
            original_file=str(agent.artifacts / "plan.md"),
            dirty_obligations_at_stage=[],
            created_at="2020-01-01T00:00:00Z",
        ),
        artifacts_dir=str(agent.artifacts),
    )

    agent.finish()

    assert agent.prompts == agent.would_fail == []
    session = current_change_session()
    assert session is not None
    record = session.record()
    # Without a cutoff the change is unread, not too late, for the next turn.
    assert record is not None and record.cutoff is None


def test_a_hijacked_run_is_left_alone(agent: FinishingAgent) -> None:
    agent.person_notes()
    write_user_kill_intent(
        agent.artifacts, pid=1, source="test", mode="hijack", hijack_id="h1"
    )

    agent.finish()

    assert agent.prompts == agent.would_fail == []


def test_without_unread_changes_nothing_extra_runs(agent: FinishingAgent) -> None:
    agent.person_notes()
    agent.world.read()

    result = agent.finish()

    assert result.content == "done"
    assert agent.prompts == []
    session = current_change_session()
    assert session is not None
    record = session.record()
    assert record is not None and record.cutoff == frozenset()

    # Finishing has started, so whatever comes now is too late.
    agent.person_notes("Too late.")
    assert start_finishing(session) == ()
    assert not refuse_unread_changes("sase final submit")


def test_finishing_looks_for_changes_from_another_machine(
    agent: FinishingAgent,
) -> None:
    with agent.world.monkeypatch.context() as patch:
        patch.setattr(
            "sase.bead.changes.signals.publish_change_signal", lambda *_args: None
        )
        agent.person_notes()

    agent.finish()

    assert len(agent.prompts) == 1


@pytest.mark.parametrize(
    "broken",
    [
        "sase.core.bead_changes_facade._binding",
        "sase.bead.changes.unread.owning_beads_dir",
        "sase.bead.changes.unread.session_bead_changes",
    ],
)
def test_an_unreadable_store_never_costs_a_turn_or_a_run(
    agent: FinishingAgent, broken: str
) -> None:
    agent.enforce("enforce")
    agent.person_notes()

    def fail(*_args: object, **_kwargs: object) -> object:
        raise OSError("unreadable")

    agent.world.monkeypatch.setattr(broken, fail)

    agent.finish()

    assert agent.prompts == []


def _crash(_prompt: str) -> None:
    raise RuntimeError("provider failed")


def test_an_extra_turn_that_never_got_going_counts_as_ignored(
    agent: FinishingAgent,
) -> None:
    agent.plan(commit=True)
    agent.dirty()
    agent.declare()
    agent.person_notes()
    agent.turn = _crash

    agent.finish()

    assert len(agent.would_fail) == len(agent.commits) == 1


@pytest.mark.parametrize("started", ["read", "edited", "stopped"])
def test_an_extra_turn_that_broke_while_working_fails_the_run(
    agent: FinishingAgent, started: str
) -> None:
    agent.plan(commit=True)
    agent.dirty()
    agent.declare()
    agent.person_notes()

    def turn(prompt: str) -> None:
        if started == "read":
            agent.world.read()
        elif started == "stopped":
            write_user_kill_intent(agent.artifacts, pid=1, source="test")
        else:
            agent.world.monkeypatch.setattr(
                "sase.finalizers.declaration_store.dirty_path_fingerprints",
                lambda _path: {"src/app.py": ("M", "half done")},
            )
        _crash(prompt)

    agent.turn = turn

    # Committing now could commit edits the agent had not finished.
    with pytest.raises(RuntimeError, match="provider failed"):
        agent.finish()

    assert agent.commits == []


def test_finishing_again_does_not_ask_again(agent: FinishingAgent) -> None:
    agent.person_notes()
    agent.finish()
    assert (agent.artifacts / BEAD_CHANGE_RECOVERY_PROMPT_FILENAME).is_file()

    agent.finish()

    assert len(agent.prompts) == 1
    assert len(agent.would_fail) == 2


@pytest.fixture
def follower(agent: FinishingAgent) -> FinishingAgent:
    """The same agent, but it follows the bead instead of being assigned to it."""

    def act() -> None:
        agent.artifacts = agent.world.as_follower()
        agent.world.monkeypatch.setenv("SASE_AGENT", "1")

    agent.world.start_following()
    agent.world.monkeypatch.setattr(agent, "act", act)
    act()
    agent.plan()
    return agent


@pytest.mark.parametrize("enforcement", ["observe", "enforce"])
def test_a_follower_that_ignores_a_change_still_succeeds(
    follower: FinishingAgent, enforcement: BeadChangeEnforcement
) -> None:
    follower.enforce(enforcement)
    follower.person_notes()

    follower.finish()

    [prompt] = follower.prompts
    assert prompt.startswith("The bead you follow changed, and your turn ended")
    assert f"{follower.world.bead_id} (the bead you follow) · 1 unread" in prompt
    assert follower.result()["status"] == "success"
    [entry] = follower.would_fail
    assert entry["role"] == "follower"
    assert [change["event_id"] for change in entry["changes"]] == follower.unread_ids


@pytest.mark.parametrize("reads", [False, True])
def test_a_follower_survives_an_extra_turn_that_broke(
    follower: FinishingAgent, reads: bool
) -> None:
    follower.enforce("enforce")
    follower.person_notes()

    def turn(prompt: str) -> None:
        if reads:
            follower.world.read()
        _crash(prompt)

    follower.turn = turn

    follower.finish()

    assert follower.result()["status"] == "success"
    assert len(follower.would_fail) == int(not reads)


@pytest.mark.parametrize("started", ["edited", "stopped"])
def test_a_follower_that_broke_with_work_open_fails_like_an_owner(
    follower: FinishingAgent, started: str
) -> None:
    follower.plan(commit=True)
    follower.dirty()
    follower.declare()
    follower.person_notes()

    def turn(prompt: str) -> None:
        if started == "stopped":
            write_user_kill_intent(follower.artifacts, pid=1, source="test")
        else:
            follower.world.monkeypatch.setattr(
                "sase.finalizers.declaration_store.dirty_path_fingerprints",
                lambda _path: {"src/app.py": ("M", "half done")},
            )
        _crash(prompt)

    follower.turn = turn

    with pytest.raises(RuntimeError, match="provider failed"):
        follower.finish()

    assert follower.commits == []


def test_another_agents_note_costs_a_follower_no_extra_turn(
    follower: FinishingAgent,
) -> None:
    follower.world.as_agent("other")
    follower.world.run("note", follower.world.bead_id, NOTE)

    follower.finish()

    assert follower.prompts == follower.would_fail == []


def test_a_canceled_follower_gets_no_extra_turn(follower: FinishingAgent) -> None:
    follower.enforce("enforce")
    follower.world.as_person()
    follower.world.run("close", follower.world.bead_id, "-R", "canceled", "-r", "No")
    follower.world.monkeypatch.setattr(
        "sase.finalizers.bead_change_recovery.canceled_start", lambda _dir: object()
    )

    follower.finish()

    assert follower.prompts == follower.would_fail == []


def test_a_follower_that_took_the_bead_over_answers_as_its_owner(
    follower: FinishingAgent,
) -> None:
    follower.enforce("enforce")
    follower.person_notes()
    bind_turn_bead(follower.artifacts, follower.world.bead_id, env={})

    with pytest.raises(FinalizerControllerError) as failure:
        follower.finish()

    assert failure.value.code == "bead_changes_unread"
    assert follower.prompts[0].startswith("Your bead changed")


@pytest.mark.parametrize(
    ("merged", "expected"),
    [
        ({"bead": {"changes": {"enforcement": "enforce"}}}, "enforce"),
        ({"bead": {"changes": {"enforcement": "observe"}}}, "observe"),
        ({"bead": {"changes": {"enforcement": "Enforce!"}}}, "observe"),
        ({"bead": {"changes": {"enforcement": True}}}, "observe"),
        ({"bead": {"changes": None}}, "observe"),
        ({"bead": None}, "observe"),
        ({}, "observe"),
    ],
)
def test_only_a_valid_setting_turns_on_enforcement(
    monkeypatch: pytest.MonkeyPatch, merged: object, expected: str
) -> None:
    monkeypatch.setattr("sase.config.load_merged_config", lambda: merged)

    assert get_bead_change_enforcement() == expected
