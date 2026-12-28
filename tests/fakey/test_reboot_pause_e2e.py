"""Working turns interrupted on the isolated machine in _reboot_harness."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import asdict
import json
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

from sase._linked_repo_markers import record_opened_linked_repo
from sase.agent._user_kill_intent import user_kill_intent_path
from sase.agent.hijack import ledger
from sase.agent.hijack.recovery_successor import read_recovery_ack
from sase.reboot.pause import pause_turn
from sase.reboot.records import read_record
from sase.reboot.recovery import look_after_boot
from sase.reboot.store import RebootStore
from sase.sdd.store import ensure_sdd_kind_clone
from sase.workspace_provider import snapshot_readback
from sase.workspace_provider.snapshot_readback import verify_workspace_snapshots
from tests._load_tolerant import LOAD_TOLERANT_TIMEOUT
from tests._reboot_helpers import change_json
from tests.fakey._bead_change_harness import git
from tests.fakey._reboot_harness import RebootHarness

pytestmark = pytest.mark.skipif(
    not Path("/proc/self/environ").exists(), reason="finds its processes in /proc"
)


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[RebootHarness]:
    world = RebootHarness(tmp_path, monkeypatch)
    yield world
    world.close()


def _dirty_checkouts(world: RebootHarness, name: str) -> list[Path]:
    meta = world.meta(name)
    main = Path(meta["workspace_dir"])
    linked = world.root / "linked"
    git(world.root, "clone", str(world.primary), str(linked))
    with world.monkeypatch.context() as patch:
        patch.setenv("SASE_ARTIFACTS_DIR", str(world.turn_dir(name)))
        record_opened_linked_repo("linked", str(linked), reason="Fix the library.")
    sidecar = ensure_sdd_kind_clone(main, meta["workspace_num"], "plans", strict=True)
    roots = [main, linked, sidecar]
    for root in roots:
        (root / "work").write_text(f"index in {root.name}")
        git(root, "add", "work")
        (root / "work").write_text(f"unstaged in {root.name}")
        (root / "notes").write_text(f"untracked in {root.name}")
    return roots


def _assert_work(roots: list[Path]) -> None:
    for root in roots:
        assert git(root, "show", ":work") == f"index in {root.name}"
        assert (root / "work").read_text() == f"unstaged in {root.name}"
        assert (root / "notes").read_text() == f"untracked in {root.name}"
        assert "?? notes" in git(root, "status", "--porcelain")


def test_planned_pause_preserves_the_whole_workspace(world: RebootHarness) -> None:
    world.start_host()
    world.keep_busy("writer")
    world.keep_busy("writer--1")
    world.launch_prompts(f"%id(writer, bead={world.bead})\nFinish the migration.")
    world.wait_until_working("writer")
    original = world.turn_dir("writer")
    before = world.meta("writer")
    roots = _dirty_checkouts(world, "writer")
    # Supply the prior conversation and bound goal the scripted model lacks.
    (original / "chat.md").write_text(
        "## Prompt\n\nFinish the migration.\n\n## Response\n\nConverted the first batch.\n"
    )
    change_json(original / "agent_meta.json", lambda meta: meta.update(goal_id="ab123"))
    turn = world.agree_to_pause("writer")
    store = RebootStore()
    paused = pause_turn(store, "planned", turn)
    assert paused.custody and paused.work_saved and paused.hijack_id, paused
    assert world.claims()[original.name].pinned and not world.alive_runners("writer")
    record = ledger.load_record(paused.hijack_id)
    assert record and record["state"] == "held"
    saved = record["save_result"]
    assert {Path(item["repo"]) for item in saved["snapshots"]} == set(roots)
    proof = verify_workspace_snapshots(record)
    assert (
        proof.work_saved and proof.as_save_result()["snapshots"] == saved["snapshots"]
    )
    with store.change("planned") as change:
        change.advance([{"event": "reboot_ordered"}])
    world.restart()
    assert world.model_turns() == ["writer"]
    world.tick()
    successor = "writer--1"
    world.wait_until_working(successor)
    after = world.meta(successor)
    ack = read_recovery_ack(str(world.turn_dir(successor)))
    assert ack and ack["goal"] == after["goal_id"] == "ab123"
    assert ack["bead"] == after["bead_id"] == world.bead
    assert after["agent_session"] == "writer"
    assert after["hijack_lineage"]["hijack_id"] == paused.hijack_id
    (source,) = after["wait_for_fork_sources"]
    assert source["history_only"] and source["artifact_dir"] == str(original)
    for key in ("workspace_num", "workspace_dir", "model", "llm_provider"):
        assert after[key] == before[key]
    assert world.turn_dir(successor) != original
    assert after["runner_start_id"] != before["runner_start_id"]
    assert after["process_identity"] != before["process_identity"]
    assert world.claims()[world.turn_dir(successor).name].pid == after["pid"]
    prompt = world.prompt_of(successor)
    assert "Converted the first batch." in prompt and "Finish the migration." in prompt
    assert "A restart of this machine interrupted" in prompt
    _assert_work(roots)
    world.let_finish(successor)
    world.wait_until_done(successor)
    world.tick()
    assert world.model_turns() == ["writer", successor]
    assert len(world.summaries()) == 1


_LOST_COMMAND = """
import json, os, signal, sys
from sase.reboot import _pause_stop
from sase.reboot.launch_hold import LaunchHold
from sase.reboot.owner import own_reboot
from sase.reboot.pause import pause_turn
from sase.reboot.state import Turn
from sase.reboot.store import RebootStore
store = RebootStore()
with own_reboot(store) as owner:
    LaunchHold(owner, "planned").arm()
    def die(*args, **options):
        os.kill(os.getpid(), signal.SIGKILL)
    _pause_stop.ensure_hijacked_settlement = die
    pause_turn(store, "planned", Turn(**json.loads(sys.argv[1])))
