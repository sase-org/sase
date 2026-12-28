"""Read-only prerequisites for a planned restart on this machine."""

from __future__ import annotations

import os
import shlex
from pathlib import Path

from sase.agent.identity import agent_marker_present
from sase.reboot.errors import RebootStoreError
from sase.reboot.preview_models import Preflight
from sase.reboot.state import RebootState
from sase.reboot.store import RebootStore
from sase.service.platform_definition import build_native_definition
from sase.service.platform_managers import linux_linger_enabled, linux_unit_enabled
from sase.service.platform_runner import LifecycleDeadline, default_runner
from sase.service.platform_units import platform_kind, render_systemd_unit


def check_restart(store: RebootStore, *, restart_id: str | None = None) -> Preflight:
    """Check before starting, or recheck the caller's exact active restart.

    A first-ever boot exists only in memory here. A different boot from the
    last one on file needs the recovery job before another planned restart.
    """
    if agent_marker_present():
        return Preflight(
            store.host,
            None,
            (
                "Agents and monitors cannot restart this machine. Ask the user through /sase_gate.",
            ),
        )
    if platform_kind() != "linux":
        return Preflight(
            store.host, None, ("Run the planned restart on a Linux machine.",)
        )
    try:
        boot = store.current_boot()
    except (RebootStoreError, OSError, ValueError, OverflowError):
        return Preflight(
            store.host,
            None,
            ("Cannot identify the running boot. Check access to /proc and try again.",),
        )
    try:
        state = store.read() or RebootState(host=store.host, boots=(boot,))
        active = state.record if state.has_active_restart else None
    except (RebootStoreError, OSError, ValueError, KeyError, TypeError):
        return Preflight(
            store.host,
            None,
            (
                "Cannot read this machine's restart record. Check sase reboot status and repair the record.",
            ),
        )

    problems = []
    if state.boot.boot_id != boot.boot_id or state.unhandled_boot_ids:
        problems.append(
            "Wait for boot recovery to finish and check sase reboot status."
        )
    if restart_id is not None:
        if (
            not active
            or active["restart_id"] != restart_id
            or active["kind"] != "planned"
        ):
            problems.append("The planned restart changed. Check sase reboot status.")
    elif active:
        problems.append("A restart is already active. Check sase reboot status.")
    try:
        problems.extend(_service_problems())
    except (OSError, KeyError, RuntimeError, ValueError):
        problems.append(
            "Cannot verify boot startup. Check sase service init --check and loginctl."
        )
    return Preflight(
        store.host,
        state if state.boot.boot_id == boot.boot_id else None,
        tuple(problems),
    )


def _service_problems() -> list[str]:
    # Build the home-scoped name and content even for a non-default SASE_HOME.
    # A detached host or a unit pointing at a different home cannot recover it.
    # Do not ask a workspace provider to guess which executable was installed.
    unit, _, _ = build_native_definition(force=True, executable_resolver=lambda: None)
    install = "sase service init" + (" --force" if unit.alternate_home else "")
    try:
        content = unit.definition_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return [f"No service unit is installed for this SASE home. Run {install}."]
    command = next(
        (
            line.removeprefix("ExecStart=")
            for line in content.splitlines()
            if line.startswith("ExecStart=")
        ),
        "",
    )
    argv = shlex.split(command)
    executable = Path(argv[0]) if argv else Path()
    expected = render_systemd_unit(
        executable,
        unit_identity=unit.unit_name,
        env_path=unit.env_path,
        alternate_home=unit.sase_home if unit.alternate_home else None,
    )
    if (
        content != expected
        or not executable.is_absolute()
        or not executable.is_file()
        or not os.access(executable, os.X_OK)
    ):
        return [
            f"The service unit or its executable is out of date. Check {install} --check."
        ]

    probe = LifecycleDeadline(4.0).limit(default_runner, command_timeout=2.0)
    problems = []
    if not linux_unit_enabled(unit.unit_name, probe, persistent=True):
        problems.append(
            f"Cannot confirm persistent startup. Run systemctl --user enable {unit.unit_name}."
        )
    if linux_linger_enabled(probe) is not True:
        problems.append(
            "Cannot confirm user lingering. Enable it with loginctl enable-linger so recovery starts before login."
        )
    return problems
