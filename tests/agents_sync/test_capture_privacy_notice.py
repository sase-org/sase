"""The launch notice says, per file, whether a capture can be published."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from sase.agents_sync import commit_publication, targets
from sase.agents_sync.models import SyncOutcome, TargetSelection
from sase.bead.attachments.remote_visibility import set_remote_visibility_prober
from tests.agents_sync._capture_privacy_helpers import (
    PRIVATE_ORIGIN,
    CaptureEnv,
    install_prober,
    make_capture_env,
    make_source_repo,
)

SIDECAR_URL = "git@github.com:example/agents-sidecar.git"


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CaptureEnv:
    env = make_capture_env(tmp_path, monkeypatch)
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "note.md").write_bytes(b"private\n")
    make_source_repo(
        tmp_path / "widgets", {"README.md": b"# Widgets\n", ".env.sample": b"A=1\n"}
    )
    make_source_repo(
        tmp_path / "diary", {"entry.md": b"entry\n"}, origin=PRIVATE_ORIGIN
    )
    return env


def _use_sidecar(
    env: CaptureEnv, monkeypatch: pytest.MonkeyPatch, selection: TargetSelection
) -> list[str]:
    """Resolve the launch checkout to *selection*; return the resolution calls."""

    calls: list[str] = []

    def project_key(_cwd: Path) -> str:
        calls.append("resolved")
        return "proj"

    monkeypatch.setattr(
        commit_publication, "resolve_publication_project_key", project_key
    )
    monkeypatch.setattr(targets, "resolve_sync_targets", lambda _projects: selection)
    return calls


def _selection(env: CaptureEnv) -> TargetSelection:
    return TargetSelection((replace(env.target, remote_url=SIDECAR_URL),), ())


def _notice(
    env: CaptureEnv, capsys: pytest.CaptureFixture[str], *paths: str
) -> list[str]:
    """Launch with *paths* and return each captured file's outcome text."""

    env.launch(
        " ".join(f"@file:~/{path}" for path in paths) + "\n",
        roots={name: env.tmp_path / name for name in ("vault", "widgets", "diary")},
    )
    lines = capsys.readouterr().err.splitlines()
    assert lines[0] == "Captured @file references:"
    assert len(lines) == len(paths) + 1
    for path, line in zip(paths, lines[1:], strict=True):
        assert line.startswith(f"  @file:~/{path} -> {path.replace('/', ':', 1)} ")
        assert " sha256=" in line and " size=" in line
    return [line.split("  ")[-1] for line in lines[1:]]


def test_each_file_gets_its_own_outcome(
    env: CaptureEnv,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    install_prober(destination="public")
    _use_sidecar(env, monkeypatch, _selection(env))

    assert _notice(
        env,
        capsys,
        "widgets/README.md",
        "vault/note.md",
        "diary/entry.md",
        "widgets/.env.sample",
    ) == [
        "publishable: already public in example/widgets",
        "stays on this machine: no public evidence",
        "stays on this machine: source repository is not verified public",
        "stays on this machine: sensitive path",
    ]


def test_a_verified_private_sidecar_accepts_every_file(
    env: CaptureEnv,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    set_remote_visibility_prober(
        lambda url: "private" if url == SIDECAR_URL else "public"
    )
    _use_sidecar(env, monkeypatch, _selection(env))

    assert _notice(env, capsys, "widgets/README.md", "vault/note.md") == [
        "publishable: already public in example/widgets",
        "publishable: the agents sidecar is private",
    ]


def test_a_project_without_an_agents_sidecar_says_so(
    env: CaptureEnv,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    install_prober(destination="public")
    # The launch workspace here is not a SASE project at all.
    assert _notice(env, capsys, "vault/note.md") == [
        "stays on this machine: no agents sidecar"
    ]
    _use_sidecar(
        env,
        monkeypatch,
        TargetSelection(
            (), (SyncOutcome("proj", "Project", skip_reason="sidecar is disabled"),)
        ),
    )
    assert _notice(env, capsys, "vault/note.md") == [
        "stays on this machine: no agents sidecar"
    ]


def test_an_unresolvable_sidecar_is_never_called_private(
    env: CaptureEnv,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    install_prober(destination="private")
    _use_sidecar(
        env,
        monkeypatch,
        TargetSelection((), (SyncOutcome("proj", "Project", error="broken"),)),
    )
    assert _notice(env, capsys, "vault/note.md") == [
        "stays on this machine: no public evidence"
    ]

    def explode(_projects: object) -> TargetSelection:
        raise RuntimeError("inventory is unreadable")

    monkeypatch.setattr(targets, "resolve_sync_targets", explode)
    assert _notice(env, capsys, "vault/note.md") == [
        "stays on this machine: no public evidence"
    ]


def test_a_failed_preview_never_stops_the_launch(
    env: CaptureEnv,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from sase.agents_sync.prompt_archive import capture_gate

    def explode(*_args: object) -> None:
        raise RuntimeError("broken")

    monkeypatch.setattr(capture_gate.CaptureGate, "decide_record", explode)

    assert _notice(env, capsys, "widgets/README.md") == [
        "stays on this machine: could not be checked"
    ]


def test_public_files_do_not_resolve_the_sidecar(
    env: CaptureEnv,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    probed = install_prober(destination="public")
    resolved = _use_sidecar(env, monkeypatch, _selection(env))

    _notice(env, capsys, "widgets/README.md")

    assert resolved == []
    assert probed == ["https://github.com/example/widgets"]


def test_a_launch_without_captures_probes_and_prints_nothing(
    env: CaptureEnv,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    probed = install_prober(destination="public")
    resolved = _use_sidecar(env, monkeypatch, _selection(env))

    env.launch("No references here.\n", roots={})

    assert capsys.readouterr().err == ""
    assert (probed, resolved) == ([], [])
