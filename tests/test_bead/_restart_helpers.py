"""The restart that ended ``boot-old``, as the real restart state shows it."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from sase.reboot.state import Turn
from sase.reboot.store import RebootStore

from ._epic_rearm_helpers import BOOT_NOW, BOOT_OLD, PROJECT, STARTED_EPOCH

#: What a restart can say about an agent: the core's verdict, how the agent comes
#: back, and the reason.
Decision = tuple[str, str | None, str]

RETURNS: Decision = ("start", "start", "not_started")
LEGACY: Decision = ("needs_user", None, "no_saved_start")
DAMAGED: Decision = ("needs_user", None, "missing_fact")
STOPPED: Decision = ("stay_stopped", None, "stop_requested")
CANCELED: Decision = ("stay_stopped", None, "bead_canceled")
WORKING: Decision = ("hold", "continue", "working")
ON_HOLD: Decision = ("hold", "start", "repeated_restart")


class Restart:
    """The restart from ``boot-old`` to ``boot-now``.

    Its service host has noted the new boot and has looked at nobody yet.
    """

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        noted: bool = True,
        repeated: bool = False,
    ) -> None:
        self._monkeypatch = monkeypatch
        self._booted_at = STARTED_EPOCH - 60
        if repeated:
            self._observe("boot-older")
            self._booted_at += 60
        self._observe(BOOT_OLD)
        self._booted_at += 60 if repeated else 86_400
        if noted:
            self._observe(BOOT_NOW)

    def _observe(self, boot_id: str) -> None:
        booted_at = datetime.fromtimestamp(self._booted_at, UTC)
        module = "sase.reboot.store"
        self._monkeypatch.setattr(f"{module}.current_boot_id", lambda: boot_id)
        self._monkeypatch.setattr(f"{module}.current_boot_time_utc", lambda: booted_at)
        RebootStore().observe_boot()

    def decide(self, decisions: Mapping[Path, Decision], *, epic_id: str) -> None:
        """Finish the search with one decision about each turn."""
        with self._change() as change:
            change.advance(
                [
                    {
                        "event": "agent_decided",
                        "name": path.name.removeprefix("slot-"),
                        "verdict": {
                            "key": str(path.resolve()),
                            "verdict": verdict,
                            "how": how,
                            "reason": reason,
                            "text": "",
                            **(
                                {"missing_fact": "started"}
                                if reason == "missing_fact"
                                else {}
                            ),
                        },
                    }
                    for path, (verdict, how, reason) in decisions.items()
                ],
                turns=[
                    Turn(
                        turn_dir=str(path.resolve()),
                        artifacts_dir=str(path.resolve()),
                        project_file=str(path.parents[2] / f"{PROJECT}.sase"),
                        process_identity=f"{BOOT_OLD}:1",
                        epic_id=epic_id,
                    )
                    for path in decisions
                ],
            )
            change.retire_boots()

    def advance(self, *events: dict[str, Any]) -> None:
        with self._change() as change:
            change.advance(events)

    def bring_back(self, *paths: Path) -> None:
        for path in paths:
            launch = {"key": str(path.resolve()), "launch_id": f"launch-{path.name}"}
            self.advance({"event": "agent_starting", **launch})
            self.advance({"event": "agent_back", **launch})

    def settle(self) -> None:
        self.advance({"event": "settled"})

    def _change(self) -> Any:
        state = RebootStore().read()
        assert state is not None and state.record is not None
        return RebootStore().change(state.record["restart_id"])
