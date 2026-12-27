"""Darwin launchd service-platform tests.

Darwin host smoke checklist (the mac host is often offline; do not add a docs
page for this). On a real macOS machine:

- ``sase service init --check`` / ``--diff`` / ``--yes``
- ``launchctl print gui/$UID/sh.sase.service``
- a user-disabled Login Item stays disabled across a second ``--yes``
- ``sase service start`` does not fall back to detached while the plist exists
- ``sase service restart`` brings the host back with a new pid
"""

from __future__ import annotations

import plistlib
from collections.abc import Sequence
from itertools import repeat
from pathlib import Path
from typing import Literal

import pytest

from sase.service.platform import (
    apply_service_init,
    apply_service_uninstall,
    build_native_definition,
    control_installed_service,
    service_init_plan,
)
from sase.service.platform_models import SERVICE_HOST_LIFECYCLE_TIMEOUT_SECONDS
from sase.service.platform_runner import CommandResult
from tests.service.service_platform_helpers import (
    BOOTSTRAP_IO_ERROR,
    _Clock,
    _DarwinManager,
    _darwin_home,
    _exe,
)

LABEL = "sh.sase.service"
NEVER_STOPS = 10**6


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    """Keep every launchd wait off the real clock."""
    fake = _Clock()
    monkeypatch.setattr("sase.service.platform_runner.monotonic", fake.monotonic)
    monkeypatch.setattr("sase.service.platform_runner.sleep", fake.sleep)
    return fake


