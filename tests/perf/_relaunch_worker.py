"""One process of the relaunch benchmark, run against a private ``SASE_HOME``.

``bench_agent_relaunch.py`` starts this file as a script, once per step, so
that each step is a fresh process like the procs behind ``,x``. It imports only
``sase`` and the standard library. ``PYTHONPATH`` can therefore point it at an
older checkout to measure that one with the same steps.

It drives the real CLI entry point. Three things are held back: a signal only
reaches the sleepers that the benchmark started, the only program that may start is git below the
benchmark's own directory, and the agent runner is replaced by a made-up pid
right where the core would spawn it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from typing import Any, NoReturn

SLEEPERS_ENV = "RELAUNCH_BENCH_SLEEPERS"
MARKER = ".relaunch-bench-home"
_FAKE_RUNNER_PID = 999_999_999


def _require_private_home() -> Path:
    """Refuse to run anywhere but in a home that the benchmark made."""
    home = Path(os.environ["SASE_HOME"]).resolve()
    if not (home / MARKER).is_file():
        raise SystemExit(f"{home} is not a benchmark home")
    return home


def _guard_host(home: Path) -> None:
    """Keep every signal and every new program away from the host."""
    allowed = {int(pid) for pid in os.environ.get(SLEEPERS_ENV, "").split(",") if pid}

    def guarded(name: str, real: Callable[..., Any]) -> Callable[..., Any]:
        def send(pid: int, sig: int, *rest: Any) -> Any:
            if sig != 0 and pid not in allowed:
                raise PermissionError(f"benchmark refused {name}({pid}, {sig})")
            return real(pid, sig, *rest)

        return send

    os.kill = guarded("kill", os.kill)
    os.killpg = guarded("killpg", os.killpg)
    if hasattr(signal, "pidfd_send_signal"):
        # Without it the kill falls back to the guarded ``os.kill``.
        del signal.pidfd_send_signal

    root = home.parent
    # A remote of a copied project must stay out of reach.
    os.environ["GIT_ALLOW_PROTOCOL"] = "file"

    class LocalGitOnly(subprocess.Popen):  # type: ignore[type-arg]
        def __init__(self, args: Any, *rest: Any, **kwargs: Any) -> None:
            if not _is_local_git(args, kwargs.get("cwd"), root):
                print(f"refused program: {args}", file=sys.stderr)
                raise FileNotFoundError(f"benchmark refused to start {args}")
            super().__init__(args, *rest, **kwargs)

    subprocess.Popen = LocalGitOnly  # type: ignore[misc]


def _is_local_git(args: Any, cwd: Any, root: Path) -> bool:
    """Return whether *args* is a git command that stays below *root*."""
    if not isinstance(args, (list, tuple)) or not args:
        return False
    words = [str(word) for word in args]
    paths = [Path(cwd or os.getcwd()), *(Path(w) for w in words[1:] if w[:1] == "/")]
    return Path(words[0]).name == "git" and all(
        path.resolve().is_relative_to(root) for path in paths
    )


def _stub_runner_start() -> None:
    from sase.core import agent_launch_facade

    def spawn(
        _prepared: Any,
        *,
        env: dict[str, str],
        claim_callback: Callable[[int], bool] | None = None,
        append_output: bool = False,
    ) -> int:
        del env, append_output
        if claim_callback is not None and not claim_callback(_FAKE_RUNNER_PID):
            raise RuntimeError("the workspace claim failed")
        return _FAKE_RUNNER_PID

    stubbed: Any = agent_launch_facade
    stubbed.spawn_prepared_agent_process = spawn


def _run_cli(spec: dict[str, Any]) -> NoReturn:
    """Run one ``sase`` command the way a durable proc does."""
    from sase.agent.launch_timing import LaunchTimingRecorder
    from sase.main.entry import main

    _stub_runner_start()
    sys.argv = ["sase", *spec["argv"]]
    # Code from before the two operations had recorders reports to this one.
    with LaunchTimingRecorder("relaunch_bench", durable=True):
        main()


def _prepare(spec: dict[str, Any]) -> None:
    """Add the synthetic targets and write the requests that ``,x`` would send."""
    from sase.agent.names import claim_registered_name
    from sase.core.agent_artifact_index_lifecycle import (
        update_agent_artifact_index_for_marker_mutation,
    )

    for target in spec["targets"]:
        path = Path(target["artifacts_dir"])
        _write_target(path, target)
        for member in target.get("members", ()):
            # The later turns of a session stay when its first one is dismissed.
            turn = {**target, **member, "parent_timestamp": path.name}
            _write_target(Path(turn["artifacts_dir"]), turn)
            update_agent_artifact_index_for_marker_mutation(turn["artifacts_dir"])
        claim_registered_name(target["name"], path)
        update_agent_artifact_index_for_marker_mutation(path)
        _write_request(
            target["cleanup_request"], "agent.cleanup", _cleanup_payload(target)
        )
        _write_request(
            target["launch_request"],
            "run.launch",
            {
                "prompt": f"%id:!{target['relaunch']}\nSay hello.",
                "workflow": "ace(run)",
                "allow_force_reuse": True,
            },
        )


def _write_target(path: Path, target: dict[str, Any]) -> None:
    from sase.core.process_identity import process_identity_token

    pid = target["pid"]
    path.mkdir(parents=True)
    meta: dict[str, Any] = {
        "name": target["name"],
        "workflow_name": target["name"],
        "cl_name": target["name"],
        "model": "bench",
        "llm_provider": "claude",
        "run_started_at": datetime.now().isoformat(),
    }
    if target["session"]:
        meta |= {"workflow_name": target["session"], "agent_session": target["session"]}
    if "parent_timestamp" in target:
        meta["parent_timestamp"] = target["parent_timestamp"]
    if pid:
        meta |= {"pid": pid, "process_identity": process_identity_token(pid)}
    (path / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    if not pid:
        (path / "done.json").write_text(
            json.dumps({"name": target["name"], "outcome": "completed"}),
            encoding="utf-8",
        )


def _write_request(path: str, operation: str, payload: dict[str, Any]) -> None:
    from sase.ops import names
    from sase.ops.io import write_operation_request
    from sase.ops.models import DurableOperationRequest

    known = {"agent.cleanup": names.AGENT_CLEANUP, "run.launch": names.RUN_LAUNCH}
    write_operation_request(
        path, DurableOperationRequest(operation=known[operation], payload=payload)
    )


def _cleanup_payload(target: dict[str, Any]) -> dict[str, Any]:
    from sase.ace.tui.actions.agents._dismiss_cleanup import (
        dismissed_identities_from_plan,
        plan_dismissal_side_effects,
    )
    from sase.ace.tui.actions.agents._kill_cleanup_planning import (
        plan_single_agent_kill_cleanup,
    )
    from sase.ace.tui.actions.cleanup_payload import json_identities, serialize_agent
    from sase.ace.tui.models.agent import Agent, AgentType
    from sase.core.agent_cleanup_wire import agent_cleanup_wire_to_json_dict

    running = bool(target["pid"])
    agent = Agent(
        agent_type=AgentType.RUNNING,
        cl_name=target["name"],
        project_file=target["project_file"],
        status="RUNNING" if running else "DONE",
        start_time=datetime.now(),
        raw_suffix=Path(target["artifacts_dir"]).name,
        pid=target["pid"] or None,
    )
    agent.agent_name = target["name"]
    agent.artifacts_dir = target["artifacts_dir"]
    row = serialize_agent(agent)
    if running:
        plan = plan_single_agent_kill_cleanup(agent, [agent])
        added = {agent.identity}
    else:
        plan = plan_dismissal_side_effects([agent], [agent])
        added = dismissed_identities_from_plan(plan) or {agent.identity}
    return {
        "action": "kill" if running else "dismiss",
        "transaction": "single_kill" if running else "single_dismiss",
        "added_identities": json_identities(added),
        "agent": row,
        "agents_with_children": [row],
        "related_agents": [row],
        "cleanup_plan": agent_cleanup_wire_to_json_dict(plan),
        "identity": str(agent.identity),
        "kind": "running",
        "refresh_notifications": True,
    }


def _warm(spec: dict[str, Any]) -> None:
    """Bring the registry, its source cache, and the projection up to date."""
    from sase.agent.names import rebuild_name_registry
    from sase.core import agent_artifact_index_lifecycle

    lifecycle: Any = agent_artifact_index_lifecycle
    # A copy has no running agent, so this would end thousands of them. It is
    # background work that no relaunch waits for.
    lifecycle._run_active_tier_maintenance = lambda _index, report: report
    rebuild_name_registry()
    if spec["verify_projection"]:
        lifecycle.sync_dismissed_agent_artifact_index()


def _build_index(_spec: dict[str, Any]) -> None:
    """Index a generated archive the way a new machine would."""
    from sase.ace.dismissed_agents import rebuild_dismissed_bundle_index
    from sase.core.agent_scan_facade import (
        default_agent_artifact_index_path,
        rebuild_agent_artifact_index,
    )
    from sase.core.paths import sase_projects_dir

    rebuild_dismissed_bundle_index()
    rebuild_agent_artifact_index(
        default_agent_artifact_index_path(), sase_projects_dir()
    )


def _max_rss_mb() -> int | None:
    # ``ru_maxrss`` would also count the process that this one was forked from.
    try:
        status = Path("/proc/self/status").read_text(encoding="utf-8")
    except OSError:
        return None
    return int(status.split("VmHWM:")[1].split()[0]) // 1024


@contextmanager
def _stats(path: str | None) -> Iterator[None]:
    """Record the CPU time and how often the whole projection was rebuilt."""
    from sase.core import agent_artifact_index_lifecycle as lifecycle

    full_syncs = 0
    real = lifecycle._sync_projection

    def counted(*args: Any, **kwargs: Any) -> Any:
        nonlocal full_syncs
        full_syncs += 1
        return real(*args, **kwargs)

    lifecycle._sync_projection = counted
    try:
        yield
    finally:
        if path:
            stats = {
                "cpu_s": time.process_time(),
                "max_rss_mb": _max_rss_mb(),
                "full_syncs": full_syncs,
            }
            Path(path).write_text(json.dumps(stats), encoding="utf-8")


_ACTIONS: dict[str, Callable[[dict[str, Any]], None]] = {
    "cli": _run_cli,
    "prepare": _prepare,
    "warm": _warm,
    "build-index": _build_index,
}


def main() -> None:
    spec = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    _guard_host(_require_private_home())
    with _stats(spec.get("stats_file")):
        _ACTIONS[spec["action"]](spec)


if __name__ == "__main__":
    main()
