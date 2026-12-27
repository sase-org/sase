"""What is in the way of an agent, asked with real Git and the real registry."""

from __future__ import annotations

import errno
import os
import socket
import subprocess
from pathlib import Path
from typing import Any

import pytest

from sase.llm_provider._registry_state import provider_cli_available
from sase.reboot import readiness as readiness_module
from sase.reboot.readiness import Readiness


#: The real one, which the fixture below replaces.
_ask_the_kernel = readiness_module._network_blocker


@pytest.fixture(autouse=True)
def network(monkeypatch: pytest.MonkeyPatch) -> dict[str, bool]:
    """Whether this machine has a way out, whatever the real one has."""
    state = {"up": True}
    monkeypatch.setattr(
        readiness_module,
        "_network_blocker",
        lambda: None if state["up"] else "the network is down",
    )
    return state


def _git(cwd: Path, *arguments: str) -> None:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
    subprocess.run(
        ["git", *identity, *arguments], cwd=cwd, check=True, capture_output=True
    )


def _checkout(path: Path, origin: str | None) -> Path:
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    if origin is not None:
        _git(path, "remote", "add", "origin", origin)
    return path


# --- The network ------------------------------------------------------------


@pytest.mark.parametrize(
    ("trouble", "answer"),
    [
        (None, None),
        (errno.ENETUNREACH, "the network is down"),
        (errno.EAFNOSUPPORT, "the network is down"),
        (errno.EPERM, None),
    ],
)
def test_the_kernel_says_whether_there_is_a_way_out(
    monkeypatch: pytest.MonkeyPatch, trouble: int | None, answer: str | None
) -> None:
    asked = []

    class Probe:
        def __init__(self, family: int, kind: int) -> None:
            assert kind == socket.SOCK_DGRAM  # Connecting one sends nothing.

        def __enter__(self) -> Probe:
            return self

        def __exit__(self, *_: object) -> None: ...

        def connect(self, address: tuple[str, int]) -> None:
            asked.append(address)
            if trouble is not None:
                raise OSError(trouble, os.strerror(trouble))

    with monkeypatch.context() as patch:
        patch.setattr(readiness_module.socket, "socket", Probe)
        assert _ask_the_kernel() == answer
    assert asked


# --- Git --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("login", "answer"),
    [
        ("ready", None),
        ("denied", "github.com refuses the Git login of the SASE service"),
        ("unknown", "github.com cannot be reached"),
    ],
)
def test_github_is_asked_with_the_login_of_the_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, login: str, answer: str | None
) -> None:
    asked = []

    def probe(env: Any) -> str:
        asked.append(env["SSH_AUTH_SOCK"])
        return login

    monkeypatch.setenv("SSH_AUTH_SOCK", "/run/agent")
    monkeypatch.setattr("sase.service.ssh_agent.probe_git_remote_auth", probe)
    one = _checkout(tmp_path / "one", "git@github.com:org/one.git")
    readiness = Readiness()

    assert [readiness.of_git(one) for _ in range(3)] == [answer] * 3
    # One pass asks once.
    assert asked == ["/run/agent"]


def test_without_a_network_no_remote_is_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, network: dict[str, bool]
) -> None:
    network["up"] = False
    monkeypatch.setattr(
        "sase.service.ssh_agent.probe_git_remote_auth",
        lambda _env: pytest.fail("the network is down"),
    )
    checkout = _checkout(tmp_path / "one", "git@github.com:org/one.git")

    assert Readiness().of_git(checkout) == "the network is down"


def test_a_checkout_without_a_hosted_remote_needs_nothing(
    tmp_path: Path, network: dict[str, bool]
) -> None:
    network["up"] = False
    bare = tmp_path / "bare.git"
    _git(tmp_path, "init", "-q", "--bare", str(bare))
    checkouts = [
        _checkout(tmp_path / "alone", None),
        _checkout(tmp_path / "local", str(bare)),
        tmp_path / "gone",
        None,
    ]

    assert [Readiness().of_git(checkout) for checkout in checkouts] == [None] * 4


def test_the_primary_checkout_stands_in_for_one_that_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "sase.service.ssh_agent.probe_git_remote_auth", lambda _env: "denied"
    )
    primary = _checkout(tmp_path / "primary", "git@github.com:org/one.git")

    assert Readiness().of_git(tmp_path / "gone", primary) is not None


@pytest.mark.parametrize("answers", [True, False])
def test_another_host_is_asked_with_git_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answers: bool
) -> None:
    # Git takes the address for this repository, if there is one.
    bare = tmp_path / "hosted.git"
    if answers:
        _git(tmp_path, "init", "-q", "--bare", str(bare))
    url = "https://git.example.com/org/one.git"
    checkout = _checkout(tmp_path / "one", url)
    ask = readiness_module._git

    def git(*arguments: str) -> object:
        return ask(*(str(bare) if part == url else part for part in arguments))

    monkeypatch.setattr(readiness_module, "_git", git)

    blocker = Readiness().of_git(checkout)

    assert blocker == (None if answers else "Git cannot read from git.example.com")


def test_git_that_hangs_is_no_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    def hang(*_args: object, **options: Any) -> None:
        raise subprocess.TimeoutExpired("git", options["timeout"])

    monkeypatch.setattr(readiness_module.subprocess, "run", hang)

    blocker = readiness_module._remote_blocker("https://git.example.com/org/one.git")

    assert blocker == "Git cannot read from git.example.com"


