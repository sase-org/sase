"""Benchmark for ``,x`` relaunches against a large agent archive.

``,x`` runs two procs in a row: ``sase agent persist-cleanup`` ends the old
agent, then ``sase run`` takes over its name. This runs both as real processes
through the real CLI, in a private ``SASE_HOME``, for a running agent, a
finished one and a session of two turns, alone and four at once. ``_relaunch_worker.py`` says what is stubbed.

    python tests/perf/bench_agent_relaunch.py
    python tests/perf/bench_agent_relaunch.py --copy-home ~/.sase

The first form generates an archive. The second copies the needed stores of a
real home, and never changes that home. Its targets go into the copied project
with the most run folders. Both delete their files at the end.
The ``first_use`` state is the first relaunch after an upgrade, with
cold files. ``--source-root`` measures another checkout, such as an older one.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import product
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from typing import Any

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from tests.perf import _relaunch_home as homes  # noqa: E402
from tests.perf._relaunch_worker import SLEEPERS_ENV  # noqa: E402

pytestmark = pytest.mark.slow

_WORKER = Path(__file__).with_name("_relaunch_worker.py")
_KEPT_ENV = ("PATH", "LANG", "LC_ALL", "TZ", "TMPDIR")
_KINDS = ("running", "finished", "session")


@dataclass
class Bench:
    """One private home and the checkout that is measured in it."""

    root: Path
    home: Path
    source_root: Path = _REPO_ROOT
    # The project that the old agents belong to.
    project: str = homes.GENERATED_PROJECT
    timeout: float = 1800.0
    verified: bool = False
    _steps: int = 0
    _sleepers: list[subprocess.Popen[bytes]] = field(default_factory=list)

    def step(self, action: str, label: str, **spec: Any) -> dict[str, Any]:
        """Run one worker process to its end and report what it did."""
        process, files, started = self.start(action, label, **spec)
        code = process.wait(timeout=self.timeout)
        wall = time.perf_counter() - started
        if code != 0:
            raise RuntimeError(
                f"{label} exited with {code}:\n"
                + files["log"].read_text(encoding="utf-8")[-4000:]
            )
        return {"wall_s": round(wall, 2), **_measurements(files)}

    def start(
        self, action: str, label: str, **spec: Any
    ) -> tuple[subprocess.Popen[bytes], dict[str, Path], float]:
        self._steps += 1
        base = self.root / "steps" / f"{self._steps:03d}-{label}"
        base.mkdir(parents=True)
        files = {
            "log": base / "output.log",
            "stats": base / "stats.json",
            "timing": base / "timing.jsonl",
        }
        spec_path = base / "spec.json"
        spec_path.write_text(
            json.dumps({"action": action, "stats_file": str(files["stats"]), **spec}),
            encoding="utf-8",
        )
        env = {key: os.environ[key] for key in _KEPT_ENV if key in os.environ}
        env |= {
            "HOME": str(self.root / "user-home"),
            "SASE_HOME": str(self.home),
            "SASE_TMPDIR": str(self.root / "tmp"),
            "SASE_TUI_LAUNCH_TIMING_PATH": str(files["timing"]),
            "PYTHONPATH": str(self.source_root / "src"),
            SLEEPERS_ENV: ",".join(str(sleeper.pid) for sleeper in self._sleepers),
        }
        if "request" in spec:
            env["SASE_PROC_REQUEST_PATH"] = spec["request"]
            env["SASE_PROC_OPERATION"] = spec["operation"]
        cwd = self.root / "cwd"
        cwd.mkdir(exist_ok=True)
        with files["log"].open("wb") as log:
            started = time.perf_counter()
            process = subprocess.Popen(
                [sys.executable, str(_WORKER), str(spec_path)],
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        return process, files, started

    def sleeper(self) -> int:
        """Start a harmless process that stands in for a running agent."""
        process = subprocess.Popen(
            ["sleep", "3600"],
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self._sleepers.append(process)
        return process.pid

    def stop_sleepers(self) -> None:
        for process in self._sleepers:
            if process.poll() is None:
                process.kill()
            process.wait()
        self._sleepers.clear()


def _measurements(files: dict[str, Path]) -> dict[str, Any]:
    """Sum up the timing records and counters of one process."""
    stats = json.loads(files["stats"].read_text(encoding="utf-8"))
    stages: dict[str, float] = {}
    counts = dict.fromkeys(
        ("full_scans", "parsed_source_files", "reused_source_files", "rebuilds"), 0
    )
    fallbacks = 0
    lock_wait_ms = lock_hold_ms = 0.0
    lines = (
        files["timing"].read_text(encoding="utf-8").splitlines()
        if files["timing"].exists()
        else []
    )
    for record in map(json.loads, lines):
        if record["event"] != "launch_timing_stage":
            continue
        for key in counts:
            counts[key] += record.get(key, 0)
        fallbacks += bool(record.get("locked_fallback"))
        lock_wait_ms += record.get("lock_wait_ms", 0.0)
        if record["stage"] == "registry_lock_hold":
            lock_hold_ms += record["elapsed_ms"]
        if record["operation"] in {"agent_cleanup", "run_launch"}:
            stage = record["stage"]
            if "parent_stage" not in record:
                stages[stage] = stages.get(stage, 0.0) + record["elapsed_ms"]
    return {
        "cpu_s": round(stats["cpu_s"], 2),
        "max_rss_mb": stats["max_rss_mb"],
        "full_syncs": stats["full_syncs"],
        **counts,
        "locked_fallbacks": fallbacks,
        "name_lock_wait_s": round(lock_wait_ms / 1000, 2),
        "name_lock_hold_s": round(lock_hold_ms / 1000, 2),
        "refused_programs": files["log"]
        .read_text(encoding="utf-8", errors="replace")
        .count("refused program:"),
        "stages_s": {name: round(ms / 1000, 2) for name, ms in stages.items()},
    }


def run_batch(
    bench: Bench, *, kind: str, count: int, first_use: bool, label: str
) -> dict[str, Any]:
    """Relaunch *count* agents of one *kind* at the same time."""
    targets = _targets(bench, kind=kind, count=count, label=label)
    bench.step("prepare", f"{label}-prepare", targets=targets)
    if first_use:
        homes.reset_to_first_use(bench.home)
    else:
        bench.step("warm", f"{label}-warm", verify_projection=not bench.verified)
        # Every later cleanup keeps the verified start usable.
        bench.verified = True
        # A file this new is parsed again on purpose, so let the last one age.
        time.sleep(2.1)  # sase-test-wait: lets the files get old enough to be cached
    load = os.getloadavg()[0]
    stalled_before = _stalled_seconds()

    def relaunch(target: dict[str, Any]) -> dict[str, Any]:
        cleanup = bench.step(
            "cli",
            f"{target['relaunch']}-cleanup",
            argv=["agent", "persist-cleanup"],
            request=target["cleanup_request"],
            operation="agent.cleanup",
        )
        launch = bench.step(
            "cli",
            f"{target['relaunch']}-launch",
            argv=["run"],
            request=target["launch_request"],
            operation="run.launch",
        )
        return {"cleanup": cleanup, "launch": launch}

    try:
        with ThreadPoolExecutor(count) as pool:
            agents = list(pool.map(relaunch, targets))
    finally:
        bench.stop_sleepers()
    _require_replaced(bench.home, targets)
    return {
        "kind": kind,
        "at_once": count,
        "state": "first_use" if first_use else "warm",
        "load_before": round(load, 1),
        # How long some process of the host waited for memory or the disk.
        "host_stalled_s": {
            name: round(seconds - stalled_before[name], 1)
            for name, seconds in _stalled_seconds().items()
        },
        "slowest_cleanup_s": max(agent["cleanup"]["wall_s"] for agent in agents),
        "slowest_launch_s": max(agent["launch"]["wall_s"] for agent in agents),
        "agents": agents,
    }


def _stalled_seconds() -> dict[str, float]:
    stalled = {}
    for name in ("memory", "io"):
        path = Path("/proc/pressure", name)
        if path.is_file():
            total = path.read_text(encoding="utf-8").split("total=")[1].split()[0]
            stalled[name] = int(total) / 1_000_000
    return stalled


def _targets(
    bench: Bench, *, kind: str, count: int, label: str
) -> list[dict[str, Any]]:
    requests = bench.root / "requests"
    requests.mkdir(exist_ok=True)
    project_file = bench.home / "projects" / bench.project / f"{bench.project}.sase"
    now = datetime.now()
    targets = []
    for index in range(count):
        relaunch = name = f"relaunch-{label}-{index}"
        session = members = None
        if kind == "session":
            session, name = relaunch, f"{relaunch}--plan"
        run = _run_dir(bench, now + timedelta(seconds=index))
        if session is not None:
            later = _run_dir(bench, now + timedelta(seconds=count + index))
            members = [{"name": f"{session}--code", "artifacts_dir": str(later)}]
        targets.append(
            {
                "name": name,
                "relaunch": relaunch,
                "session": session,
                "members": members or [],
                "artifacts_dir": str(run),
                "project_file": str(project_file),
                "pid": bench.sleeper() if kind == "running" else 0,
                "cleanup_request": str(requests / f"{relaunch}-cleanup.json"),
                "launch_request": str(requests / f"{relaunch}-launch.json"),
            }
        )
    return targets


def _run_dir(bench: Bench, moment: datetime) -> Path:
    suffix = f"{moment:%Y%m%d%H%M%S}"
    runs = homes.runs_dir(bench.home, bench.project)
    return runs / suffix[:6] / suffix[6:8] / suffix


def _require_replaced(home: Path, targets: list[dict[str, Any]]) -> None:
    """Fail unless each old agent is gone and its name is free again.

    The new runner claims the name, and that is the part that is stubbed.
    """
    text = (home / "agent_name_registry.json").read_text(encoding="utf-8")
    entries = json.loads(text)["entries"]
    for target in targets:
        for turn in (target, *target["members"]):
            if Path(turn["artifacts_dir"]).exists():
                raise RuntimeError(f"{turn['name']} was not removed")
        for name in (target["name"], target["relaunch"]):
            if name in entries:
                raise RuntimeError(f"{name} is still taken: {entries[name]}")


@contextmanager
def open_bench(
    base_dir: Path | None,
    *,
    copy_from: Path | None,
    artifacts: int,
    bundles: int,
    source_root: Path = _REPO_ROOT,
) -> Iterator[Bench]:
    """Build a private home, and delete it again at the end."""
    with tempfile.TemporaryDirectory(prefix="sase-relaunch-", dir=base_dir) as root_dir:
        root = Path(root_dir).resolve()
        (root / "tmp").mkdir()
        if copy_from is None:
            home = homes.new_home(root)
            homes.generate_archive(home, artifacts=artifacts, bundles=bundles)
        else:
            home = homes.new_home(root, config_from=Path.home() / ".config/sase")
            homes.copy_home(copy_from, home)
        bench = Bench(root, home, source_root)
        try:
            if copy_from is None:
                bench.step("build-index", "build-index")
            else:
                bench.verified = homes.has_verified_projection(home)
                bench.project = homes.largest_project(home)
            yield bench
        finally:
            bench.stop_sleepers()


def run_bench(
    *,
    artifacts: int,
    bundles: int,
    kinds: tuple[str, ...] = _KINDS,
    at_once: tuple[int, ...] = (1, 4),
    states: tuple[str, ...] = ("first_use", "warm"),
    base_dir: Path | None = None,
    copy_from: Path | None = None,
    source_root: Path = _REPO_ROOT,
    repeat: int = 1,
) -> dict[str, Any]:
    """Measure every combination *repeat* times and return the report."""
    batches = []
    with open_bench(
        base_dir,
        copy_from=copy_from,
        artifacts=artifacts,
        bundles=bundles,
        source_root=source_root,
    ) as bench:
        target_project_runs = homes.run_count(bench.home, bench.project)
        rounds = product(range(repeat), states, at_once, kinds)
        for number, state, count, kind in rounds:
            batch = run_batch(
                bench,
                kind=kind,
                count=count,
                first_use=state == "first_use",
                label=f"r{number}-{state.replace('_', '-')}-{kind}-{count}",
            )
            batches.append(batch)
            print(_summary(batch), file=sys.stderr, flush=True)
    return {
        "tool": "bench_agent_relaunch",
        "source_root": str(source_root),
        "copied": copy_from is not None,
        "target_project_runs": target_project_runs,
        "artifacts": artifacts if copy_from is None else None,
        "bundles": bundles if copy_from is None else None,
        "batches": batches,
    }


def _summary(batch: dict[str, Any]) -> str:
    launches = [agent["launch"] for agent in batch["agents"]]
    return (
        f"{batch['state']:9} {batch['kind']:8} x{batch['at_once']}: "
        f"cleanup {batch['slowest_cleanup_s']:.1f} s, "
        f"launch {batch['slowest_launch_s']:.1f} s, "
        f"rebuilds {max(launch['rebuilds'] for launch in launches)}, "
        f"scans {max(launch['full_scans'] for launch in launches)}, "
        f"locked {sum(launch['locked_fallbacks'] for launch in launches)}, "
        f"lock wait {max(launch['name_lock_wait_s'] for launch in launches):.1f} s, "
        f"load {batch['load_before']}, stalled {batch['host_stalled_s']}"
    )


def _names(value: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in value.split(",") if item.strip())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=int, default=5000)
    parser.add_argument("--bundles", type=int, default=15000)
    parser.add_argument("--copy-home", type=Path, metavar="SASE_HOME")
    parser.add_argument("--kinds", type=_names, default=_KINDS)
    parser.add_argument("--at-once", type=_names, default=("1", "4"))
    parser.add_argument("--states", type=_names, default=("first_use", "warm"))
    parser.add_argument("--base-dir", type=Path)
    parser.add_argument("--source-root", type=Path, default=_REPO_ROOT)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    report = run_bench(
        artifacts=args.artifacts,
        bundles=args.bundles,
        kinds=args.kinds,
        at_once=tuple(int(count) for count in args.at_once),
        states=args.states,
        base_dir=args.base_dir,
        copy_from=args.copy_home,
        source_root=args.source_root.resolve(),
        repeat=args.repeat,
    )
    text = json.dumps(report, indent=2) + "\n"
    if args.output is None:
        print(text)
    else:
        args.output.write_text(text, encoding="utf-8")
    return 0


def test_bench_agent_relaunch_smoke(tmp_path: Path) -> None:
    report = run_bench(
        artifacts=60, bundles=60, at_once=(1,), states=("warm",), base_dir=tmp_path
    )

    assert [batch["kind"] for batch in report["batches"]] == list(_KINDS)
    for batch in report["batches"]:
        (agent,) = batch["agents"]
        assert agent["cleanup"]["full_syncs"] == 0
        assert agent["launch"]["full_syncs"] == 0
        # One scan for the catalog and one to release the names. A session is
        # looked up by its own name first, and then by its turns.
        scans = 3 if batch["kind"] == "session" else 2
        assert agent["launch"]["full_scans"] == scans, batch["kind"]
        assert agent["launch"]["rebuilds"] == 1
        assert agent["launch"]["locked_fallbacks"] == 0
        assert {"force_reuse_plan", "wipe", "launch"} <= set(
            agent["launch"]["stages_s"]
        )
    assert list(tmp_path.iterdir()) == []


if __name__ == "__main__":
    raise SystemExit(main())
