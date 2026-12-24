"""Tests for producing Rust prebuild sets."""

from __future__ import annotations

import fcntl
import json
import os
import zipfile
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from sase.dev_update import prebuild
from sase.dev_update.models import DevCommandResult
from sase.version._git import GitUpstreamStatus
from tests.dev_update._prebuild_helpers import FakeRunner


def _behind_status(live: Path) -> GitUpstreamStatus:
    return GitUpstreamStatus(
        root=str(live),
        upstream="origin/main",
        remote="origin",
        remote_branch="main",
        detached=False,
        dirty=False,
        ahead=0,
        behind=1,
    )


class _ProducerBuildRunner(FakeRunner):
    def __init__(self, *, live: Path, mirror: Path, python: str) -> None:
        super().__init__(core_root=live, python=python)
        self.live = live
        self.mirror = mirror

    def __call__(
        self,
        argv: Sequence[str],
        *,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
    ) -> DevCommandResult:
        command = tuple(argv)
        if command[:2] == ("git", "clone"):
            self.mirror.mkdir(parents=True)
            (self.mirror / ".git").mkdir()
            (self.mirror / "Cargo.lock").write_text("lock", encoding="utf-8")
        if "maturin" in command:
            assert env is not None
            target = Path(env["CARGO_TARGET_DIR"])
            dist = target.parents[1] / "dist"
            dist.mkdir(parents=True, exist_ok=True)
            wheel = dist / "sase_core_rs-0.0.0-cp312-abi3-linux.whl"
            with zipfile.ZipFile(wheel, "w") as archive:
                archive.writestr(
                    f"sase_core_rs/{prebuild.EXTENSION_FILENAME}",
                    b"extension",
                )
        if "cargo" in command:
            assert env is not None
            target = Path(env["CARGO_TARGET_DIR"])
            lsp = target / "dev-update" / prebuild.LSP_BINARY_NAME
            lsp.parent.mkdir(parents=True)
            lsp.write_bytes(b"lsp")
        return super().__call__(argv, cwd=cwd, env=env)


def test_producer_lock_refuses_overlap(tmp_path: Path) -> None:
    lock = tmp_path / "prebuild.lock"
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o666)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        runner = FakeRunner(core_root=tmp_path / "live")

        outcome = prebuild._produce_prebuild(  # noqa: SLF001
            source_root=tmp_path / "live",
            upstream_ref="origin/main",
            target_python=runner.python,
            root=tmp_path,
            run=runner,
        )
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

    assert outcome.hit is False
    assert runner.calls == []


@pytest.mark.parametrize("op", ["dev.update", "install.dev", "install.pypi"])
def test_produce_refuses_while_update_writer_lock_held(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    op: str,
) -> None:
    locks_dir = tmp_path / "locks"
    locks_dir.mkdir()
    (locks_dir / "code-swap-v2.lock").write_text(
        json.dumps({"pid": 999, "op": op, "command": [], "blocking": True}),
        encoding="utf-8",
    )
    monkeypatch.setattr(prebuild, "sase_subdir", lambda name: tmp_path / name)
    runner = FakeRunner(core_root=tmp_path / "live")

    outcome = prebuild._produce_prebuild(  # noqa: SLF001
        source_root=tmp_path / "live",
        upstream_ref="origin/main",
        target_python=runner.python,
        root=tmp_path / "cache",
        run=runner,
    )

    assert outcome.hit is False
    assert runner.calls == []
    assert prebuild._code_swap_writer_active() is True  # noqa: SLF001