# --- The provider -----------------------------------------------------------


@pytest.fixture
def claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Install a ``claude`` that nobody is logged in to, and return the home."""
    home = tmp_path / "user"
    home.mkdir()
    command = tmp_path / "claude"
    command.write_text("#!/bin/sh\n", encoding="utf-8")
    command.chmod(0o755)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SASE_CLAUDE_PATH", str(command))
    for name in (
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "CLAUDE_CODE_OAUTH_TOKEN",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(readiness_module.sys, "platform", "linux")
    provider_cli_available.cache_clear()
    return home


def test_a_provider_needs_a_login(claude: Path) -> None:
    assert Readiness().of_provider("claude") == "claude is not logged in"

    (claude / ".claude").mkdir()
    (claude / ".claude" / ".credentials.json").write_text("{}", encoding="utf-8")

    assert Readiness().of_provider("claude") is None


def test_a_key_in_the_environment_is_a_login(
    claude: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret")

    assert Readiness().of_provider("claude") is None


def test_a_login_in_the_keychain_does_not_show(
    claude: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(readiness_module.sys, "platform", "darwin")

    assert Readiness().of_provider("claude") is None


def test_a_provider_that_is_not_installed(
    claude: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SASE_CLAUDE_PATH", str(claude / "gone"))
    provider_cli_available.cache_clear()

    blocker = Readiness().of_provider("claude")

    assert blocker == "claude is not installed where the SASE service looks for it"


def test_only_a_provider_with_a_login_needs_the_network(
    claude: Path, monkeypatch: pytest.MonkeyPatch, network: dict[str, bool]
) -> None:
    network["up"] = False
    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret")
    # Not every machine that runs the tests has fakey on its PATH.
    monkeypatch.setenv("SASE_FAKEY_PATH", os.environ["SASE_CLAUDE_PATH"])

    assert Readiness().of_provider("claude") == "the network is down"
    assert Readiness().of_provider("fakey") is None


# --- Beads ------------------------------------------------------------------


@pytest.fixture
def beads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """A bead store that is one commit behind its remote."""
    remote, seed, clone = (tmp_path / name for name in ("remote.git", "seed", "clone"))
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    _checkout(seed, str(remote))
    _git(seed, "commit", "-q", "--allow-empty", "-m", "one")
    _git(seed, "push", "-q", "-u", "origin", "main")
    _git(tmp_path, "clone", "-q", str(remote), str(clone))
    _git(seed, "commit", "-q", "--allow-empty", "-m", "two")
    _git(seed, "push", "-q")
    monkeypatch.setattr(
        "sase.bead.store_locator.canonical_beads_dir_for_project", lambda _name: clone
    )
    monkeypatch.setattr("sase.bead.sync.bead_refresh_mode", lambda: "background")
    return {"remote": remote, "clone": clone}


def _sync(monkeypatch: pytest.MonkeyPatch, clone: Path, *, moves: bool) -> None:
    from sase._sidecar_auto_sync import SidecarSyncResult

    def sync(project: str, role: str, **options: object) -> SidecarSyncResult:
        assert (role, options) == ("beads", {"require_auto_sync_opt_in": False})
        if moves:
            _git(clone, "merge", "-q", "--ff-only", "@{upstream}")
        return SidecarSyncResult(project, role, "dirty", "it has local changes")

    monkeypatch.setattr("sase._sidecar_auto_sync.sync_primary_sidecar_role", sync)


def test_beads_are_brought_up_to_date(
    beads: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _sync(monkeypatch, beads["clone"], moves=True)

    assert Readiness().of_beads("proj") is None


def test_beads_that_stay_behind_are_in_the_way(
    beads: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _sync(monkeypatch, beads["clone"], moves=False)

    assert Readiness().of_beads("proj") == (
        "the beads of proj cannot be brought up to date: it has local changes"
    )


def test_beads_that_sase_never_moves_are_taken_as_they_are(
    beads: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase._sidecar_auto_sync import SidecarSyncResult

    monkeypatch.setattr(
        "sase._sidecar_auto_sync.sync_primary_sidecar_role",
        lambda project, role, **_options: SidecarSyncResult(
            project, role, "not_configured", "it is not configured for auto_sync"
        ),
    )

    # The clone stays behind, and no later tick would change that.
    assert Readiness().of_beads("proj") is None


def test_beads_that_cannot_be_fetched_are_in_the_way(
    beads: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The clone looks up to date, since it has not heard of anything else.
    _sync(monkeypatch, beads["clone"], moves=True)
    beads["remote"].rename(beads["remote"].with_name("offline.git"))

    assert Readiness().of_beads("proj") == (
        "the beads of proj cannot be brought up to date: Git cannot fetch them"
    )


def test_beads_without_a_remote_need_nothing(
    beads: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    alone = _checkout(tmp_path / "alone", None)
    _git(alone, "commit", "-q", "--allow-empty", "-m", "one")
    for directory in (alone, None):
        monkeypatch.setattr(
            "sase.bead.store_locator.canonical_beads_dir_for_project",
            lambda _name, found=directory: found,
        )
        assert Readiness().of_beads("proj") is None


def test_the_user_can_switch_the_refresh_off(
    beads: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    beads["remote"].rename(beads["remote"].with_name("offline.git"))
    monkeypatch.setattr("sase.bead.sync.bead_refresh_mode", lambda: "off")

    assert Readiness().of_beads("proj") is None
