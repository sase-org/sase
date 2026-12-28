"""Native service-manager verbs (systemd user units and launchd)."""

from __future__ import annotations

import getpass
import os
import shutil
from collections.abc import Mapping
from typing import Literal

from sase.service.platform_models import (
    LEGACY_LAUNCHD_LABELS,
    LEGACY_SYSTEMD_UNITS,
    CommandResult,
    CommandRunner,
    NativeServiceDefinition,
)
from sase.service.platform_runner import LifecycleDeadline, require_ok

_DARWIN_USER_DISABLED_MARKERS = (
    "disabled = 1",
    "disabled = true",
    "state = disabled",
    "is disabled",
    "disabled by the user",
    "gui-disabled",
)

# Exits our own command runner reports when launchctl never answered: timed out,
# blocked under pytest, or could not be run.
_RUNNER_FAILURE_EXITS = frozenset({124, 125, 127})
_LAUNCHD_NOT_FOUND_EXIT = 113
_LAUNCHD_NOT_FOUND_MARKER = "could not find service"
_LAUNCHD_POLL_SECONDS = 0.1
_LAUNCHD_BOOTSTRAP_RETRY_SECONDS = 5.0

_LaunchdJobState = Literal["absent", "stopping", "loaded"]


def linux_unit_enabled(
    unit: str, runner: CommandRunner, *, persistent: bool = False
) -> bool:
    result = runner(["systemctl", "--user", "is-enabled", unit])
    states = {"enabled"} if persistent else {"enabled", "linked"}
    return result.returncode == 0 and result.stdout.strip() in states


def linux_unit_active(unit: str, runner: CommandRunner) -> bool:
    result = runner(["systemctl", "--user", "is-active", unit])
    return result.returncode == 0 and result.stdout.strip() == "active"


def linux_linger_enabled(runner: CommandRunner) -> bool | None:
    result = runner(
        ["loginctl", "show-user", getpass.getuser(), "-p", "Linger", "--value"]
    )
    if result.returncode != 0:
        return None
    value = result.stdout.strip().casefold()
    if value in {"yes", "true", "1"}:
        return True
    if value in {"no", "false", "0"}:
        return False
    return None


def linux_legacy_owners(runner: CommandRunner) -> tuple[str, ...]:
    found: list[str] = []
    for unit in LEGACY_SYSTEMD_UNITS:
        if linux_unit_enabled(unit, runner) or linux_unit_active(unit, runner):
            found.append(unit)
    return tuple(found)


def linux_reload(runner: CommandRunner) -> None:
    require_ok(
        runner(["systemctl", "--user", "daemon-reload"]), "systemctl daemon-reload"
    )


def linux_enable_start(
    definition: NativeServiceDefinition,
    runner: CommandRunner,
    *,
    enable: bool = True,
    start: bool = True,
) -> None:
    if enable:
        require_ok(
            runner(["systemctl", "--user", "enable", definition.unit_name]),
            f"systemctl enable {definition.unit_name}",
        )
    if start:
        require_ok(
            runner(["systemctl", "--user", "start", definition.unit_name]),
            f"systemctl start {definition.unit_name}",
        )


def linux_disable_stop(
    definition: NativeServiceDefinition, runner: CommandRunner
) -> None:
    runner(["systemctl", "--user", "stop", definition.unit_name])
    runner(["systemctl", "--user", "disable", definition.unit_name])


def retire_linux_legacy(runner: CommandRunner) -> None:
    for unit in LEGACY_SYSTEMD_UNITS:
        runner(["systemctl", "--user", "disable", "--now", unit])


def darwin_unit_active(label: str, runner: CommandRunner) -> tuple[bool, bool]:
    result = runner(["launchctl", "print", _darwin_service_target(label)])
    if result.returncode == 0:
        return True, False
    output = f"{result.stdout}\n{result.stderr}"
    return False, _darwin_output_user_disabled(output)


def _darwin_output_user_disabled(output: str) -> bool:
    lowered = output.casefold()
    return any(marker in lowered for marker in _DARWIN_USER_DISABLED_MARKERS)


def darwin_legacy_owners(runner: CommandRunner) -> tuple[str, ...]:
    return tuple(
        label for label in LEGACY_LAUNCHD_LABELS if darwin_unit_active(label, runner)[0]
    )


