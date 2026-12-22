"""``sase run`` adopts the guarded-exec lock handoff instead of leaking it.

A strand escalation launches ``sase run <prompt>`` through the real bootstrap,
which hands over an inheritable descriptor for the shared code-swap lock. The
detached runner outlives the launch by hours, so a descriptor it inherits would
stall every ``sase update`` on the host for that long.
"""

from __future__ import annotations

from collections.abc import Iterator
import json
import os
from pathlib import Path
import signal
import subprocess
import sys

import pytest

from sase.dev_update.code_swap_lock import (
    _ENV_CODE_SWAP_LOCK_FD,
    code_swap_lock_path,
    code_swap_readers_active,
    code_swap_writer_lock,
    guarded_exec_argv,
)

#: Stand-in agent runner: reports what it inherited, then stays alive.
_RUNNER = """\
import json
import os
from pathlib import Path
import sys
import time

report, lock_path, marker = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
lock_stat = os.stat(lock_path)
fd_dir = "/proc/self/fd" if os.path.isdir("/proc/self/fd") else "/dev/fd"
lock_fds = []
for name in os.listdir(fd_dir):
    try:
        fd_stat = os.fstat(int(name))
    except (OSError, ValueError):
        continue
    if (fd_stat.st_dev, fd_stat.st_ino) == (lock_stat.st_dev, lock_stat.st_ino):
        lock_fds.append(int(name))
partial = report.with_suffix(".partial")
partial.write_text(json.dumps({"lock_fds": lock_fds, "marker": os.environ.get(marker)}))
partial.replace(report)
time.sleep(120)
"""

#: The real ``sase run`` launch path; only the agent spawn is a stand-in. Like
#: sase-core's spawner, it lets inheritable descriptors through.
_LAUNCH = """\
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

from sase.dev_update.code_swap_lock import code_swap_readers_active
from sase.main.query_handler import _launch

runner, lock_path, marker, out = sys.argv[1:5]
out = Path(out)
handed_off = os.environ.get(marker)


def launch(_query, **_kwargs):
    report = out / "runner.json"
    proc = subprocess.Popen(
        [sys.executable, runner, str(report), lock_path, marker],
        close_fds=False,
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    (out / "launch.json").write_text(
        json.dumps(
            {
                "pid": proc.pid,
                "handed_off": handed_off,
                "holder": code_swap_readers_active(),
            }
        )
    )
    deadline = time.monotonic() + 30
    while not report.exists():
        if proc.poll() is not None or time.monotonic() >= deadline:
            raise SystemExit("stand-in runner never reported")
        time.sleep(0.01)
    if "fail" in sys.argv[5:]:
        raise RuntimeError("launch failed after the spawn")
    return [SimpleNamespace(pid=proc.pid)]


_launch.launch_agents_from_cwd = launch
_launch.launch_query("a prompt that must stay out of the holder record")
"""


@pytest.fixture
def launch_dir(tmp_path: Path) -> Iterator[Path]:
    (tmp_path / "runner.py").write_text(_RUNNER, encoding="utf-8")
    (tmp_path / "launch.py").write_text(_LAUNCH, encoding="utf-8")
    yield tmp_path
    launched = tmp_path / "launch.json"
    if launched.exists():
        try:
            os.kill(json.loads(launched.read_text())["pid"], signal.SIGKILL)
        except ProcessLookupError:
            pass


def _run_guarded_launch(
    launch_dir: Path, *extra: str
) -> tuple[subprocess.CompletedProcess[str], dict[str, object], dict[str, object]]:
    env = {key: value for key, value in os.environ.items() if key != "SASE_AGENT"}
    completed = subprocess.run(
        guarded_exec_argv(
            [
                sys.executable,
                str(launch_dir / "launch.py"),
                str(launch_dir / "runner.py"),
                str(code_swap_lock_path()),
                _ENV_CODE_SWAP_LOCK_FD,
                str(launch_dir),
                *extra,
            ]
        ),
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
        cwd=launch_dir,
    )
    launched = launch_dir / "launch.json"
    assert launched.exists(), completed.stdout + completed.stderr
    return (
        completed,
        json.loads(launched.read_text(encoding="utf-8")),
        json.loads((launch_dir / "runner.json").read_text(encoding="utf-8")),
    )


def _assert_runner_does_not_block_a_swap(
    launched: dict[str, object], runner: dict[str, object]
) -> None:
    pid = launched["pid"]
    assert isinstance(pid, int)
    # The bootstrap really handed a descriptor over, so the rest is meaningful.
    assert launched["handed_off"]
    assert runner == {"lock_fds": [], "marker": None}
    os.kill(pid, 0)
    assert code_swap_readers_active() is None
    with code_swap_writer_lock() as writer:
        assert writer.acquired is True
    os.kill(pid, 0)


def test_live_runner_from_guarded_sase_run_does_not_hold_the_lock(
    launch_dir: Path,
) -> None:
    completed, launched, runner = _run_guarded_launch(launch_dir)

    assert completed.returncode == 0, completed.stdout + completed.stderr
    _assert_runner_does_not_block_a_swap(launched, runner)
    # The launch itself was protected, and named without leaking its prompt.
    holder = str(launched["holder"])
    assert holder.startswith("sase run (pid ")
    assert "running `sase run`" in holder
    assert "a prompt" not in holder


def test_failed_guarded_sase_run_releases_the_lock(launch_dir: Path) -> None:
    completed, launched, runner = _run_guarded_launch(launch_dir, "fail")

    assert completed.returncode == 1, completed.stdout + completed.stderr
    assert "launch failed after the spawn" in completed.stderr
    _assert_runner_does_not_block_a_swap(launched, runner)