def _install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Install the LaunchAgent plist and return its path."""
    _darwin_home(tmp_path, monkeypatch)
    installed = apply_service_init(
        runner=_DarwinManager(),
        environ={"PATH": "/bin"},
        executable_resolver=lambda: str(_exe(tmp_path)),
    )
    assert installed.ok is True and installed.plan is not None
    return installed.plan.definition.definition_path


class TestDarwinPlatform:
    """Darwin host smoke checklist (mac is often offline; keep this in tests).

    - init ``--check`` / ``--diff`` / ``--yes``
    - ``launchctl print gui/$UID/sh.sase.service``
    - user-disabled Login Item stays disabled across a second ``--yes``
    - ``sase service start`` does not fall back to detached while the plist exists
    - ``sase service restart`` brings the host back with a new pid
    """

    def test_darwin_render_inspect_apply_and_legacy_order(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _darwin_home(tmp_path, monkeypatch)
        runner = _DarwinManager(active=("sh.sase.gateway",))
        exe = _exe(tmp_path)
        plan = service_init_plan(
            runner=runner,
            environ={"PATH": "/bin"},
            executable_resolver=lambda: str(exe),
        )
        payload = plistlib.loads(plan.definition.content.encode("utf-8"))
        assert payload["RunAtLoad"] is True
        assert payload["KeepAlive"] == {"SuccessfulExit": False}
        assert payload["AbandonProcessGroup"] is True
        assert payload["ThrottleInterval"] == 10
        assert type(payload["ExitTimeOut"]) is int
        assert payload["ExitTimeOut"] == 90
        assert payload["ExitTimeOut"] < SERVICE_HOST_LIFECYCLE_TIMEOUT_SECONDS
        assert payload["ProgramArguments"] == [str(exe), "service", "run"]
        assert payload["StandardOutPath"].endswith("host.stdout.log")
        assert payload["StandardErrorPath"].endswith("host.stderr.log")
        env = payload["EnvironmentVariables"]
        assert set(env) <= {"SASE_SERVICE_ENV", "SASE_SERVICE_UNIT", "SASE_HOME"}
        assert env["SASE_SERVICE_UNIT"] == "sh.sase.service"
        assert plan.inspection is not None
        assert plan.inspection.legacy_owners == ("sh.sase.gateway",)
        result = apply_service_init(
            runner=runner,
            environ={"PATH": "/bin"},
            executable_resolver=lambda: str(exe),
        )
        assert result.ok is True
        assert plan.definition.definition_path.exists()
        bootout = [
            i
            for i, call in enumerate(runner.calls)
            if call[:2] == ("launchctl", "bootout")
            and call[2].endswith("sh.sase.gateway")
        ]
        bootstrap = [
            i
            for i, call in enumerate(runner.calls)
            if call[:2] == ("launchctl", "bootstrap")
        ]
        assert bootout
        assert bootstrap
        assert bootout[0] < bootstrap[0]
        print_calls = [
            call for call in runner.calls if call[:2] == ("launchctl", "print")
        ]
        assert any(call[2].endswith("sh.sase.service") for call in print_calls)

    def test_darwin_user_disabled_skips_bootstrap(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _darwin_home(tmp_path, monkeypatch)
        runner = _DarwinManager(user_disabled=("sh.sase.service",))
        plan = service_init_plan(
            runner=runner,
            environ={"PATH": "/bin"},
            executable_resolver=lambda: str(_exe(tmp_path)),
        )
        assert plan.inspection is not None
        assert plan.inspection.user_disabled is True
        assert plan.inspection.active is False
        assert not any(action.startswith("start ") for action in plan.actions)
        first = apply_service_init(
            runner=runner,
            environ={"PATH": "/bin"},
            executable_resolver=lambda: str(_exe(tmp_path)),
        )
        second = apply_service_init(
            runner=runner,
            environ={"PATH": "/bin"},
            executable_resolver=lambda: str(_exe(tmp_path)),
        )
        assert first.ok is True
        assert second.ok is True
        assert first.plan is not None
        assert first.plan.definition.definition_path.exists()
        assert all(call[:2] != ("launchctl", "bootstrap") for call in runner.calls)

    def test_darwin_print_failure_without_disabled_marker_is_not_user_disabled(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _darwin_home(tmp_path, monkeypatch)
        runner = _DarwinManager()
        plan = service_init_plan(
            runner=runner,
            environ={"PATH": "/bin"},
            executable_resolver=lambda: str(_exe(tmp_path)),
        )
        assert plan.inspection is not None
        assert plan.inspection.active is False
        assert plan.inspection.user_disabled is False

    def test_darwin_second_apply_skips_bootstrap_when_active(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _darwin_home(tmp_path, monkeypatch)
        runner = _DarwinManager()

        def resolve() -> str:
            return str(_exe(tmp_path))

        first = apply_service_init(
            runner=runner,
            environ={"PATH": "/bin"},
            executable_resolver=resolve,
        )
        bootstrap_count = sum(
            1 for call in runner.calls if call[:2] == ("launchctl", "bootstrap")
        )
        second = apply_service_init(
            runner=runner,
            environ={"PATH": "/bin"},
            executable_resolver=resolve,
        )
        assert first.ok is True
        assert second.ok is True
        assert (
            sum(1 for call in runner.calls if call[:2] == ("launchctl", "bootstrap"))
            == bootstrap_count
        )

    def test_darwin_uninstall_and_start_use_native_manager(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _darwin_home(tmp_path, monkeypatch)
        runner = _DarwinManager()

        def resolve() -> str:
            return str(_exe(tmp_path))

        installed = apply_service_init(
            runner=runner,
            environ={"PATH": "/bin"},
            executable_resolver=resolve,
        )
        assert installed.plan is not None
        plist = installed.plan.definition.definition_path
        assert plist.exists()
        runner.calls.clear()
        start = control_installed_service("start", runner=runner)
        assert start is not None
        assert start.ok is True
        assert runner.verbs == ["print", "kickstart"]
        removed = apply_service_uninstall(runner=runner)
        assert removed.ok is True
        assert not plist.exists()

    def test_darwin_lifecycle_uses_budget_timeout_without_injected_runner(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install(tmp_path, monkeypatch)
        launchd = _DarwinManager(active=(LABEL,), stop_prints=30)
        timeouts: list[tuple[str, float]] = []

        def _fake_default_runner(
            argv: Sequence[str], *, timeout: float = 10.0
        ) -> CommandResult:
            timeouts.append((argv[1], timeout))
            return launchd(argv)

        monkeypatch.setattr(
            "sase.service.platform_definition.default_runner",
            _fake_default_runner,
        )
        result = control_installed_service("restart")
        assert result is not None and result.ok is True
        assert timeouts[0] == ("bootout", SERVICE_HOST_LIFECYCLE_TIMEOUT_SECONDS)
        # The 3s stop comes out of the one budget the bootstrap shares.
        verb, left = timeouts[-1]
        assert verb == "bootstrap"
        assert left == pytest.approx(SERVICE_HOST_LIFECYCLE_TIMEOUT_SECONDS - 3.0)

    def test_darwin_uninstall_keeps_short_command_timeouts_within_the_limit(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        clock: _Clock,
    ) -> None:
        plist = _install(tmp_path, monkeypatch)
        launchd = _DarwinManager(active=(LABEL,), stop_prints=NEVER_STOPS)
        timeouts: list[float] = []

        def _fake_default_runner(
            argv: Sequence[str], *, timeout: float = 10.0
        ) -> CommandResult:
            timeouts.append(timeout)
            return launchd(argv)

        for module in ("platform", "platform_definition"):
            monkeypatch.setattr(
                f"sase.service.{module}.default_runner", _fake_default_runner
            )
        started = clock.now
        result = apply_service_uninstall()
        assert result.ok is False
        assert "within 120s" in result.message
        assert plist.exists()
        assert max(timeouts) == 10.0
        assert 0 < timeouts[-1] < 1.0
        assert clock.now - started == pytest.approx(
            SERVICE_HOST_LIFECYCLE_TIMEOUT_SECONDS
        )

    def test_darwin_non_default_home_suffixes_label(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("HOME", str(tmp_path / "user"))
        monkeypatch.setenv("SASE_HOME", str(tmp_path / "alt-home"))
        monkeypatch.setattr("sase.service.platform.platform.system", lambda: "Darwin")
        forced, blockers, _stable = build_native_definition(
            force=True,
            executable_resolver=lambda: str(_exe(tmp_path)),
        )
        refused, refused_blockers, _stable = build_native_definition(
            force=False,
            executable_resolver=lambda: str(_exe(tmp_path)),
        )
        assert blockers == ()
        assert refused_blockers
        assert forced.label.startswith("sh.sase.service.")
        assert forced.label == refused.label
        assert forced.definition_path.name == f"{forced.label}.plist"
        env = plistlib.loads(forced.content.encode("utf-8"))["EnvironmentVariables"]
        assert env["SASE_HOME"] == str((tmp_path / "alt-home").resolve())
        assert "SASE_SERVICE_ENV" in env


class TestDarwinStopAndRestart:
    """``bootout`` only asks for the stop, so callers must wait it out."""

    def test_restart_waits_for_a_slow_stop(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install(tmp_path, monkeypatch)
        launchd = _DarwinManager(active=(LABEL,), stop_prints=3)
        result = control_installed_service("restart", runner=launchd)
        assert result is not None
        assert result.ok is True, result.message
        assert launchd.active == {LABEL}
        # The fake refuses a bootstrap until a print has confirmed absence.
        assert launchd.verbs.count("bootstrap") == 1
        assert launchd.verbs[-1] == "bootstrap"

    def test_stop_waits_for_removal_without_a_state_line(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install(tmp_path, monkeypatch)
        launchd = _DarwinManager(active=(LABEL,), stop_prints=3, stopping_state=None)
        result = control_installed_service("stop", runner=launchd)
        assert result is not None and result.ok is True
        assert launchd.verbs == ["bootout", *["print"] * 4]
        assert launchd.stopping == {}

    def test_stop_succeeds_when_already_absent(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install(tmp_path, monkeypatch)
        launchd = _DarwinManager()
        result = control_installed_service("stop", runner=launchd)
        assert result is not None and result.ok is True
        assert launchd.verbs == ["bootout", "print"]

    def test_failed_bootout_of_a_running_job_surfaces_at_once(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: _Clock
    ) -> None:
        _install(tmp_path, monkeypatch)
        refused = CommandResult(1, stderr="Boot-out failed: 1: Operation not permitted")
        launchd = _DarwinManager(active=(LABEL,), replies={"bootout": [refused]})
        result = control_installed_service("restart", runner=launchd)
        assert result is not None and result.ok is False
        assert "Operation not permitted" in result.message
        assert launchd.verbs == ["bootout", "print"]
        assert clock.sleeps == []

    def test_failed_bootout_of_a_stopping_job_waits(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install(tmp_path, monkeypatch)
        launchd = _DarwinManager(stopping=(LABEL,), stop_prints=3)
        result = control_installed_service("stop", runner=launchd)
        assert result is not None and result.ok is True
        assert launchd.stopping == {}

    @pytest.mark.parametrize("action", ["restart", "uninstall"])
    def test_unclear_print_does_not_count_as_stopped(
        self, action: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        plist = _install(tmp_path, monkeypatch)
        launchd = _DarwinManager(active=(LABEL,))

        def runner(argv: Sequence[str]) -> CommandResult:
            result = launchd(argv)
            if argv[1] == "print" and "bootout" in launchd.verbs:
                return CommandResult(1, stderr="Could not contact launchd")
            return result

        result = (
            apply_service_uninstall(runner=runner)
            if action == "uninstall"
            else control_installed_service("restart", runner=runner)
        )
        assert result is not None and result.ok is False
        assert "Could not contact launchd" in result.message
        assert "bootstrap" not in launchd.verbs
        assert plist.exists()

    def test_restart_gives_up_on_a_job_that_never_stops(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: _Clock
    ) -> None:
        _install(tmp_path, monkeypatch)
        launchd = _DarwinManager(active=(LABEL,), stop_prints=NEVER_STOPS)
        started = clock.now
        result = control_installed_service("restart", runner=launchd)
        assert result is not None and result.ok is False
        assert result.message == (
            "launchd did not finish stopping sh.sase.service within 120s"
        )
        assert "bootstrap" not in launchd.verbs
        assert clock.now - started == pytest.approx(
            SERVICE_HOST_LIFECYCLE_TIMEOUT_SECONDS
        )


class TestDarwinStart:
    """``start`` reaches a running host from any launchd state."""

    @pytest.mark.parametrize("state", ["active", "idle"])
    def test_start_kickstarts_a_loaded_job(
        self, state: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install(tmp_path, monkeypatch)
        launchd = (
            _DarwinManager(active=(LABEL,))
            if state == "active"
            else _DarwinManager(idle=(LABEL,))
        )
        result = control_installed_service("start", runner=launchd)
        assert result is not None and result.ok is True
        assert launchd.verbs == ["print", "kickstart"]
        # No ``-k``, which would kill a running host.
        assert len(launchd.calls[-1]) == 3
        assert launchd.calls[-1][2].endswith(f"/{LABEL}")
        assert launchd.active == {LABEL}

    def test_start_reports_a_failed_kickstart(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install(tmp_path, monkeypatch)
        failed = CommandResult(1, stderr="Could not kickstart service")
        launchd = _DarwinManager(idle=(LABEL,), replies={"kickstart": [failed]})
        result = control_installed_service("start", runner=launchd)
        assert result is not None and result.ok is False
        assert "Could not kickstart service" in result.message

    def test_start_bootstraps_an_absent_job(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install(tmp_path, monkeypatch)
        launchd = _DarwinManager()
        result = control_installed_service("start", runner=launchd)
        assert result is not None and result.ok is True
        assert launchd.verbs == ["print", "bootstrap"]

    def test_start_waits_out_a_stopping_job(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install(tmp_path, monkeypatch)
        launchd = _DarwinManager(stopping=(LABEL,), stop_prints=3)
        result = control_installed_service("start", runner=launchd)
        assert result is not None and result.ok is True
        assert launchd.verbs == [*["print"] * 4, "bootstrap"]
        assert launchd.active == {LABEL}

    def test_start_retries_a_passing_bootstrap_failure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: _Clock
    ) -> None:
        _install(tmp_path, monkeypatch)
        launchd = _DarwinManager(replies={"bootstrap": [BOOTSTRAP_IO_ERROR] * 2})
        result = control_installed_service("start", runner=launchd)
        assert result is not None and result.ok is True
        assert launchd.verbs.count("bootstrap") == 3
        assert clock.sleeps == [0.1, 0.1]

    def test_start_reports_a_lasting_bootstrap_failure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: _Clock
    ) -> None:
        _install(tmp_path, monkeypatch)
        launchd = _DarwinManager(replies={"bootstrap": repeat(BOOTSTRAP_IO_ERROR)})
        started = clock.now
        result = control_installed_service("start", runner=launchd)
        assert result is not None and result.ok is False
        assert result.message == (
            "launchctl bootstrap sh.sase.service failed: "
            "Bootstrap failed: 5: Input/output error"
        )
        assert clock.now - started == pytest.approx(5.0, abs=0.11)

    @pytest.mark.parametrize("found", ["loaded", "stopping"])
    def test_start_follows_the_state_found_after_a_failed_bootstrap(
        self, found: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install(tmp_path, monkeypatch)
        launchd = _DarwinManager()

        def runner(argv: Sequence[str]) -> CommandResult:
            if argv[1] == "bootstrap" and "bootstrap" not in launchd.verbs:
                # Something else changed the job after our first look.
                if found == "loaded":
                    launchd.idle.add(LABEL)
                else:
                    launchd.stopping[LABEL] = 2
            return launchd(argv)

        result = control_installed_service("start", runner=runner)
        assert result is not None and result.ok is True
        assert launchd.active == {LABEL}
        if found == "loaded":
            assert launchd.verbs == ["print", "bootstrap", "print", "kickstart"]
        else:
            assert "kickstart" not in launchd.verbs
            assert launchd.verbs.count("bootstrap") == 2


@pytest.mark.parametrize("returncode", [124, 125, 127])
@pytest.mark.parametrize(
    ("verb", "action", "active"),
    [
        ("bootout", "restart", (LABEL,)),
        ("print", "start", ()),
        ("bootstrap", "start", ()),
        ("kickstart", "start", (LABEL,)),
    ],
)
def test_darwin_runner_failures_are_not_retried(
    verb: str,
    action: Literal["start", "restart"],
    active: tuple[str, ...],
    returncode: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    clock: _Clock,
) -> None:
    _install(tmp_path, monkeypatch)
    failure = CommandResult(returncode, stderr="launchctl never answered")
    launchd = _DarwinManager(active=active, replies={verb: [failure]})
    result = control_installed_service(action, runner=launchd)
    assert result is not None and result.ok is False
    assert result.message == (
        f"launchctl {verb} {LABEL} failed: launchctl never answered"
    )
    assert launchd.verbs[-1] == verb
    assert launchd.verbs.count(verb) == 1
    assert clock.sleeps == []
