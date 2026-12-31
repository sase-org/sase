"""Live systemd regression: only the runner a scope was made for sweeps it."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from sase.agent.scope_sweep import AGENT_SCOPE_UNIT_ENV, AGENT_SCOPE_UNIT_PREFIX
from sase.detach_scope import (
    DETACH_SCOPE_DISABLE_ENV,
    _cgroup_has_user_manager,
    _user_manager_reachable,
    detach_scope,
    process_systemd_unit,
)

# Both fake runners. It takes the throwaway unit's name apart from the marker,
# and will not sweep from any other cgroup: a sweep there would reach real work.
_RUNNER = r"""
import json
import os
import subprocess
import sys
from pathlib import Path

from sase.agent.scope_sweep import AGENT_SCOPE_UNIT_ENV, sweep_own_agent_scope
from sase.detach_scope import process_systemd_unit

role, out = sys.argv[1], Path(sys.argv[2])
prefix = sys.argv[3]


def unit_is_throwaway() -> str:
    unit = process_systemd_unit(os.getpid())
    # ``systemd-run`` names the unit ``<prefix>-<launcher pid>-<ns>.scope``.
    if unit is None or not unit.startswith(prefix + "-") or not unit.endswith(".scope"):
        sys.exit(f"refusing to sweep outside the throwaway scope: {unit}")
    return unit


def sweep():
    unit_is_throwaway()
    return sweep_own_agent_scope(
        context="exit", enabled=True, grace_seconds=2, spare_patterns=()
    )


if role == "nested":
    declined = sweep() is None
    out.write_text(json.dumps({"declined": declined}))
    sys.exit(0 if declined else 3)

unit = unit_is_throwaway()
nested_out = out.with_name("nested.json")
env = {k: v for k, v in os.environ.items() if k != AGENT_SCOPE_UNIT_ENV}
nested = subprocess.run(
    [sys.executable, __file__, "nested", str(nested_out), prefix],
    env=env,
    timeout=60,
)
# An intermediate starts a bounded sleeper and exits, so that the sleeper is
# not a live descendant of this runner, which the sweep would protect.
starter = (
    "import subprocess\n"
    "p = subprocess.Popen(['sleep', '60'], stdin=subprocess.DEVNULL,"
    " stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
    "print(p.pid)\n"
)
sleeper = int(
    subprocess.run(
        [sys.executable, "-c", starter],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    ).stdout
)
result = sweep()
out.write_text(
    json.dumps(
        {
            "unit": unit,
            "marker": os.environ.get(AGENT_SCOPE_UNIT_ENV),
            "nested_returncode": nested.returncode,
            "nested": json.loads(nested_out.read_text()),
            "sleeper": sleeper,
            "terminated": None if result is None else [m.pid for m in result.terminated],
        }
    )
)
"""


def _cgroup_v2() -> bool:
    try:
        text = Path("/proc/self/cgroup").read_text(encoding="utf-8")
    except OSError:
        return False
    return any(line.startswith("0::") for line in text.splitlines())


def test_live_nested_runner_does_not_sweep_the_outer_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if sys.platform != "linux":
        pytest.skip("Linux-only cgroup regression")
    monkeypatch.delenv(DETACH_SCOPE_DISABLE_ENV, raising=False)
    monkeypatch.delenv("SASE_AXE_DISABLE_SYSTEMD_SCOPE", raising=False)
    monkeypatch.delenv(AGENT_SCOPE_UNIT_ENV, raising=False)
    if not _cgroup_v2():
        pytest.skip("cgroup v2 is unavailable")
    if not (_cgroup_has_user_manager() or _user_manager_reachable()):
        pytest.skip("user systemd manager is unreachable")
    if shutil.which("systemd-run") is None:
        pytest.skip("systemd-run is unavailable")
    # Probed apart, so that a later failure cannot be read as "no systemd".
    probe = subprocess.run(
        ["systemd-run", "--user", "--scope", "--quiet", "--collect", "--", "true"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if probe.returncode != 0:
        pytest.skip(f"systemd-run failed: {probe.stderr.strip()[-500:]}")

    script = tmp_path / "run_agent_runner.py"
    script.write_text(_RUNNER, encoding="utf-8")
    out = tmp_path / "outer.json"
    prefix = f"{AGENT_SCOPE_UNIT_PREFIX}-livetest{time.time_ns()}"
    launch = detach_scope(
        [sys.executable, str(script), "outer", str(out), prefix],
        description="SASE scope sweep live test",
        unit_prefix=prefix,
        unit_env=AGENT_SCOPE_UNIT_ENV,
    )
    if not launch.escaped or launch.method != "systemd-run":
        pytest.skip("this process cannot start a scope of its own")

    done = subprocess.run(
        launch.argv, capture_output=True, text=True, timeout=120, check=False
    )

    facts: dict[str, object] = {}
    try:
        assert done.returncode == 0, f"{done.returncode}: {done.stdout}{done.stderr}"
        facts = json.loads(out.read_text(encoding="utf-8"))
        assert facts["unit"] == launch.unit
        assert facts["marker"] == launch.unit
        assert facts["nested_returncode"] == 0
        assert facts["nested"] == {"declined": True}
        assert facts["terminated"] is not None
        assert facts["sleeper"] in facts["terminated"]  # type: ignore[operator]
    finally:
        sleeper = facts.get("sleeper")
        # Only signal the PID while it is still in our throwaway scope.
        if isinstance(sleeper, int) and process_systemd_unit(sleeper) == launch.unit:
            os.kill(sleeper, signal.SIGKILL)
