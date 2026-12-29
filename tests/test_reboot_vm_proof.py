"""The parts of ``tools/reboot_vm_proof`` that need no virtual machine.

These are the refusal of ``_reboot_vm_guest.py`` to run anywhere else, and the
comparison in ``_reboot_vm_runs.py``. Nothing here builds or boots what
``_reboot_vm_machine.py`` describes.
"""

from __future__ import annotations

from collections.abc import Callable
import copy
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest

_TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(_TOOLS))

import _reboot_vm_runs as runs  # noqa: E402

_PHASES = ("epic.1", "epic.2", "epic.3", "epic.land")


@pytest.mark.parametrize(
    "command", ["prepare-machine", "prepare-sase", "stage", "let-everybody-start"]
)
def test_the_guest_program_refuses_any_other_machine(
    tmp_path: Path, command: str
) -> None:
    done = subprocess.run(
        [sys.executable, str(_TOOLS / "_reboot_vm_guest.py"), command],
        env={"HOME": str(tmp_path), "PATH": "/nonexistent"},
        capture_output=True,
        text=True,
    )
    assert done.returncode == 2
    assert "only runs in the machine of" in done.stderr
    assert list(tmp_path.iterdir()) == []


def _agent(name: str, **facts: Any) -> dict[str, Any]:
    return {
        "turn": f"turn of {name}",
        "alive": False,
        "waiting": False,
        "done": None,
        "workspace": 3,
        "monitor": None,
        "work": ["index", "unstaged", "untracked"] if "writer" in name else None,
        **facts,
    }


def _before() -> dict[str, Any]:
    waiting = ("waiter", "timer", "queued", "dropped", *_PHASES[1:])
    working = ("writer", "finisher", "homey", "epic.1")
    agents = {
        **{name: _agent(name, alive=True, waiting=True) for name in waiting},
        **{name: _agent(name, alive=True) for name in working},
        "stopped": _agent("stopped", done="killed"),
        "asker": _agent("asker", done="question"),
        "builder--mon": _agent("builder--mon", alive=True, monitor="running"),
        "checker--mon": _agent("checker--mon", alive=True, monitor="running"),
    }
    turns = [["a", name] for name in (*working, "asker", "builder", "checker")]
    return {"epic": "epic", "boot": "a", "agents": agents, "turns": turns}


def _after_a_crash() -> dict[str, Any]:
    """Return how things stand if SASE kept its promise."""
    facts = copy.deepcopy(_before())
    agents = facts["agents"]
    for name in ("writer", "finisher", "homey", "epic.1", "dropped"):
        agents[name].update(alive=False, waiting=False)
    for name in ("timer", "queued"):
        agents[name].update(alive=False, waiting=False, done="completed")
    for name in ("builder--mon", "checker--mon"):
        agents[name].update(alive=False, monitor="lost")
    statuses = {
        "dropped": "stopped",
        "checker--mon": "needs_you",
        "homey": "needs_you",
        **dict.fromkeys(("waiter", "timer", "queued", "builder--mon"), "back"),
        **dict.fromkeys(_PHASES[1:], "back"),
        **dict.fromkeys(("writer", "finisher", "epic.1"), "paused"),
    }
    rows = [
        {
            "name": name,
            "status": status,
            "save_state": "verified",
            "command": f"sase reboot resume {name}",
        }
        for name, status in statuses.items()
    ]
    facts.update(
        boot="b",
        canceled_elsewhere=True,
        status={"kind": "unplanned", "agents": rows},
        turns=[*facts["turns"], ["b", "timer"], ["b", "queued"], ["b", "builder--1"]],
        commits=["a project"],
        summaries=[["proof restarted"]],
    )
    return facts


def _failures(after: dict[str, Any]) -> list[str]:
    report = runs.Report("power-cut")
    runs._check_first_restart(report, "a power cut", _before(), after)
    return [check["what"] for check in report.checks if not check["passed"]]


def test_a_kept_promise_passes() -> None:
    assert _failures(_after_a_crash()) == []


@pytest.mark.parametrize(
    ("spoil", "failure"),
    [
        (lambda facts: facts["turns"].append(["b", "stopped"]), "someone stopped"),
        (lambda facts: facts["turns"].append(["b", "dropped"]), "bead was canceled"),
        (lambda facts: facts["agents"]["waiter"].update(workspace=9), "waits for ano"),
        (lambda facts: facts["agents"]["epic.2"].update(alive=False), "a phase that"),
        (lambda facts: facts["turns"].append(["b", "writer--1"]), "a working agent"),
        (lambda facts: facts["agents"]["writer"].update(work=None), "unsaved work"),
        (lambda facts: facts["turns"].append(["b", "timer"]), "asked the model twice"),
        (lambda facts: facts["commits"].append("fix: do the work"), "was committed"),
        (lambda facts: facts["turns"].append(["b", "asker--1"]), "an open question"),
        (
            lambda facts: facts["status"]["agents"].append(
                {"name": "asker--gate", "status": "needs_you"}
            ),
            "an open question",
        ),
        (lambda facts: facts["status"]["agents"].clear(), "without a workspace"),
        (lambda facts: facts["summaries"].clear(), "one summary was sent"),
    ],
)
def test_a_broken_promise_fails(
    spoil: Callable[[dict[str, Any]], object], failure: str
) -> None:
    facts = _after_a_crash()
    spoil(facts)
    assert any(failure in what for what in _failures(facts)), _failures(facts)
