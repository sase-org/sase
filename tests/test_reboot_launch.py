"""A runner takes its launch up only if it was granted to this very process."""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Callable
from pathlib import Path

import pytest

from sase.agent._user_kill_intent import has_user_kill_intent, write_user_kill_intent
from sase.axe import run_agent_runner_return
from sase.axe.run_agent_runner_return import take_up_return
from sase.env_contracts import SASE_AGENT_RETURN_ID_ENV
from sase.reboot.launch import Launch, LaunchBusy, LaunchError, forget_old_launches

_DAY = 86_400.0


@pytest.fixture
def turn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    directory = tmp_path / "turn"
    directory.mkdir()
    return directory


def _launched(turn: Path, *, pid: int | None = None, granted: bool = True) -> Launch:
    launch = Launch.new()
    with launch.held():
        launch.reserve(str(turn))
        launch.note_process(pid or os.getpid())
        if granted:
            launch.grant()
    return launch


def _file(launch: Launch) -> Path:
    return launch._path


def test_the_process_it_was_granted_to_takes_it_up_once(turn: Path) -> None:
    launch = _launched(turn)
    assert stat.S_IMODE(_file(launch).stat().st_mode) == 0o600

    launch.take_up(turn, seconds=0)

    record = launch.read()
    assert record.taken_up_at is not None and record.is_running
    with pytest.raises(LaunchError, match="already taken up"):
        launch.take_up(turn, seconds=0)
    # Whoever settles it can no longer say that nothing started.
    with pytest.raises(LaunchError, match="already taken up"), launch.held():
        launch.close("too late")


def test_a_launcher_that_died_first_leaves_nothing_to_take_up(turn: Path) -> None:
    launch = _launched(turn, granted=False)

    for _ in range(2):
        with pytest.raises(LaunchError, match="launcher died"):
            launch.take_up(turn, seconds=0)
    assert launch.read().closed == "its launcher died before it was done"


def test_a_runner_waits_for_its_launcher(turn: Path) -> None:
    launch = _launched(turn)
    with launch.held(), pytest.raises(LaunchBusy):
        launch.take_up(turn, seconds=0.1)
    launch.take_up(turn, seconds=0)


def test_another_process_cannot_take_it_up(turn: Path) -> None:
    launch = _launched(turn, pid=os.getppid())
    with pytest.raises(LaunchError, match="another process"):
        launch.take_up(turn, seconds=0)


def test_a_reused_pid_cannot_take_it_up(
    turn: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launch = _launched(turn)
    monkeypatch.setattr(
        "sase.core.process_identity.current_boot_id", lambda: "the-next-boot"
    )
    assert not launch.read().is_running
    with pytest.raises(LaunchError, match="another process"):
        launch.take_up(turn, seconds=0)


def test_it_cannot_be_taken_up_for_another_turn(turn: Path) -> None:
    launch = _launched(turn)
    with pytest.raises(LaunchError, match="another turn"):
        launch.take_up(turn.parent, seconds=0)


def test_a_late_stop_wins(turn: Path) -> None:
    launch = _launched(turn)
    assert write_user_kill_intent(turn, pid=1, source="test")

    with pytest.raises(LaunchError, match="somebody stopped it first"):
        launch.take_up(turn, seconds=0)
    assert launch.read().closed == "somebody stopped it first"
    assert has_user_kill_intent(turn)


@pytest.mark.parametrize(
    ("damage", "reason"),
    [
        (lambda path: path.unlink(), "is gone"),
        (lambda path: path.write_text(""), "cannot be read"),
        (lambda path: path.write_text("[]"), "cannot be read"),
        (lambda path: path.write_text('{"schema_version": 1}'), "cannot be read"),
        (
            lambda path: path.write_text(
                json.dumps({**json.loads(path.read_text()), "schema_version": 2})
            ),
            "cannot be read",
        ),
        (
            lambda path: path.write_text(
                json.dumps({**json.loads(path.read_text()), "granted_at": "yes"})
            ),
            "cannot be read",
        ),
    ],
)
def test_a_record_that_is_of_no_use_grants_nothing(
    turn: Path, damage: Callable[[Path], object], reason: str
) -> None:
    launch = _launched(turn)
    damage(_file(launch))
    with pytest.raises(LaunchError, match=reason):
        launch.take_up(turn, seconds=0)


@pytest.mark.parametrize("launch_id", ["", "../../etc/passwd", "a" * 31, "A" * 32])
def test_an_id_that_names_no_launch(launch_id: str) -> None:
    with pytest.raises(LaunchError, match="no usable ID"):
        Launch(launch_id)


def test_old_records_go_away_unless_they_are_needed(
    turn: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old, needed, recent = (_launched(turn) for _ in range(3))
    for launch in (old, needed):
        # What an atomic write leaves behind, or is about to put in place.
        _file(launch).with_name(f".{launch.launch_id}.json.x1.tmp").touch()
        for path in _file(launch).parent.glob(f"*{launch.launch_id}.*"):
            stamp = path.stat().st_mtime - 15 * _DAY
            os.utime(path, (stamp, stamp))

    forget_old_launches({needed.launch_id})

    left = {path.name for path in _file(old).parent.iterdir()}
    assert left == {
        f".{needed.launch_id}.json.x1.tmp",
        *(
            f"{launch.launch_id}.{kind}"
            for launch in (needed, recent)
            for kind in ("json", "lock")
        ),
    }


# --- The first step of the runner -------------------------------------------


def _argv(timestamp: str) -> list[str]:
    from sase.core.paths import sase_projects_dir

    project_file = sase_projects_dir() / "proj" / "proj.sase"
    arguments = ["proj", str(project_file), "/w", "/o", "12", "run", "/p", timestamp]
    return ["runner.py", *arguments, "", "proj", "", ""]


def test_an_ordinary_runner_asks_nobody(
    turn: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(SASE_AGENT_RETURN_ID_ENV, raising=False)
    assert take_up_return(["not", "even", "arguments"]) is False


def test_a_returning_runner_goes_on_and_keeps_no_trace_of_its_id(
    turn: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.artifacts import launch_artifacts_dir

    launch = _launched(Path(launch_artifacts_dir("proj", "270115_120001")))
    monkeypatch.setenv(SASE_AGENT_RETURN_ID_ENV, launch.launch_id)

    assert take_up_return(_argv("270115_120001")) is True

    assert SASE_AGENT_RETURN_ID_ENV not in os.environ
    assert launch.read().taken_up_at is not None


def test_a_runner_without_permission_exits_and_says_why(
    turn: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_agent_runner_return, "_LAUNCHER_SECONDS", 0)
    launch = _launched(turn)
    monkeypatch.setenv(SASE_AGENT_RETURN_ID_ENV, launch.launch_id)

    with pytest.raises(SystemExit, match="does not bring the agent back: .*turn"):
        take_up_return(_argv("270115_120002"))

    assert SASE_AGENT_RETURN_ID_ENV not in os.environ
    assert launch.read().taken_up_at is None
