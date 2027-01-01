"""SASE saves what each follower did on the bead once the follower ends."""

from __future__ import annotations

import json
import shutil
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.agent._user_kill_intent import write_user_kill_intent
from sase.bead import contributions as saver
from sase.bead import operation_context
from sase.bead.background_store import WritableBeadStore
from sase.bead.model import BeadContribution, ContributionOutcome, Issue
from sase.bead.project import BEADS_DIRNAME_ROOT, BeadProject
from sase.feature_flags import override_flags
from sase.finalizers.bead_changes import bead_changes_context
from sase.finalizers.declaration_format import _bead_change_lines
from tests.monitor._fixtures import DEAD_PID
from tests.test_bead.bead_changes_test_helpers import _git
from tests.test_bead.followers_test_helpers import (
    Swarm,
    follower_section,
    followers_by_name,
    make_swarm,
    rebuild_index,
)
from tests.test_bead.sync_test_helpers import configure_git_identity

SENTENCE = "Order by creation date"


@pytest.fixture
def swarm(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> Swarm:
    """A swarm whose host leases a fresh clone of the bead store for each save."""
    swarm = make_swarm(tmp_path, monkeypatch, capsys)
    remote = tmp_path / "remote.git"
    lock = threading.Lock()
    leases: list[Path] = []

    @contextmanager
    def lease(project: str, **_kwargs: object) -> Iterator[WritableBeadStore]:
        with lock:
            clone = tmp_path / f"lease-{len(leases)}"
            leases.append(clone)
        _git(tmp_path, "clone", str(remote), str(clone))
        configure_git_identity(clone)
        yield WritableBeadStore(project, clone, None, False)  # type: ignore[arg-type]

    monkeypatch.setattr(
        "sase.bead.background_store.writable_bead_store_for_machine", lease
    )
    monkeypatch.setattr(
        "sase.workspace_provider.ownership.authorize_store_mutation",
        lambda *_args, **_kwargs: None,
    )
    resolve = operation_context.resolve_operation_context_for_targets

    def resolve_for(*args: Any, **kwargs: Any) -> Any:
        if kwargs.get("cwd") != Path.home():
            return resolve(*args, **kwargs)
        # The saver looks the bead up from outside any checkout.
        return SimpleNamespace(beads_dir=swarm.world.person_store, project_key="proj")

    monkeypatch.setattr(
        operation_context, "resolve_operation_context_for_targets", resolve_for
    )
    return swarm


@pytest.fixture
def flag_on() -> Iterator[None]:
    with override_flags(bead_contributions=True):
        yield


def _save(swarm: Swarm, agent: str | None = None) -> int:
    rebuild_index()
    swarm.world.as_person()
    return saver._save_missing_contributions(
        swarm.world.bead_id, agent=None if agent is None else swarm.full(agent)
    )


def _published(swarm: Swarm) -> Issue:
    """Return the bead as every other machine gets it."""
    store = swarm.world.person_store
    _git(store, "pull", "--rebase")
    with BeadProject(store, beads_dirname=BEADS_DIRNAME_ROOT) as project:
        return project.show(swarm.world.bead_id)


def _saved(swarm: Swarm) -> dict[str, BeadContribution]:
    prefix = f"tester.box.{swarm.world.bead_id}."
    return {
        item.agent.removeprefix(prefix): item
        for item in _published(swarm).contributions
    }


def _saves(swarm: Swarm) -> int:
    _git(swarm.world.person_store, "pull", "--rebase")
    return sum(
        event["operation"] == "contribution_recorded"
        for event in swarm.world.events(swarm.world.person_store)
    )


def _contribute(swarm: Swarm, name: str, run: Path, text: str = SENTENCE) -> str:
    swarm.world.as_follower(swarm.full(name))
    swarm.world.monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(run))
    out, _ = swarm.world.run("contribute", swarm.world.bead_id, "-s", text)
    swarm.world.as_person()
    return out.replace(swarm.world.bead_id, "demo-7")


# --- The sentence -----------------------------------------------------------


