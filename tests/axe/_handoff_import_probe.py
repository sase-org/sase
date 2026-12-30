"""Fresh-interpreter probe: what a staged-handoff adoption still has to import.

Run as a script. It preloads exactly as a runner does, then reads the source of
the staged-handoff path and reports every first-party import inside a function
that the preload left unloaded. ``--legacy`` preloads the older, narrower set.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import signal
import tempfile
import os
from contextlib import chdir
import sys
from pathlib import Path

#: What each kind runs first, the adopters, the failure cleanup, and what is
#: behind ``start_stage``.
HANDOFF_SOURCES = (
    "sase.plan_gate",
    "sase.plan_gate_stamp",
    "sase._plan_gate_command",
    "sase._plan_gate_envelope",
    "sase._plan_gate_metadata",
    "sase.plan_gate_turn.create",
    "sase.question_gate_turn.create",
    "sase.axe.run_agent_exec_monitor",
    "sase.axe.run_agent_exec_pipe",
    "sase.axe.run_agent_exec_plan",
    "sase.axe.run_agent_exec_questions",
    "sase.axe.run_agent_exec_staged_gate",
    "sase.axe.run_agent_exec_staged_adopters",
    "sase.axe.run_agent_exec_staged_dispatch",
    "sase.axe.run_agent_exec_staged_inactive",
    "sase.axe.run_agent_exec_staged_monitor",
    "sase.axe.run_agent_exec_staged_retention",
    "sase.monitor._start_stage_adopt_context",
    "sase.monitor._start_stage_adopt_flow",
    "sase.monitor._start_stage_adopt_prepared",
    "sase.monitor._start_stage_adopt_proc",
    "sase.monitor.start_launch",
    "sase.monitor.start_stage",
    "sase.monitor.start_stage_adopt",
    "sase.monitor.start_stage_cleanup",
)
WATCHED = (
    "sase.gate_turn.publisher",
    "sase.monitor.start_stage",
    "sase.monitor.supervisor_bootstrap",
    "sase.procs.submission",
    "sase.procs.supervisor_bootstrap",
)
SIGNALS = ("SIGTERM", "SIGINT", "SIGHUP")


def _lazy_imports(module_name: str) -> set[str]:
    """Return the first-party modules *module_name* imports inside functions."""
    spec = importlib.util.find_spec(module_name)
    assert spec is not None and spec.origin is not None
    package = module_name.rpartition(".")[0]
    tree = ast.parse(Path(spec.origin).read_text(encoding="utf-8"))
    found: set[str] = set()
    for function in ast.walk(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in ast.walk(function):
            if isinstance(node, ast.Import):
                found.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                target = importlib.util.resolve_name(
                    "." * node.level + (node.module or ""), package
                )
                found.add(target)
    return {name for name in found if name.split(".")[0] == "sase"}


def _build_gate(kind: str) -> None:
    with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
        os.environ["HOME"] = tmp
        os.environ.pop("SASE_ARTIFACTS_DIR", None)
        if kind == "plan":
            from sase.plan_gate import build_plan_approval_gate_spec

            path = Path(tmp) / "proposal.md"
            path.write_text("""---
tier: tale
title: Gate test
goal: Test memory selection
size: small
decisions:
  note:
    ask: Save this convention?
    memory: [example.md]
    default: false
---
# Test
""")
            spec = build_plan_approval_gate_spec(
                str(path), "test-session", auto_policy_snapshot=None
            )
            assert spec["payload"]["decisions"][0]["memory"]
        else:
            from sase.user_question_actions import user_question_gate_spec

            spec = user_question_gate_spec(
                [{"question": "Which color?"}],
                session_id="test-session",
                auto_policy_snapshot=None,
            )
            assert spec["payload"]["questions"]


def main() -> None:
    from sase.axe import source_skew

    if "--legacy" in sys.argv:
        source_skew._PRELOAD_PACKAGES = ("sase.sdd", "sase.bead", "sase.finalizers")
        source_skew._PRELOAD_MODULE_PREFIXES = ()
        source_skew._PRELOAD_MODULES = tuple(
            name
            for name in source_skew._PRELOAD_MODULES
            if not name.startswith("sase.agent.")
        )
    # A runner has imported its launch phase by the time it preloads.
    import sase.axe.run_agent_runner_launch  # noqa: F401

    before = {name: signal.getsignal(getattr(signal, name)) for name in SIGNALS}
    source_skew.preload_post_gate_modules()
    loaded = set(sys.modules)
    if "--build" in sys.argv:
        _build_gate(sys.argv[-1])
        print(
            json.dumps(
                {
                    "unloaded": sorted(
                        n for n in set(sys.modules) - loaded if n.startswith("sase.")
                    )
                }
            )
        )
        return
    lazy = {name for source in HANDOFF_SOURCES for name in _lazy_imports(source)} | set(
        HANDOFF_SOURCES
    )
    print(
        json.dumps(
            {
                "loaded": [name for name in WATCHED if name in loaded],
                "unloaded": sorted(lazy - loaded),
                "changed_signals": [
                    name
                    for name in SIGNALS
                    if signal.getsignal(getattr(signal, name)) is not before[name]
                ],
            }
        )
    )


if __name__ == "__main__":
    main()