"""


def test_a_lost_command_continues_its_agent_in_this_boot(world: RebootHarness) -> None:
    """The command is killed after the agent stopped, before anybody held it."""
    world.start_host()
    for name in ("writer", "writer--1", "other"):
        world.keep_busy(name)
    world.launch_prompts("%id(writer)\nFinish the migration.", "%id(other)\nWork.")
    world.wait_until_working("writer")
    world.wait_until_working("other")
    other = world.identity("other")
    before = world.meta("writer")
    turn = world.agree_to_pause("writer")
    lost = subprocess.run(
        [sys.executable, "-c", _LOST_COMMAND, json.dumps(asdict(turn))],
        cwd=world.primary,
        capture_output=True,
        text=True,
        timeout=4 * LOAD_TOLERANT_TIMEOUT,
    )
    assert lost.returncode == -signal.SIGKILL, lost.stdout + lost.stderr
    assert not world.alive_runners("writer")

    # Two jobs at once, and once more after that.
    world.jobs("reboot_recovery", "reboot_recovery")
    world.wait_until_working("writer--1")
    world.tick()
    record = world.state()["record"]
    assert (record["state"], record["note"]) == (
        "canceled",
        "The reboot command ended early.",
    )
    assert world.outcomes()["writer"][0] == "back"
    after = world.meta("writer--1")
    for key in ("workspace_num", "workspace_dir", "model"):
        assert after[key] == before[key]
    assert "has not restarted" in world.prompt_of("writer--1")
    assert sorted(world.model_turns()) == ["other", "writer", "writer--1"]
    assert world.identity("other") == other and other.name
    assert not (world.home / "agent_holds.json").exists()


def test_two_crashes_and_a_second_boot_do_not_replay_work(world: RebootHarness) -> None:
    world.configure(opt_in=True)
    world.start_host()
    world.keep_busy("builder--1")
    world.keep_busy("builder--2")
    world.script("builder", world.watches("echo built", next_step="Check the result."))
    world.launch_prompts("%id:builder\nBuild it.")
    world.wait_until_working("builder--1")
    original = world.turn_dir("builder--1")
    monitor = world.turn_dir("builder--mon")
    slot = world.claims()[original.name].workspace_num

    world.go_down(power_cut=True)
    world.begin_boot()
    world.tick_that_dies(before="sase.reboot.pause:recheck_pause_save")
    (stopping,) = ledger.list_active_records()
    assert stopping["state"] == "stopping" and stopping["scope"] == "processless"
    assert stopping["artifacts_dir"] == str(original)
    assert read_record(user_kill_intent_path(original))["pid"] == 0
    assert world.claims()[original.name].pinned
    world.start_host()
    assert world.model_turns() == ["builder", "builder--1"]
    world.tick_that_dies(
        before="sase.agent.hijack._recover_confirm_flow:_wait_for_successor_ack"
    )
    world.wait_until_working("builder--2")
    assert world.outcomes()["builder--1"][0] == "starting"
    launch = world.state()["record"]["agents"][str(original)]
    ack = read_recovery_ack(str(world.turn_dir("builder--2")))
    assert ack and ack["launch_identity"] == launch["launch_id"]
    # The failed resolver is old enough for reconciliation on the next boot.
    change_json(
        ledger.hijack_record_path(stopping["hijack_id"]),
        lambda record: record.update(
            updated_at=ledger.timestamp_for(time.time() - 120)
        ),
    )
    world.restart(power_cut=True)
    world.tick()
    world.tick()
    assert world.outcomes()["builder--1"][0] == "back"
    assert world.outcomes()["builder--2"] == ("held", "repeated_restart")
    assert world.turn_dir("builder--mon") == monitor
    assert world.meta("builder--mon")["monitor_state"] == "completed"
    assert world.model_turns() == ["builder", "builder--1", "builder--2"]
    for name in ("builder--1", "builder--2"):
        assert len(world.runners(name)) == 1
        assert world.meta(name)["pid"] not in world.signaled_pids()
    claim = world.claims()[world.turn_dir("builder--2").name]
    assert claim.workspace_num == slot and claim.pinned
    assert len(world.summaries()) == 1


def test_a_commit_cut_off_before_push_needs_a_person(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = RebootHarness(tmp_path, monkeypatch, commits=True)
    try:
        world.configure(opt_in=True)
        world.start_host()
        pushes = world.turns / "pushes"
        world.script(
            "finisher",
            "echo draft > work.txt",
            "cat > .git/hooks/pre-push <<'EOF'",
            "#!/bin/sh",
            f"echo push >> {pushes}",
            world.hold("pushing", "pushed"),
            "EOF",
            "chmod +x .git/hooks/pre-push",
            world.declare()["run"],
        )
        world.launch_prompts("%id:finisher\nSave the draft.")
        world.wait_until(
            lambda: (world.turns / "pushing").exists() or world.is_done("finisher"),
            "the finalizer to start pushing",
        )
        assert pushes.exists(), world.report()
        original = world.turn_dir("finisher")
        meta = world.meta("finisher")
        workspace = Path(meta["workspace_dir"])
        head = git(workspace, "rev-parse", "HEAD")
        assert git(workspace, "log", "-1", "--format=%s") == "fix: do the work"
        world.restart(power_cut=True)
        world.release("pushed")
        world.tick()
        assert world.outcomes() == {"finisher": ("held", "finishing")}
        assert world.claims()[original.name].pinned
        assert "unfinished commit" in world.person("reboot", "status").stdout
        assert world.model_turns() == ["finisher"]
        world.keep_busy("finisher--1")
        reply = world.person("reboot", "resume", "finisher")
        assert "unfinished commit" in reply.stdout
        world.wait_until_working("finisher--1")
        assert "a commit may be half done" in world.prompt_of("finisher--1")
        world.tick()
        assert world.model_turns() == ["finisher", "finisher--1"]
        assert git(workspace, "rev-parse", "HEAD") == head
        assert pushes.read_text().splitlines() == ["push"]
        assert world.commits() == 0
        assert meta["pid"] not in world.signaled_pids()
        assert len(world.summaries()) == 1
    finally:
        world.close()


def test_a_corrupt_pack_holds_even_an_opted_in_agent(world: RebootHarness) -> None:
    world.configure(opt_in=True)
    world.start_host()
    world.keep_busy("draft")
    world.launch_prompts("%id:draft\nCollect drafts.")
    world.wait_until_working("draft")
    original = world.turn_dir("draft")
    roots = _dirty_checkouts(world, "draft")
    world.go_down(power_cut=True)
    world.begin_boot()
    verify = snapshot_readback.verify_pack
    damaged: list[Path] = []

    def corrupt_one(path: Path, *, required_shas: set[str]) -> None:
        if not damaged:
            path.write_bytes(b"truncated")
            damaged.append(path)
        verify(path, required_shas=required_shas)

    # Damage the published pack, leaving the checkout and manifest unchanged.
    with world.monkeypatch.context() as patch:
        patch.setattr(snapshot_readback, "verify_pack", corrupt_one)
        assert look_after_boot(RebootStore(), seconds=LOAD_TOLERANT_TIMEOUT) is None
    world.start_host()
    world.tick()
    world.tick()
    assert len(damaged) == 1
    assert world.outcomes() == {"draft": ("held", "work_not_saved")}
    (held,) = ledger.list_active_records()
    assert held["save_result"]["state"] == "failed"
    assert len(held["save_result"]["snapshots"]) == 2
    (agent,) = json.loads(world.person("reboot", "status", "-j").stdout)["agents"]
    assert agent["status"] == "paused" and agent["save_state"] == "failed"
    assert "snapshot verification failed" in agent["save_reason"]
    assert world.claims()[original.name].pinned
    assert world.model_turns() == ["draft"] and len(world.runners("draft")) == 1
    assert len(world.summaries()) == 1
    _assert_work(roots)


def test_dismissal_and_cancellation_win_before_admission(world: RebootHarness) -> None:
    world.start_host()
    for name in ("retired", "canceled"):
        world.keep_busy(name)
    world.launch_prompts(
        "%id:retired\nReview.",
        f"%id(canceled, bead={world.bead})\nFix it.",
    )
    world.wait_until_working("retired")
    world.wait_until_working("canceled")
    names = world.model_turns()
    assert sorted(names) == ["canceled", "retired"]
    world.restart(power_cut=True)
    assert len(world.claims()) == 2 and all(c.pinned for c in world.claims().values())
    world.tick()
    assert len(world.summaries()) == 1
    world.person("agent", "recover", "retired", "--action", "dismiss")
    with world.without_provider():
        reply = world.person("reboot", "resume", "canceled")
        assert "deferred" in reply.stdout
    world.cancel_elsewhere(world.bead)
    world.tick()
    world.tick()
    assert world.outcomes() == {
        "retired": ("left_alone", "hold_dismissed"),
        "canceled": ("left_alone", "bead_canceled"),
    }
    world.person("reboot", "resume", "--all")
    assert world.model_turns() == names
    assert len(world.summaries()) == 1