def test_a_second_sentence_replaces_the_first(swarm: Swarm) -> None:
    run = swarm.member("cdx", minutes=9)
    _git(swarm.world.agent_store, "pull", "--rebase")

    out = _contribute(swarm, "cdx", run, "A first idea")
    _contribute(swarm, "cdx", run, f"  {SENTENCE} ")

    assert out == (
        "Saved. It goes on demo-7 when you finish. demo-7.plan returns the task.\n"
    )
    swarm.finish("cdx", run)
    assert followers_by_name(swarm.show("--format", "json"))["cdx"]["summary"] == (
        SENTENCE
    )


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        (" ", "the summary is empty."),
        ("Order\nby date", "the summary must be one line."),
        ("x" * 161, "the summary has 161 characters; the limit is 160."),
    ],
)
def test_a_sentence_the_bead_could_not_hold_is_refused(
    swarm: Swarm, text: str, problem: str
) -> None:
    run = swarm.member("cdx", minutes=9)

    with pytest.raises(SystemExit):
        _contribute(swarm, "cdx", run, text)

    assert swarm.world.capsys.readouterr().err == f"Error: {problem}\n"
    assert not (run / "bead_contribution.json").exists()


@pytest.mark.parametrize("caller", ["person", "stranger", "owner"])
def test_only_a_follower_can_contribute(
    swarm: Swarm, tmp_path: Path, caller: str
) -> None:
    bead = swarm.world.bead_id
    swarm.world.as_person()
    if caller != "person":
        swarm.world.monkeypatch.setenv("SASE_AGENT_NAME", "someone")
        swarm.world.monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(tmp_path))
    if caller == "owner":
        swarm.world.monkeypatch.setenv("SASE_BEAD_ID", bead)

    with pytest.raises(SystemExit):
        swarm.world.run("contribute", bead, "-s", SENTENCE)

    expected = (
        f"you own {bead}. Record what you did with `sase bead return {bead}`."
        if caller == "owner"
        else f"only an agent that follows {bead} can contribute to it."
    )
    assert swarm.world.capsys.readouterr().err == f"Error: {expected}\n"


def test_the_final_context_names_the_command_for_followers_only(swarm: Swarm) -> None:
    swarm.member("cdx", minutes=9)
    swarm.world.monkeypatch.setattr(
        "sase.agent.identity.resolve_observation_window_start",
        lambda: "2026-01-01T00:00:00+00:00",
    )
    swarm.world.as_follower(swarm.full("cdx"))
    follower = bead_changes_context()
    swarm.world.as_agent(swarm.full("plan"))
    owner = bead_changes_context()

    command = f"sase bead contribute {swarm.world.bead_id} -s '<sentence>'"
    assert f"  {command}" in _bead_change_lines(follower)
    assert owner is not None and "contribute_command" not in owner


# --- Saving -----------------------------------------------------------------


def test_nothing_is_written_while_the_flag_is_off(swarm: Swarm) -> None:
    run = swarm.member("cdx", "gpt", minutes=9, report="research:cdx.md")
    _contribute(swarm, "cdx", run)
    swarm.finish("cdx", run)

    with override_flags(bead_contributions=False):
        assert _save(swarm) == 0
        saver.save_missing_before_launch(swarm.world.bead_id)

    assert _saves(swarm) == 0
    assert follower_section(swarm.show()) == (
        "FOLLOWERS (1)   1 done\n"
        "  ✓ cdx   gpt  9m   Order by creation date\n"
        "                    research:cdx.md"
    )


