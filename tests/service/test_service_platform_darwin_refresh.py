"""Starting the macOS host brings an older installed LaunchAgent up to date."""

from __future__ import annotations

import plistlib
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

from sase.service import platform_files
from sase.service.paths import service_env_path
from sase.service.platform import (
    apply_service_init,
    build_native_definition,
    control_installed_service,
)
from sase.service.platform_runner import CommandResult
from tests.service.service_platform_helpers import (
    _Clock,
    _DarwinManager,
    _darwin_home,
    _exe,
)

LABEL = "sh.sase.service"


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr("sase.service.platform_runner.monotonic", fake.monotonic)
    monkeypatch.setattr("sase.service.platform_runner.sleep", fake.sleep)
    return fake


@pytest.fixture
def plist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The plist that a current SASE installs."""
    _darwin_home(tmp_path, monkeypatch)
    installed = apply_service_init(
        runner=_DarwinManager(),
        environ={"PATH": "/bin"},
        executable_resolver=lambda: str(_exe(tmp_path)),
    )
    assert installed.plan is not None
    return installed.plan.definition.definition_path


def _rewrite(path: Path, change: Callable[[dict[str, Any]], object]) -> bytes:
    payload = plistlib.loads(path.read_bytes())
    change(payload)
    path.write_bytes(plistlib.dumps(payload))
    return path.read_bytes()


def _make_old(path: Path) -> bytes:
    """Turn *path* into one from before ``ExitTimeOut``, with additions."""

    def change(payload: dict[str, Any]) -> None:
        del payload["ExitTimeOut"]
        payload["Nice"] = 5
        payload["EnvironmentVariables"]["EXTRA"] = "kept"

    return _rewrite(path, change)


class _Watching:
    """launchd, noting what the plist held at each command."""

    def __init__(self, manager: _DarwinManager, plist: Path) -> None:
        self.manager = manager
        self.plist = plist
        self.seen: list[tuple[str, bytes]] = []

    def __call__(self, argv: Sequence[str]) -> CommandResult:
        self.seen.append((argv[1], self.plist.read_bytes()))
        return self.manager(argv)


def test_restart_updates_an_old_plist_once_the_job_is_gone(plist: Path) -> None:
    executable = plistlib.loads(plist.read_bytes())["ProgramArguments"]
    captured = service_env_path().read_bytes()
    old = _make_old(plist)
    launchd = _Watching(_DarwinManager(active=(LABEL,), stop_prints=3), plist)

    result = control_installed_service("restart", runner=launchd)

    assert result is not None and result.ok is True
    assert "could not refresh" not in result.message
    verbs = [verb for verb, _content in launchd.seen]
    # Four prints wait for the stop; the rest belong to the bootstrap.
    assert verbs[:5] == ["bootout", *["print"] * 4]
    assert all(content == old for _verb, content in launchd.seen[:5])
    verb, content = launchd.seen[-1]
    assert verb == "bootstrap"
    payload = plistlib.loads(content)
    assert payload["ExitTimeOut"] == 90
    assert payload["ProgramArguments"] == executable
    assert payload["Nice"] == 5
    assert payload["EnvironmentVariables"]["EXTRA"] == "kept"
    assert payload["EnvironmentVariables"]["SASE_SERVICE_UNIT"] == LABEL
    assert service_env_path().read_bytes() == captured


@pytest.mark.parametrize(
    ("active", "last"), [((LABEL,), "kickstart"), ((), "bootstrap")]
)
def test_start_updates_an_old_plist(
    active: tuple[str, ...], last: str, plist: Path
) -> None:
    _make_old(plist)
    launchd = _DarwinManager(active=active)

    result = control_installed_service("start", runner=launchd)

    assert result is not None and result.ok is True
    assert launchd.verbs == ["print", last]
    assert plistlib.loads(plist.read_bytes())["ExitTimeOut"] == 90


@pytest.mark.parametrize("formatting", [False, True])
def test_a_current_plist_is_not_written(
    formatting: bool, plist: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if formatting:
        payload = plistlib.loads(plist.read_bytes())
        plist.write_bytes(plistlib.dumps(payload, fmt=plistlib.FMT_BINARY))
    before = plist.read_bytes()

    def write(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("nothing to write")

    monkeypatch.setattr(platform_files, "write_text_atomic", write)
    result = control_installed_service("restart", runner=_DarwinManager())
    assert result is not None and result.ok is True
    assert "could not refresh" not in result.message
    assert plist.read_bytes() == before


def test_a_failed_bootout_writes_nothing(plist: Path) -> None:
    old = _make_old(plist)
    refused = CommandResult(1, stderr="Operation not permitted")
    launchd = _DarwinManager(active=(LABEL,), replies={"bootout": [refused]})

    result = control_installed_service("restart", runner=launchd)

    assert result is not None and result.ok is False
    assert "bootstrap" not in launchd.verbs
    assert plist.read_bytes() == old


def _set(key: str, value: object) -> Callable[[dict[str, Any]], object]:
    return lambda payload: payload.update({key: value})


@pytest.mark.parametrize(
    "change",
    [
        _set("Label", "sh.other"),
        _set("ProgramArguments", ["/bin/sase", "service"]),
        _set("ProgramArguments", ["", "service", "run"]),
        _set("ProgramArguments", ["/bin/wrap", "sase", "service", "run"]),
        _set("EnvironmentVariables", ["A=B"]),
        None,
    ],
)
def test_a_plist_of_another_shape_is_left_alone(
    change: Callable[[dict[str, Any]], object] | None, plist: Path
) -> None:
    if change is None:
        plist.write_bytes(b"not a plist")
        before = plist.read_bytes()
    else:
        before = _rewrite(plist, change)
    launchd = _DarwinManager()

    result = control_installed_service("restart", runner=launchd)

    assert result is not None and result.ok is True
    assert "could not refresh" in result.message
    assert launchd.verbs[-1] == "bootstrap"
    assert plist.read_bytes() == before


def test_a_failed_write_still_starts_the_host(
    plist: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = _make_old(plist)

    def write(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(platform_files, "write_text_atomic", write)
    launchd = _DarwinManager()

    result = control_installed_service("restart", runner=launchd)

    assert result is not None and result.ok is True
    assert "disk full" in result.message
    assert launchd.verbs[-1] == "bootstrap"
    assert plist.read_bytes() == old


def test_an_alternate_home_keeps_its_executable_and_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _darwin_home(tmp_path, monkeypatch)
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "alt"))
    executable = _exe(tmp_path)
    definition, _blockers, _stable = build_native_definition(
        force=True, executable_resolver=lambda: str(executable)
    )
    path = definition.definition_path
    path.parent.mkdir(parents=True)
    path.write_text(definition.content, encoding="utf-8")
    _make_old(path)

    result = control_installed_service("restart", runner=_DarwinManager())

    assert result is not None and result.ok is True
    payload = plistlib.loads(path.read_bytes())
    assert payload["ExitTimeOut"] == 90
    assert payload["ProgramArguments"][0] == str(executable)
    environment = payload["EnvironmentVariables"]
    assert environment["SASE_HOME"] == str((tmp_path / "alt").resolve())
