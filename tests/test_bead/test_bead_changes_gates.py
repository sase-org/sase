"""An agent cannot finish its turn while its bead has changes it has not read."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from sase.agent.staged_handoff import (
    STAGED_HANDOFF_FILENAME,
    STAGING_RESERVATION_FILENAME,
)
from sase.bead.changes import bead_event_origin
from sase.bead.changes.gates import refuse_unread_changes
from sase.bead.changes.session import current_change_session
from sase.finalizers.declaration import (
    FINAL_SUBMISSION_ATTEMPTS_FILENAME,
    FINAL_SUBMISSION_FILENAME,
    publish_final_context,
)
from sase.main import final_handler
from sase.main.monitor.start import handle_monitor_start
from sase.main.parser import create_parser
from sase.main.plan_propose_handler import handle_plan_propose_command
from sase.monitor import MonitorError
from tests.finalizer_declaration_channel_test_helpers import (
    prepare_dirty_declaration,
    valid_manifest,
)
from tests.test_bead.bead_changes_test_helpers import (
    AGENT,
    BeadChangesWorld,
    make_bead_changes_world,
)


@pytest.fixture
def world(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> BeadChangesWorld:
    """An agent that started its turn just before a person left it a note."""
    world = make_bead_changes_world(tmp_path, monkeypatch, capsys)
    world.start_turn()
    world.person_notes("Keep the existing JSON shape.")
    world.as_agent()
    monkeypatch.setenv("SASE_AGENT", "1")
    capsys.readouterr()
    return world


def _final(*argv: str) -> int:
    with pytest.raises(SystemExit) as stop:
        final_handler.handle_final_command(create_parser().parse_args(["final", *argv]))
    assert isinstance(stop.value.code, int)
    return stop.value.code


def _assert_refused(world: BeadChangesWorld, command: str) -> None:
    captured = world.capsys.readouterr()
    assert captured.out == ""
    lines = captured.err.splitlines()
    assert lines[0].startswith(f"{command}: refused, and nothing was changed.")
    assert lines[1] == f"◈ BEAD CHANGED · {world.bead_id} · 1 unread change"
    assert lines[2].startswith("  + note from the user   ")
    assert lines[-1] == f'    sase bead read {world.bead_id} -r "Review bead changes"'
    assert "JSON shape" not in captured.err


@pytest.mark.parametrize(
    ("command", "argv"),
    [
        ("sase bead close", ("close", "--note", "Done.")),
        ("sase bead update --status closed", ("update", "--status", "closed")),
    ],
)
def test_closing_the_assigned_bead_waits_for_the_read(
    world: BeadChangesWorld, command: str, argv: tuple[str, ...]
) -> None:
    before = world.status()

    with pytest.raises(SystemExit) as stop:
        world.dispatch(argv[0], world.bead_id, *argv[1:])

    assert stop.value.code == 1
    _assert_refused(world, command)
    assert world.status() == before != "closed"

    world.read()
    world.run(argv[0], world.bead_id, *argv[1:])
    assert world.status() == "closed"


def test_submit_waits_for_the_read(world: BeadChangesWorld) -> None:
    root = world.tmp_path / "artifacts"
    root.mkdir()
    prepare_dirty_declaration(world.monkeypatch, root)
    world.as_agent()
    declaration = valid_manifest(publish_final_context())
    for repository in declaration["payloads"][0]["payload"]["repositories"]:  # type: ignore[index]
        repository["bead_action"] = "keep"
    manifest = root / "manifest.json"
    manifest.write_text(json.dumps(declaration), encoding="utf-8")

    assert _final("submit", str(manifest)) == 1

    _assert_refused(world, "sase final submit")
    assert not (root / FINAL_SUBMISSION_FILENAME).exists()
    assert not (root / FINAL_SUBMISSION_ATTEMPTS_FILENAME).exists()

    world.read()
    assert _final("submit", str(manifest)) == 0
    assert (root / FINAL_SUBMISSION_FILENAME).exists()


@pytest.mark.parametrize(
    "argv", [("prepare", "wrapper.json"), ("defer", "repo", "foreign_work")]
)
def test_the_other_declarations_wait_for_the_read(
    world: BeadChangesWorld, argv: tuple[str, ...]
) -> None:
    reached: list[argparse.Namespace] = []

    def handler(args: argparse.Namespace) -> int:
        reached.append(args)
        return 0

    world.monkeypatch.setitem(final_handler._DECLARATION_HANDLERS, argv[0], handler)

    assert _final(*argv) == 1
    _assert_refused(world, f"sase final {argv[0]}")
    assert reached == []

    world.read()
    assert _final(*argv) == 0
    assert len(reached) == 1


def test_monitor_start_waits_for_the_read(world: BeadChangesWorld) -> None:
    def stage(_request: object) -> None:
        raise MonitorError("reached staging")

    world.monkeypatch.setattr("sase.monitor.start_stage.stage_monitor", stage)
    world.monkeypatch.setattr(
        "sase.main.monitor.start.infer_project_name", lambda _cwd: "proj"
    )
    args = create_parser().parse_args(
        ["monitor", "start", "-c", "true", "-s", "TESTING", "-S", "TESTED"]
        + ["-C", str(world.tmp_path)]
    )

    assert handle_monitor_start(args) == 1
    _assert_refused(world, "sase monitor start")

    world.read()
    assert handle_monitor_start(args) == 1
    assert "reached staging" in world.capsys.readouterr().err


def test_plan_propose_waits_for_the_read(world: BeadChangesWorld) -> None:
    artifacts = world.tmp_path / "artifacts"
    artifacts.mkdir()
    world.monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts))
    draft = str(world.tmp_path / "no-such-plan.md")

    with pytest.raises(SystemExit) as stop:
        handle_plan_propose_command(draft)

    assert stop.value.code == 1
    _assert_refused(world, "sase plan propose")
    assert not (artifacts / STAGING_RESERVATION_FILENAME).exists()
    assert not (artifacts / STAGED_HANDOFF_FILENAME).exists()

    world.read()
    with pytest.raises(SystemExit):
        handle_plan_propose_command(draft)
    assert "plan file not found" in world.capsys.readouterr().err


def test_a_refusal_records_what_it_showed(world: BeadChangesWorld) -> None:
    session = current_change_session()
    assert session is not None

    assert refuse_unread_changes("sase final submit")

    [record] = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in world.ledger_files()
        if "sessions" in path.parts
    ]
    assert len(record["shown"]) == 1
    # Being shown a change is not the same as reading it.
    assert refuse_unread_changes("sase final submit")


def test_a_change_from_another_agent_also_refuses(world: BeadChangesWorld) -> None:
    world.read()
    world.as_agent("reviewer", bead_id="other-1")
    world.run("note", world.bead_id, "Your last commit broke the build.")
    world.as_agent()

    assert refuse_unread_changes("sase final submit")
    assert "+ note from reviewer" in world.capsys.readouterr().err


def test_a_cancellation_says_so(world: BeadChangesWorld) -> None:
    world.as_person()
    world.run("close", world.bead_id, "--resolution", "canceled", "--reason", "Stop")
    world.as_agent()

    assert refuse_unread_changes("sase final submit")

    err = world.capsys.readouterr().err
    assert f"◈ BEAD CANCELED · {world.bead_id} · 2 unread changes" in err
    assert "Read them before you continue:" in err


def test_only_the_agent_finishing_its_own_bead_is_refused(
    world: BeadChangesWorld,
) -> None:
    own = {world.bead_id}
    assert refuse_unread_changes("sase bead close", closing={"other-1", *own})
    assert not refuse_unread_changes("sase bead close", closing={"other-1"})

    # The commit finalizer closes the bead with the agent's own environment.
    with bead_event_origin("host"):
        assert not refuse_unread_changes("sase bead close", closing=own)

    with world.monkeypatch.context() as patch:
        patch.setenv("SASE_TOOL_RUN_ID", "run-1")
        assert not refuse_unread_changes("sase bead close", closing=own)

    world.as_person()
    world.monkeypatch.setenv("SASE_BEAD_ID", world.bead_id)
    assert not refuse_unread_changes("sase bead close", closing=own)


def test_an_agents_own_changes_never_refuse(world: BeadChangesWorld) -> None:
    world.read()
    world.run("note", world.bead_id, "Progress so far.")

    assert not refuse_unread_changes("sase final submit")


def test_an_unreadable_store_lets_everything_through(world: BeadChangesWorld) -> None:
    def fail(*_args: object, **_kwargs: object) -> object:
        raise OSError("unreadable")

    for broken in (
        "sase.core.bead_changes_facade._binding",
        "sase.bead.changes.unread.owning_beads_dir",
        "sase.bead.changes.unread.session_bead_changes",
    ):
        with world.monkeypatch.context() as patch:
            patch.setattr(broken, fail)
            assert not refuse_unread_changes("sase final submit"), broken

    assert refuse_unread_changes("sase final submit")


def test_a_change_that_cannot_be_fetched_does_not_trap_the_agent(
    world: BeadChangesWorld,
) -> None:
    (world.tmp_path / "remote.git").rename(world.tmp_path / "gone.git")

    # No read could clear it, so refusing would leave no way to finish.
    assert not refuse_unread_changes("sase final submit")

    (world.tmp_path / "gone.git").rename(world.tmp_path / "remote.git")
    assert refuse_unread_changes("sase final submit")


def test_the_context_lists_unread_and_read_changes(world: BeadChangesWorld) -> None:
    root = world.tmp_path / "artifacts"
    root.mkdir()
    prepare_dirty_declaration(world.monkeypatch, root)
    world.as_agent()
    (root / "agent_meta.json").write_text(
        json.dumps({"name": AGENT, "run_started_at": "2026-01-01T00:00:00+00:00"}),
        encoding="utf-8",
    )

    assert _final("context", "-f", "json") == 0
    section = json.loads(world.capsys.readouterr().out)["bead_changes"]
    assert [change["kind"] for change in section["unread"]] == ["note_added"]
    assert section["read_this_turn"] == []

    # A helper shares the session, so its read clears the change for the turn.
    world.read()
    world.person_notes("One more thing.")
    world.as_agent()
    world.monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(root))
    assert _final("context", "-f", "json") == 0
    out = world.capsys.readouterr().out
    section = json.loads(out)["bead_changes"]
    assert len(section["unread"]) == len(section["read_this_turn"]) == 1
    assert section["unread"] != section["read_this_turn"]
    assert "JSON shape" not in out

    assert _final("context") == 0
    out = world.capsys.readouterr().out
    assert f"Changes read this turn on {world.bead_id}:\n  + note from the user" in out
    assert f"◈ BEAD CHANGED · {world.bead_id} · 1 unread change" in out


def test_the_context_leaves_out_what_an_earlier_turn_read(
    world: BeadChangesWorld,
) -> None:
    from sase.finalizers.bead_changes import bead_changes_context

    world.read()
    artifacts = world.tmp_path / "later"
    artifacts.mkdir()
    (artifacts / "agent_meta.json").write_text(
        json.dumps({"name": AGENT, "run_started_at": "2999-01-01T00:00:00+00:00"}),
        encoding="utf-8",
    )
    world.monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts))

    section = bead_changes_context()

    assert section is not None
    assert section["unread"] == section["read_this_turn"] == []