@pytest.mark.usefixtures("flag_on")
def test_a_contribution_outlives_the_run_records(swarm: Swarm, tmp_path: Path) -> None:
    before = _published(swarm)
    run = swarm.member("cdx", "gpt", minutes=9, report="research:cdx.md")
    diff = tmp_path / "change.diff"
    diff.write_text("--- a\n+++ b\n", encoding="utf-8")
    rows = [
        {"method": "create_commit", "repo_name": "main", "commit_sha": "a" * 40},
        {"method": "create_proposal", "diff_path": str(diff)},
    ]
    (run / "commit_results.json").write_text(json.dumps(rows), encoding="utf-8")
    _contribute(swarm, "cdx", run)
    swarm.world.person_notes("Sort by date.")
    swarm.finish("cdx", run)

    assert _save(swarm, "cdx") == 1
    assert _save(swarm, "cdx") == 0
    after = _published(swarm)
    shown = swarm.show()

    [saved] = after.contributions
    assert saved.agent == f"tester.box.{swarm.full('cdx')}"
    assert (saved.outcome, saved.summary) == (ContributionOutcome.DONE, SENTENCE)
    assert (saved.model, saved.tries, saved.more_refs) == ("gpt", 1, 0)
    assert saved.refs[:2] == ("research:cdx.md", "stitch:aaaaaaaaaaaa")
    assert saved.refs[2].endswith("change.diff")
    assert saved.unread == (after.notes[-1].id,)
    assert _saves(swarm) == 1
    assert (after.status, after.return_record) == (before.status, None)

    # Another machine has neither the runs nor the change records.
    shutil.rmtree(run)
    shutil.rmtree(tmp_path / ".sase" / "bead_changes")
    assert "✓ cdx   gpt  9m   Order by creation date" in shown
    elsewhere = follower_section(swarm.show()).replace(f"tester.box.{'demo-7'}.", "")
    assert elsewhere == follower_section(shown)


@pytest.mark.usefixtures("flag_on")
def test_a_saved_result_stays_hidden_from_a_working_researcher(swarm: Swarm) -> None:
    run = swarm.member("cdx", minutes=9, report="research:cdx.md")
    _contribute(swarm, "cdx", run)
    swarm.finish("cdx", run)
    swarm.member("cld", minutes=9)
    _save(swarm)
    _git(swarm.world.agent_store, "pull", "--rebase")

    text = swarm.follower_reads("cld", "--format", "json")

    row = followers_by_name(text)["cdx"]
    assert (row["results_hidden"], row["summary"], row["refs"]) == (True, None, [])
    assert row["outcome"] == "done"
    assert SENTENCE not in text and "research:cdx.md" not in text


@pytest.mark.usefixtures("flag_on")
def test_a_member_that_ends_after_the_bead_closed(swarm: Swarm) -> None:
    run = swarm.member("linker", minutes=9)
    swarm.world.run("close", swarm.world.bead_id, "-r", "Done")
    closed = _published(swarm)
    swarm.finish("linker", run)

    _save(swarm, "linker")

    after = _published(swarm)
    assert list(_saved(swarm)) == ["linker"]
    assert (after.status, after.updated_at) == (closed.status, closed.updated_at)


@pytest.mark.usefixtures("flag_on")
def test_a_retry_replaces_the_contribution_of_the_try_that_failed(
    swarm: Swarm,
) -> None:
    first = swarm.member("gem", minutes=9)
    swarm.finish("gem", first, minutes_ago=6, outcome="failed", error="Quota exceeded")
    _save(swarm, "gem")
    assert _saved(swarm)["gem"].outcome is ContributionOutcome.FAILED

    second = swarm.member("gem.r0", minutes=5)
    # The try that runs now says more than what was saved about the last one.
    assert followers_by_name(swarm.show("--format", "json"))["gem"]["state"] == (
        "working"
    )
    assert _save(swarm) == 0
    swarm.finish("gem.r0", second)
    _save(swarm, "gem.r0")

    [(name, saved)] = _saved(swarm).items()
    assert (name, saved.outcome, saved.tries) == ("gem", ContributionOutcome.DONE, 2)


@pytest.mark.usefixtures("flag_on")
def test_members_that_could_not_save_are_saved_for_them(swarm: Swarm) -> None:
    killed = swarm.member("cdx", minutes=9, alive=False)
    write_user_kill_intent(killed, pid=DEAD_PID, source="test")
    swarm.member("cld", minutes=9, alive=False)
    recorded = swarm.member("gem", minutes=9)
    swarm.finish("gem", recorded, outcome="killed", cutoff=False)
    swarm.member("grk", minutes=9)

    # Each worker saves only its own agent, so two never write the same one.
    assert _save(swarm, "gem") == 1
    assert _save(swarm) == 2
    assert _save(swarm) == 0

    assert {name: item.outcome.value for name, item in _saved(swarm).items()} == {
        "gem": "stopped",
        "cdx": "stopped",
        "cld": "failed",
    }


