"""A machine with urgency levels, written to the real user config."""

from __future__ import annotations

import copy
import json
import os
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import yaml  # type: ignore[import-untyped]

from sase.axe import run_agent_wait_slots
from sase.axe.run_agent_markers import record_run_started_at
from tests._queue_role_weight_helpers import (
    PHASE,
    boot_turn,
    direct_phase_request,
    planner,
    read_turn,
)

ZONE = ZoneInfo("America/New_York")
LIMIT = 32
CODER = "20261229120100"

LEVELS: dict[str, Any] = {
    "default_level": 3,
    "job_level": 5,
    "default_profile": "active",
    "levels": {
        "u0": {
            "description": "Drop everything.",
            "capacity": "1.5x",
            "priority": 1,
            "applies_to": "everyone",
        },
        "u1": {"description": "Needed today.", "keep_free": 0, "priority": 5},
        "u2": {"description": "Next up.", "keep_free": 4, "priority": 8},
        "u3": {"description": "Normal work.", "keep_free": 8, "priority": 10},
        "u4": {"description": "When there is room.", "keep_free": 12, "priority": 20},
        "u5": {"description": "Upkeep.", "keep_free": 16, "priority": 30},
    },
    "profiles": {
        "active": {"description": "At my desk."},
        "inactive": {
            "description": "Around, but launching less.",
            "icon": "◐",
            "hours": "17:00-00:00",
            "free_up": 4,
        },
        "sleeping": {
            "description": "Asleep.",
            "hours": "00:00-06:00",
            "free_up": 8,
        },
    },
}


class UrgentMachine:
    """The user config and the clock that the urgency lookup reads."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.set_time("12:00")
        monkeypatch.setattr(
            "sase.core.runner_slots.urgency.time",
            SimpleNamespace(time=lambda: self.now),
        )
        monkeypatch.setattr("sase.core.time._cached_timezone", ZONE)
        self.write(LEVELS)

    @property
    def config_file(self) -> Path:
        from sase.config import core

        core.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        return core.CONFIG_DIR / "sase.yml"

    def set_time(self, clock: str) -> None:
        hour, minute = map(int, clock.split(":"))
        self.now = datetime(2027, 1, 4, hour, minute, tzinfo=ZONE).timestamp()

    def write(self, urgency: object, **worker: Any) -> None:
        """Write *urgency*, and a worker that weighs 4 units."""
        config: dict[str, Any] = {"roles": {"worker": {"weight": 4, **worker}}}
        if urgency is not None:
            config["urgency"] = urgency
        self.write_text(yaml.safe_dump(config, allow_unicode=True))

    def write_text(self, text: str) -> None:
        self.config_file.write_text(text, encoding="utf-8")


def levels_with(**changes: Any) -> dict[str, Any]:
    """Return the levels with the top-level *changes*."""
    return {**copy.deepcopy(LEVELS), **changes}


def worker(home: Path, prompt: str = "Do work", **kwargs: Any) -> Path:
    """Boot an epic phase, which starts as a worker."""
    return boot_turn(
        home,
        kwargs.pop("timestamp", CODER),
        prompt=prompt,
        epic_work=dict(PHASE),
        commit_request=direct_phase_request(),
        **kwargs,
    )


def busy(home: Path, units: float, timestamp: str = "20261229120200") -> Path:
    """Write another agent that holds *units*."""
    return planner(
        home,
        timestamp,
        name=f"busy-{timestamp}",
        agent_session=f"busy-{timestamp}",
        queue_weight=units,
        queue_weight_explicit=True,
        runner_claim_owner_key=timestamp,
        # The parent's pid: no other turn of the test may share this process.
        pid=os.getppid(),
    )


class Runner:
    """One runner's polls, which all share its in-memory metadata."""

    def __init__(self, path: Path, **directives: Any) -> None:
        self.path = path
        self.meta = read_turn(path)
        self.directives = directives

    def claim(self) -> str:
        return record_run_started_at(str(self.path), self.meta)

    def poll(self) -> bool:
        started, _parked = run_agent_wait_slots._try_claim_runner_slot(
            artifacts_dir=str(self.path),
            cl_name="cl",
            timestamp=self.path.name,
            **{"directive_threshold": None, **self.directives},
            directive_queue_weight=self.meta["queue_weight"],
            directive_queue_weight_explicit=self.meta["queue_weight_explicit"],
            agent_meta=self.meta,
            claim=self.claim,
        )
        return started is not None

    def marker(self) -> dict[str, Any]:
        return json.loads((self.path / "waiting.json").read_text("utf-8"))

    def edit_marker(self, drop: tuple[str, ...] = (), **fields: Any) -> None:
        kept = {key: value for key, value in self.marker().items() if key not in drop}
        (self.path / "waiting.json").write_text(json.dumps({**kept, **fields}), "utf-8")

    def admission_limit(self) -> float:
        """Return the limit that the last check held the turn to."""
        return admission_limits()[str(self.path)]


def admission_limits() -> dict[str, float]:
    """Return each waiter's limit, as every screen and count gets it."""
    from sase.core.runner_slots import collect_runner_slot_records
    from sase.core.runner_slots import runner_capacity_snapshot

    snapshot = runner_capacity_snapshot(
        collect_runner_slot_records(), lambda _record: True, effective_limit=LIMIT
    )
    return {
        waiter["artifact_dir"]: waiter["admission_limit"]
        for waiter in snapshot["waiters"]
    }