def test_successful_producer_writes_stamp_last_and_prunes_to_two(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    live = tmp_path / "live"
    live.mkdir()
    mirror = tmp_path / "cache" / "sase-core"
    python = "/tool/bin/python"

    def classify(_root: Path) -> GitUpstreamStatus:
        return GitUpstreamStatus(
            root=str(live),
            upstream="origin/main",
            remote="origin",
            remote_branch="main",
            detached=False,
            dirty=False,
            ahead=0,
            behind=1,
        )

    monkeypatch.setattr(prebuild, "classify_git_upstream", classify)

    class BuildRunner(FakeRunner):
        def __call__(
            self,
            argv: Sequence[str],
            *,
            cwd: Path | None = None,
            env: Mapping[str, str] | None = None,
        ) -> DevCommandResult:
            command = tuple(argv)
            if command[:2] == ("git", "clone"):
                mirror.mkdir(parents=True)
                (mirror / ".git").mkdir()
                (mirror / "Cargo.lock").write_text("lock", encoding="utf-8")
            if "maturin" in command:
                assert cwd == mirror / "crates" / "sase_core_py"
                assert env is not None
                target = Path(env["CARGO_TARGET_DIR"])
                assert Path(env["CARGO_BUILD_BUILD_DIR"]) == target / "build"
                dist = target.parents[1] / "dist"
                dist.mkdir(parents=True, exist_ok=True)
                wheel = dist / "sase_core_rs-0.0.0-cp312-abi3-linux.whl"
                with zipfile.ZipFile(wheel, "w") as archive:
                    archive.writestr(
                        f"sase_core_rs/{prebuild.EXTENSION_FILENAME}",
                        b"extension",
                    )
            if command[:4] == ("ionice", "-c", "3", "nice") and "cargo" in command:
                assert env is not None
                target = Path(env["CARGO_TARGET_DIR"])
                assert Path(env["CARGO_BUILD_BUILD_DIR"]) == target / "build"
                lsp = target / "dev-update" / prebuild.LSP_BINARY_NAME
                lsp.parent.mkdir(parents=True)
                lsp.write_bytes(b"lsp")
            return super().__call__(argv, cwd=cwd, env=env)

    runner = BuildRunner(core_root=live, python=python)
    for idx in range(2):
        old = tmp_path / "cache" / "sets" / f"old{idx}"
        old.mkdir(parents=True)
        (old / "stamp.json").write_text(
            json.dumps({"schema_version": prebuild.SCHEMA_VERSION}),
            encoding="utf-8",
        )

    outcome = prebuild._produce_prebuild(  # noqa: SLF001
        source_root=live,
        upstream_ref="origin/main",
        target_python=python,
        root=tmp_path / "cache",
        run=runner,
        which=lambda name: f"/usr/bin/{name}",
    )

    assert outcome.hit is True
    assert outcome.set_key is not None
    completed = prebuild._completed_stamps(tmp_path / "cache")  # noqa: SLF001
    assert len(completed) == 2
    produced = tmp_path / "cache" / "sets" / outcome.set_key
    assert (produced / "stamp.json").is_file()
    assert (
        produced / "artifacts" / prebuild.EXTENSION_FILENAME
    ).read_bytes() == b"extension"


def test_producer_forces_low_priority_even_when_inherited_high(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    live = tmp_path / "live"
    live.mkdir()
    mirror = tmp_path / "cache" / "sase-core"
    python = "/tool/bin/python"
    monkeypatch.setenv("SASE_RUSTC_PRIORITY", "high")
    monkeypatch.setattr(
        prebuild, "classify_git_upstream", lambda _root: _behind_status(live)
    )
    runner = _ProducerBuildRunner(live=live, mirror=mirror, python=python)

    outcome = prebuild._produce_prebuild(  # noqa: SLF001
        source_root=live,
        upstream_ref="origin/main",
        target_python=python,
        root=tmp_path / "cache",
        run=runner,
        which=lambda name: f"/usr/bin/{name}",
    )

    assert outcome.hit is True
    build_envs = [
        env
        for command, _cwd, env in runner.calls
        if env is not None and ("maturin" in command or "cargo" in command)
    ]
    assert build_envs
    for env in build_envs:
        assert env["SASE_RUSTC_PRIORITY"] == "low"


def test_producer_forces_low_priority_without_nice_wrappers(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    live = tmp_path / "live"
    live.mkdir()
    mirror = tmp_path / "cache" / "sase-core"
    python = "/tool/bin/python"
    monkeypatch.setenv("SASE_RUSTC_PRIORITY", "high")
    monkeypatch.setattr(
        prebuild, "classify_git_upstream", lambda _root: _behind_status(live)
    )
    runner = _ProducerBuildRunner(live=live, mirror=mirror, python=python)

    outcome = prebuild._produce_prebuild(  # noqa: SLF001
        source_root=live,
        upstream_ref="origin/main",
        target_python=python,
        root=tmp_path / "cache",
        run=runner,
        which=lambda _name: None,
    )

    assert outcome.hit is True
    build_envs = [
        env
        for command, _cwd, env in runner.calls
        if env is not None and ("maturin" in command or "cargo" in command)
    ]
    assert len(build_envs) == 2
    for env in build_envs:
        assert env["SASE_RUSTC_PRIORITY"] == "low"


def test_producer_aborts_when_writer_appears_during_mirror(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    live = tmp_path / "live"
    live.mkdir()
    mirror = tmp_path / "cache" / "sase-core"
    python = "/tool/bin/python"
    monkeypatch.setattr(
        prebuild, "classify_git_upstream", lambda _root: _behind_status(live)
    )
    runner = _ProducerBuildRunner(live=live, mirror=mirror, python=python)
    states = {"active": False}

    def probe() -> bool:
        if any(call[0][:2] == ("git", "clone") for call in runner.calls):
            states["active"] = True
        return states["active"]

    monkeypatch.setattr(prebuild, "_code_swap_writer_active", probe)

    outcome = prebuild._produce_prebuild(  # noqa: SLF001
        source_root=live,
        upstream_ref="origin/main",
        target_python=python,
        root=tmp_path / "cache",
        run=runner,
        which=lambda name: f"/usr/bin/{name}",
    )

    assert outcome.hit is False
    assert outcome.reason == "stamp-missing"
    assert not any("maturin" in call[0] for call in runner.calls)
    assert not (tmp_path / "cache" / "sets").exists() or not any(
        (tmp_path / "cache" / "sets").glob("*")
    )
    lock = tmp_path / "cache" / "prebuild.lock"
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o666)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def test_producer_aborts_after_wheel_when_writer_appears(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    live = tmp_path / "live"
    live.mkdir()
    mirror = tmp_path / "cache" / "sase-core"
    python = "/tool/bin/python"
    monkeypatch.setattr(
        prebuild, "classify_git_upstream", lambda _root: _behind_status(live)
    )
    runner = _ProducerBuildRunner(live=live, mirror=mirror, python=python)

    def probe() -> bool:
        return any("maturin" in call[0] for call in runner.calls)

    monkeypatch.setattr(prebuild, "_code_swap_writer_active", probe)

    outcome = prebuild._produce_prebuild(  # noqa: SLF001
        source_root=live,
        upstream_ref="origin/main",
        target_python=python,
        root=tmp_path / "cache",
        run=runner,
        which=lambda name: f"/usr/bin/{name}",
    )

    assert outcome.hit is False
    assert outcome.reason == "stamp-missing"
    assert any("maturin" in call[0] for call in runner.calls)
    assert not any("cargo" in call[0] for call in runner.calls)
    sets = tmp_path / "cache" / "sets"
    assert not sets.exists() or not any(path.is_dir() for path in sets.iterdir())
    lock = tmp_path / "cache" / "prebuild.lock"
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o666)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
