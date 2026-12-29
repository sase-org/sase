"""The agents on the machine of :mod:`tests.fakey._reboot_harness`, and their model."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import json
from pathlib import Path
import shlex
import time
from typing import Any

from sase.core.agent_artifact_paths import iter_agent_artifact_dirs
from sase.core.process_identity import current_boot_id
from sase.monitor.logs import MONITOR_LOG_FILENAME
from sase.notifications.models import Notification
from sase.notifications.store import load_notifications
from sase.running_field import WorkspaceClaim, get_claimed_workspaces
from tests._load_tolerant import LOAD_TOLERANT_TIMEOUT
from tests.fakey._reboot_machine import RebootMachine


@dataclass(frozen=True)
class Identity:
    """What must be the same about an agent before and after a restart."""

    name: str
    start_id: str | None
    submitted_at: str | None
    model: str | None
    clan: tuple[str | None, str | None]
    session: str | None
    bead: str | None
    claim: tuple[int, str, str | None] | None


class RebootAgents(RebootMachine):
    """What a test can see of the agents on a machine, and tell their model."""

    # --- The model ----------------------------------------------------------

    def keep_busy(self, name: str) -> None:
        """Let the model of an agent work until :meth:`let_finish`."""
        (self.machine / f"{name}.hold").touch()

    def script(self, name: str, *commands: str) -> None:
        """Let the model of an agent run *commands* before it answers."""
        (self.machine / f"{name}.sh").write_text("\n".join(commands), encoding="utf-8")

    def watches(self, command: str, *, next_step: str | None = None) -> str:
        """Return what an agent runs to leave *command* to a monitor."""
        follow_up = "" if next_step is None else f"--next {shlex.quote(next_step)} "
        return (
            f"sase monitor start -r 'see how it goes' {follow_up}"
            f"-s WATCHING -S WATCHED -- {shlex.quote(command)}"
        )

    def wait_until_watching(self, *names: str) -> None:
        """Wait until only a monitor is left of each agent, and has heard something.

        The workspace moves to the monitor shortly after its command starts.
        """

        def is_watching(name: str) -> bool:
            turn = self.agents().get(f"{name}--mon")
            log = None if turn is None else turn / MONITOR_LOG_FILENAME
            return (
                log is not None
                and log.exists()
                and log.stat().st_size > 0
                and self.is_done(f"{name}--0")
                and not self.alive_runners(f"{name}--0")
            )

        self.wait_until(lambda: all(map(is_watching, names)), f"{names} to watch")

    def let_finish(self, name: str) -> None:
        """Let the model of an agent answer."""
        (self.machine / f"{name}.hold").unlink()

    def model_turns(self) -> list[str]:
        """Return the agents that asked the model, one entry for each turn."""
        ledger = self.machine / "model"
        if not ledger.exists():
            return []
        return ledger.read_text(encoding="utf-8").splitlines()

    def prompt_of(self, name: str) -> str:
        """Return what the model was asked by an agent."""
        return (self.machine / f"{name}.prompt").read_text(encoding="utf-8")

    # --- Agents -------------------------------------------------------------

    def agents(self) -> dict[str, Path]:
        """Return the newest turn directory of each agent, by its name."""
        turns = iter_agent_artifact_dirs(self.project, newest_first=False)
        names = {
            turn: read_marker(turn / "agent_meta.json").get("name") for turn in turns
        }
        return {str(name): turn for turn, name in names.items() if name}

    def turn_dir(self, name: str) -> Path:
        return self.agents()[name]

    def meta(self, name: str) -> dict[str, Any]:
        return read_marker(self.turn_dir(name) / "agent_meta.json")

    def wait_marker(self, name: str) -> dict[str, Any]:
        """Return what an agent waits for, or its place in the queue."""
        return read_marker(self.turn_dir(name) / "waiting.json")

    def is_done(self, name: str) -> bool:
        turn = self.agents().get(name)
        return turn is not None and (turn / "done.json").exists()

    def claims(self) -> dict[str, WorkspaceClaim]:
        """Return the claims of agents, by the launch they were made for."""
        claims = [
            claim
            for claim in get_claimed_workspaces(str(self.project_file))
            # A job can lease a workspace for a moment.
            if claim.artifacts_timestamp
        ]
        found = {str(claim.artifacts_timestamp): claim for claim in claims}
        assert len(found) == len(claims), claims
        return found

    def alive_runners(self, name: str) -> list[int]:
        """Return the runner processes of an agent that are alive."""
        alive = self.running()
        return [pid for pid in self.runners(name) if pid in alive]

    def identity(self, name: str) -> Identity:
        meta = self.meta(name)
        claim = self.claims().get(self.turn_dir(name).name)
        return Identity(
            name=meta["name"],
            start_id=meta.get("runner_start_id"),
            submitted_at=meta.get("launch_submitted_at"),
            model=meta.get("model"),
            clan=(meta.get("agent_clan"), meta.get("agent_clan_generation")),
            session=meta.get("agent_session"),
            bead=meta.get("launch_bead_id") or meta.get("bead_id"),
            claim=(
                None
                if claim is None
                else (claim.workspace_num, claim.workflow, claim.cl_name)
            ),
        )

    def runners(self, name: str) -> list[int]:
        """Return each runner process that was ever created for an agent."""
        launch = self.turn_dir(name).name
        stamp = f"{launch[2:8]}_{launch[8:]}"
        lines = (self.machine / "processes").read_text(encoding="utf-8").splitlines()
        pids = [
            int(line.split("\x1f")[0])
            for line in lines
            if "run_agent_runner.py" in line and stamp in line.split("\x1f")
        ]
        # A runner that waits becomes the lean waiter and itself again.
        return list(dict.fromkeys(pids))

    def wait_until_waiting(self, *names: str) -> None:
        def waits(name: str) -> bool:
            return (
                name in self.agents()
                and (self.turn_dir(name) / "waiting.json").exists()
            )

        self.wait_until(lambda: all(map(waits, names)), f"{names} to wait")

    def wait_until_working(self, name: str) -> None:
        def works() -> bool:
            asked = (self.machine / f"{name}.prompt").exists()
            assert asked or not self.is_done(name), f"{name} ended\n{self.report()}"
            return asked

        self.wait_until(works, f"{name} to work")

    def assert_is_back(self, before: Identity) -> None:
        """Check that one new process, and only one, goes on as that agent."""
        name = before.name
        # The runner writes its metadata in several steps when it boots.
        self.wait_until(
            lambda: self.identity(name) == before,
            f"{name} to be itself again: {before}\n{self.identity(name)}",
        )
        meta = self.meta(name)
        assert self.alive_runners(name) == [meta["pid"]]
        assert meta["process_identity"].startswith(f"{current_boot_id()}:")
        assert self.outcomes()[name][0] == "back"
        if before.claim is not None:
            assert self.claims()[self.turn_dir(name).name].pid == meta["pid"]

    # --- What SASE says about the restart -----------------------------------

    def state(self) -> dict[str, Any]:
        (path,) = (self.home / "reboot").glob("*.json")
        return read_marker(path)

    def outcomes(self) -> dict[str, tuple[str, str]]:
        """Return how each agent stands in the newest restart record, and why."""
        record = self.state()["record"]
        agents = {} if record is None else record["agents"]
        return {
            row["name"] or key: (row["state"], row["reason"])
            for key, row in agents.items()
        }

    def summaries(self) -> list[Notification]:
        rows = load_notifications(include_dismissed=True)
        return [row for row in rows if row.sender == "reboot_recovery"]

    # --- Waiting ------------------------------------------------------------

    def wait_until(self, condition: Callable[[], object], what: str) -> None:
        deadline = time.monotonic() + 2 * LOAD_TOLERANT_TIMEOUT
        while not condition():
            if time.monotonic() > deadline:
                raise TimeoutError(f"waited too long for {what}\n{self.report()}")
            time.sleep(0.05)  # sase-test-wait: polls real processes

    def report(self) -> str:
        """Return what there is to know when a test fails."""
        facts = [
            f"{name}: {sorted(path.name for path in turn.glob('*.json'))}"
            for name, turn in self.agents().items()
        ]
        logs = [
            f"-- {path.name} --\n{path.read_text(encoding='utf-8')[-2500:]}"
            for path in (
                *sorted((self.home / "workflows").rglob("*.txt")),
                *sorted(self.machine.glob("*.ran")),
            )
        ]
        return "\n".join([*facts, f"claims: {self.claims()}", *logs])


def read_marker(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    assert isinstance(payload, dict)
    return payload