@pytest.mark.usefixtures("flag_on")
def test_four_members_that_end_in_the_same_second(swarm: Swarm) -> None:
    names = ("cdx", "cld", "gem", "grk")
    for name in names:
        swarm.finish(name, swarm.member(name, minutes=9))
    rebuild_index()
    start = threading.Barrier(len(names))

    def save(name: str) -> int:
        start.wait()
        return saver._save_missing_contributions(
            swarm.world.bead_id, agent=swarm.full(name)
        )

    with ThreadPoolExecutor(len(names)) as pool:
        assert list(pool.map(save, names)) == [1, 1, 1, 1]

    assert set(_saved(swarm)) == set(names)
    assert _saves(swarm) == 4


@pytest.mark.usefixtures("flag_on")
def test_a_diff_the_core_refuses_does_not_lose_the_rest(
    swarm: Swarm, tmp_path: Path
) -> None:
    run = swarm.member("cdx", minutes=9, report="research:cdx.md")
    diff = tmp_path / "my change.diff"
    diff.write_text("--- a\n+++ b\n", encoding="utf-8")
    row = {"method": "create_proposal", "diff_path": str(diff)}
    (run / "commit_results.json").write_text(json.dumps([row]), encoding="utf-8")
    swarm.finish("cdx", run)

    _save(swarm)

    saved = _saved(swarm)["cdx"]
    assert (saved.refs, saved.more_refs) == (("research:cdx.md",), 1)


# --- When it happens --------------------------------------------------------


@pytest.fixture
def workers(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Record the arguments of each worker instead of starting it."""
    started: list[list[str]] = []

    def popen(argv: list[str], **_kwargs: Any) -> None:
        started.append(argv[argv.index("sase.bead.contributions") + 1 :])

    monkeypatch.setattr(saver.subprocess, "Popen", popen)
    return started


@pytest.mark.usefixtures("flag_on")
def test_a_follower_is_saved_after_it_exits_and_an_owner_saves_the_rest(
    swarm: Swarm, workers: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    bead = swarm.world.bead_id
    monkeypatch.setattr(saver.os, "getpid", lambda: 4242)
    run = swarm.member("cdx", minutes=9)
    owner = run.parent / "owner"
    owner.mkdir()
    meta = {"name": swarm.full("plan"), "bead_id": bead}
    (owner / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")

    saver.save_after_exit(run)
    saver.save_after_exit(owner)
    saver.save_missing_in_background(run)
    saver.save_missing_in_background(owner)

    assert workers == [
        [bead, "--agent", swarm.full("cdx"), "--after-pid", "4242"],
        [bead],
    ]


def test_no_worker_starts_while_the_flag_is_off(
    swarm: Swarm, workers: list[list[str]]
) -> None:
    saver.save_after_exit(swarm.member("cdx", minutes=9))

    assert workers == []


@pytest.mark.usefixtures("flag_on")
def test_a_failed_save_is_logged_and_stops_nothing(
    swarm: Swarm, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    swarm.member("cdx", minutes=9)

    def fail(*_args: object, **_kwargs: object) -> int:
        raise RuntimeError("no store")

    monkeypatch.setattr(saver, "_save_missing_contributions", fail)

    saver.save_missing_before_launch(swarm.world.bead_id)
    assert saver.main([swarm.world.bead_id]) == 1
    assert caplog.text.count("no store") >= 2


def test_the_worker_waits_for_the_runner_to_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tokens = iter(["boot:1", "boot:1", "boot:1", ""])
    slept: list[float] = []
    monkeypatch.setattr(saver, "process_identity_token", lambda _pid: next(tokens))
    monkeypatch.setattr(saver.time, "sleep", slept.append)

    saver._wait_for_exit(4242)

    assert len(slept) == 2
