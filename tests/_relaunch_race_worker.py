"""One process of the concurrent relaunch tests.

Run with ``python -m tests._relaunch_race_worker`` and a JSON spec. Every
process of a race shares one ``SASE_HOME``. After its first scans, a relaunch
waits until the *noise* process has added another agent, so each of those scans
is outdated before it can be published.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import time
from typing import Any

from sase.agent.names import (
    NameCollisionError,
    _registry,
    _registry_sources,
    claim_registered_name,
    reserve_registered_name,
    wipe_force_reuse_owners,
)

_DEADLINE_SECONDS = 60.0


def _wait_for(ready: Any, what: str) -> None:
    deadline = time.monotonic() + _DEADLINE_SECONDS
    while not ready():
        if time.monotonic() > deadline:
            raise TimeoutError(f"no {what} in time")
        time.sleep(0.005)  # sase-test-wait: polls for a file of another process


def _write_agent(path: Path, name: str) -> None:
    path.mkdir(parents=True)
    # The name appears at once or not at all, as it does for a real agent.
    temporary = path / ".agent_meta.tmp"
    temporary.write_text(
        json.dumps({"name": name, "workflow_name": name}), encoding="utf-8"
    )
    temporary.rename(path / "agent_meta.json")


def _noise_count(spec: dict[str, Any]) -> int:
    return len(list(Path(spec["runs"]).glob("2030*/agent_meta.json")))


def _outdate_first_scans(spec: dict[str, Any]) -> None:
    real_scan = _registry_sources._scan_once
    remaining = spec["outdated_scans"]

    def scan() -> _registry_sources.NameSources:
        nonlocal remaining
        sources = real_scan()
        if remaining:
            remaining -= 1
            seen = _noise_count(spec)
            _wait_for(lambda: _noise_count(spec) > seen, "noise")
            if not remaining:
                Path(spec["overlapped"]).touch()
        return sources

    _registry_sources._scan_once = scan


def _relaunch(spec: dict[str, Any]) -> dict[str, Any]:
    fallbacks = 0
    real_locked = _registry._rebuild_name_registry_locked

    def locked(*args: Any) -> dict[str, Any]:
        nonlocal fallbacks
        fallbacks += 1
        return real_locked(*args)

    stubbed: Any = _registry
    stubbed._rebuild_name_registry_locked = locked
    if spec["force_fallback"]:
        _registry._REBUILD_LOCK_RETRIES = 0
    _outdate_first_scans(spec)
    new = Path(spec["new_dir"])
    wipe_force_reuse_owners([spec["name"]], allow_container_skip=False)
    reserve_registered_name(spec["name"], new)
    _write_agent(new, spec["name"])
    claim_registered_name(spec["name"], new)
    return {"fallbacks": fallbacks}


def _noise(spec: dict[str, Any]) -> dict[str, Any]:
    names: list[str] = []
    overlapped = [Path(path) for path in spec["overlapped"]]

    def add() -> bool:
        name = f"noise-{len(names)}"
        _write_agent(Path(spec["runs"], f"2030{len(names):010d}"), name)
        names.append(name)
        time.sleep(0.02)  # sase-test-wait: spreads new agents over the scans
        return all(path.exists() for path in overlapped)

    _wait_for(add, "overlap")
    return {"names": names}


def _claim(spec: dict[str, Any]) -> dict[str, Any]:
    Path(spec["ready"]).touch()
    _wait_for(Path(spec["start"]).exists, "start")
    try:
        reserve_registered_name(spec["name"], spec["new_dir"])
    except NameCollisionError:
        return {"won": False}
    return {"won": True}


def main() -> None:
    spec = json.loads(sys.argv[1])
    action = {"relaunch": _relaunch, "noise": _noise, "claim": _claim}[spec["action"]]
    print(json.dumps({"pid": os.getpid(), **action(spec)}))


if __name__ == "__main__":
    main()
