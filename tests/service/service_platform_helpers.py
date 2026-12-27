"""Shared fakes and home-directory stubs for service-platform tests."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from types import SimpleNamespace

import pytest

from sase.service.platform import CommandResult


def _exe(tmp_path: Path) -> Path:
    path = tmp_path / "bin" / "sase"
    path.parent.mkdir(exist_ok=True)
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(0o755)
    return path


class _Runner:
    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, argv: Sequence[str]) -> CommandResult:
        command = tuple(argv)
        self.calls.append(command)
        if command[:3] == ("systemctl", "--user", "is-enabled"):
            return CommandResult(1, "disabled\n")
        if command[:3] == ("systemctl", "--user", "is-active"):
            return CommandResult(3, "inactive\n")
        if command[0] == "loginctl":
            return CommandResult(0, "no\n")
        return CommandResult(0, "")


class _LinuxManager:
    def __init__(
        self,
        *,
        enabled: Sequence[str] = (),
        active: Sequence[str] = (),
        linger: str = "no",
    ) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.enabled = set(enabled)
        self.active = set(active)
        self.linger = linger

    def __call__(self, argv: Sequence[str]) -> CommandResult:
        command = tuple(argv)
        self.calls.append(command)
        if command[:3] == ("systemctl", "--user", "is-enabled"):
            unit = command[3]
            if unit in self.enabled:
                return CommandResult(0, "enabled\n")
            return CommandResult(1, "disabled\n")
        if command[:3] == ("systemctl", "--user", "is-active"):
            unit = command[3]
            if unit in self.active:
                return CommandResult(0, "active\n")
            return CommandResult(3, "inactive\n")
        if command[0] == "loginctl" and "enable-linger" in command:
            raise AssertionError(f"privileged linger command must not run: {command}")
        if command[0] == "loginctl":
            return CommandResult(0, f"{self.linger}\n")
        if command[:3] == ("systemctl", "--user", "enable"):
            self.enabled.add(command[3])
        if command[:3] == ("systemctl", "--user", "start"):
            self.active.add(command[3])
        if command[:3] == ("systemctl", "--user", "disable"):
            unit = command[-1]
            self.enabled.discard(unit)
            if "--now" in command:
                self.active.discard(unit)
        if command[:3] == ("systemctl", "--user", "stop"):
            self.active.discard(command[3])
        return CommandResult(0, "")


class _Clock:
    """Controlled replacement for the lifecycle deadline's clock and sleep."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class _DarwinManager:
    """launchd as measured on macOS 26.5.

    ``bootout`` only asks for the stop. With ``stop_prints`` the job then stays
    in launchd, reporting ``stopping_state``, for that many ``print`` calls and
    is gone once the next one says so. ``replies`` scripts results per verb,
    used up before the simulated behavior applies.
    """

    def __init__(
        self,
        *,
        active: Sequence[str] = (),
        idle: Sequence[str] = (),
        stopping: Sequence[str] = (),
        user_disabled: Sequence[str] = (),
        stop_prints: int = 0,
        stopping_state: str | None = "SIGTERMed",
        replies: Mapping[str, Iterable[CommandResult]] | None = None,
    ) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.active = set(active)
        self.idle = set(idle)
        self.stopping = dict.fromkeys(stopping, stop_prints)
        self.user_disabled = set(user_disabled)
        self.stop_prints = stop_prints
        self.stopping_state = stopping_state
        self._replies = {
            verb: iter(results) for verb, results in (replies or {}).items()
        }

    @property
    def verbs(self) -> list[str]:
        return [call[1] for call in self.calls]

    def __call__(self, argv: Sequence[str]) -> CommandResult:
        command = tuple(argv)
        self.calls.append(command)
        assert command[0] == "launchctl", command
        verb = command[1]
        scripted = next(self._replies.get(verb, iter(())), None)
        if scripted is not None:
            return scripted
        if verb == "bootstrap":
            return self._bootstrap(Path(command[3]))
        label = command[2].rsplit("/", 1)[-1]
        if verb == "print":
            return self._print(label)
        if verb == "bootout":
            return self._bootout(label)
        if verb == "kickstart":
            return self._kickstart(label)
        raise AssertionError(f"unexpected launchctl command: {command}")

    def _print(self, label: str) -> CommandResult:
        if label in self.user_disabled:
            return CommandResult(1, stderr="SMAppService: service is disabled\n")
        if label in self.stopping:
            if self.stopping[label] > 0:
                self.stopping[label] -= 1
                return _launchctl_print(label, self.stopping_state)
            del self.stopping[label]
        if label in self.active:
            return _launchctl_print(label, "running")
        if label in self.idle:
            return _launchctl_print(label, "not running")
        return self._not_found(label)

    def _bootstrap(self, plist: Path) -> CommandResult:
        assert plist.exists()
        label = plist.stem
        if label in self.user_disabled:
            raise AssertionError(f"must not bootstrap user-disabled {label}")
        if label in self.active | self.idle or label in self.stopping:
            return BOOTSTRAP_IO_ERROR
        self.active.add(label)
        return CommandResult(0)

    def _bootout(self, label: str) -> CommandResult:
        if label not in self.active | self.idle:
            return CommandResult(3, stderr="Boot-out failed: 3: No such process\n")
        self.active.discard(label)
        self.idle.discard(label)
        if self.stop_prints:
            self.stopping[label] = self.stop_prints
        return CommandResult(0)

    def _kickstart(self, label: str) -> CommandResult:
        if label in self.stopping:
            # A false success: the job still goes away and never comes back.
            return CommandResult(0)
        if label not in self.active | self.idle:
            return self._not_found(label)
        self.idle.discard(label)
        self.active.add(label)
        return CommandResult(0)

    @staticmethod
    def _not_found(label: str) -> CommandResult:
        return CommandResult(
            113,
            stderr=(
                "Bad request.\n"
                f'Could not find service "{label}" in domain for user gui: 501\n'
            ),
        )