class _LaunchdJob:
    """``launchctl`` access to one job within one lifecycle deadline."""

    def __init__(
        self, label: str, runner: CommandRunner, deadline: LifecycleDeadline
    ) -> None:
        self.label = label
        self.target = _darwin_service_target(label)
        self.deadline = deadline
        self._runner = runner

    def call(self, verb: str, *args: str) -> CommandResult:
        """Run one command, raising when launchctl itself never answered."""
        if self.deadline.expired:
            raise RuntimeError(
                f"launchctl {verb} {self.label} was not run: "
                f"the {self.deadline.timeout:g}s time limit ran out"
            )
        result = self._runner(["launchctl", verb, *args])
        if result.returncode in _RUNNER_FAILURE_EXITS:
            self.require_ok(result, verb)
        return result

    def require_ok(self, result: CommandResult, verb: str) -> None:
        require_ok(result, f"launchctl {verb} {self.label}")

    def state(self) -> _LaunchdJobState:
        """Return the job's state, raising when launchd's answer is unclear."""
        result = self.call("print", self.target)
        if result.returncode == 0:
            # Only "SIGTERMed" has been observed. A stopping job this misses
            # reads as loaded.
            stopping = _darwin_job_state_text(result.stdout).startswith("SIG")
            return "stopping" if stopping else "loaded"
        output = f"{result.stdout}\n{result.stderr}".casefold()
        if (
            result.returncode != _LAUNCHD_NOT_FOUND_EXIT
            and _LAUNCHD_NOT_FOUND_MARKER not in output
        ):
            self.require_ok(result, "print")
        return "absent"

    def wait_until_absent(self) -> None:
        while self.state() != "absent":
            self.deadline.pause(_LAUNCHD_POLL_SECONDS)
            if self.deadline.expired:
                raise RuntimeError(
                    f"launchd did not finish stopping {self.label} "
                    f"within {self.deadline.timeout:g}s"
                )


def _darwin_job_state_text(output: str) -> str:
    """Return the job's own ``state`` from ``launchctl print`` output.

    Nested blocks, such as the job's coalitions, carry ``state`` lines too.
    """
    depth = 0
    for raw in output.splitlines():
        line = raw.strip()
        if line.endswith("{"):
            depth += 1
        elif line == "}":
            depth -= 1
        elif depth == 1 and line.startswith("state = "):
            return line.removeprefix("state = ")
    return ""


def darwin_bootstrap(
    definition: NativeServiceDefinition,
    runner: CommandRunner,
    deadline: LifecycleDeadline,
) -> None:
    """Make sure the job is loaded and started, whatever state it is in."""
    job = _LaunchdJob(definition.label, runner, deadline)
    retry_limit: LifecycleDeadline | None = None
    state = job.state()
    while state != "loaded":
        if state == "stopping":
            # kickstart would exit 0 here, yet the job would never come back.
            job.wait_until_absent()
        result = job.call(
            "bootstrap", _darwin_gui_domain(), str(definition.definition_path)
        )
        if result.returncode == 0:
            return
        if deadline.expired:
            job.require_ok(result, "bootstrap")
        if retry_limit is None:
            retry_limit = LifecycleDeadline(_LAUNCHD_BOOTSTRAP_RETRY_SECONDS)
        # launchd answers "5: Input/output error" for a loaded job, a stopping
        # job, and a passing failure alike, so only a new look tells them apart.
        state = job.state()
        if state == "absent":
            deadline.pause(_LAUNCHD_POLL_SECONDS)
            if retry_limit.expired or deadline.expired:
                job.require_ok(result, "bootstrap")
    job.require_ok(job.call("kickstart", job.target), "kickstart")


def darwin_bootout(
    definition: NativeServiceDefinition,
    runner: CommandRunner,
    deadline: LifecycleDeadline,
) -> None:
    """Stop the job and return only once launchd confirms it is gone.

    ``bootout`` merely asks for the stop, and launchd refuses to bootstrap the
    label again until the old job has exited.
    """
    job = _LaunchdJob(definition.label, runner, deadline)
    result = job.call("bootout", job.target)
    if result.returncode != 0:
        state = job.state()
        if state == "absent":
            return
        if state == "loaded":
            job.require_ok(result, "bootout")
    job.wait_until_absent()


def retire_darwin_legacy(runner: CommandRunner) -> None:
    for label in LEGACY_LAUNCHD_LABELS:
        runner(["launchctl", "bootout", _darwin_service_target(label)])


def _darwin_gui_domain() -> str:
    return f"gui/{os.getuid()}"


def _darwin_service_target(label: str) -> str:
    return f"{_darwin_gui_domain()}/{label}"


def resolve_command(command: str, env: Mapping[str, str]) -> str | None:
    expanded = os.path.expanduser(command)
    resolved = shutil.which(expanded, path=env.get("PATH"))
    if resolved:
        return resolved
    if os.sep in expanded and os.access(expanded, os.X_OK):
        return expanded
    return None