BOOTSTRAP_IO_ERROR = CommandResult(
    5, stderr="Bootstrap failed: 5: Input/output error\n"
)


def _launchctl_print(label: str, state: str | None) -> CommandResult:
    lines = [f"gui/501/{label} = {{", "\tactive count = 1", "\ttype = LaunchAgent"]
    if state is not None:
        lines.append(f"\tstate = {state}")
    lines += [
        "",
        "\tresource coalition = {",
        "\t\ttype = resource",
        "\t\tstate = active",
        "\t}",
        "}",
    ]
    return CommandResult(0, stdout="\n".join(lines) + "\n")


def _linux_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    sase_home = tmp_path / ".sase"
    monkeypatch.setenv("SASE_HOME", str(sase_home))
    monkeypatch.setattr("sase.service.platform.platform.system", lambda: "Linux")
    monkeypatch.setattr("sase.service.platform._readiness_warnings", lambda _env: ())
    return sase_home


def _darwin_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    sase_home = tmp_path / ".sase"
    monkeypatch.setenv("SASE_HOME", str(sase_home))
    monkeypatch.setattr("sase.service.platform.platform.system", lambda: "Darwin")
    monkeypatch.setattr("sase.service.platform._readiness_warnings", lambda _env: ())
    return sase_home


def _stub_non_ssh_readiness(monkeypatch: pytest.MonkeyPatch) -> None:
    # Readiness compares the interactive shell's managed-tmp root against the
    # captured one, so an ambient SASE_TMPDIR/SASE_HOME (every agent shell has
    # one) would otherwise leak a genuine mismatch warning into these tests.
    monkeypatch.delenv("SASE_TMPDIR", raising=False)
    monkeypatch.delenv("SASE_HOME", raising=False)
    monkeypatch.setattr(
        "sase.service.platform.collect_agent_cli_statuses", lambda **_k: ()
    )
    monkeypatch.setattr(
        "sase.integrations.mobile_gateway.load_mobile_gateway_config",
        lambda: SimpleNamespace(command=()),
    )
