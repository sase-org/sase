"""Tests for Rust prebuild scheduling, mirroring, and command helpers."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import SimpleNamespace

import pytest

from sase.dev_update import prebuild
from sase.dev_update.prebuild_cache import lsp_binary_name, lsp_package_name
from tests.dev_update._prebuild_helpers import COMMIT, FakeRunner


def test_schedule_rust_prebuild_launches_detached_producer() -> None:
    status = SimpleNamespace(
        components=(
            SimpleNamespace(
                role="core",
                install_type="editable",
                source_root="/repo/sase-core",
                upstream_ref="origin/main",
            ),
        )
    )
    config = SimpleNamespace(prebuild_rust=True)
    calls: list[tuple[list[str], dict[str, object]]] = []

    launched = prebuild.schedule_rust_prebuild(
        status,
        config,
        launcher=lambda argv, **kwargs: calls.append((argv, kwargs)),
        python="/tool/bin/python",
    )

    assert launched is True
    assert calls == [
        (
            [
                "/tool/bin/python",
                "-m",
                "sase.dev_update.prebuild",
                "produce",
                "--source-root",
                "/repo/sase-core",
                "--upstream-ref",
                "origin/main",
                "--python",
                "/tool/bin/python",
            ],
            {
                "stdin": prebuild.subprocess.DEVNULL,
                "stdout": prebuild.subprocess.DEVNULL,
                "stderr": prebuild.subprocess.DEVNULL,
                "start_new_session": True,
                "close_fds": True,
            },
        )
    ]


def test_schedule_rust_prebuild_skips_when_disabled_or_no_editable_core() -> None:
    calls: list[object] = []

    disabled = prebuild.schedule_rust_prebuild(
        SimpleNamespace(components=()),
        SimpleNamespace(prebuild_rust=False),
        launcher=lambda *args, **kwargs: calls.append((args, kwargs)),
    )
    no_core = prebuild.schedule_rust_prebuild(
        SimpleNamespace(components=()),
        SimpleNamespace(prebuild_rust=True),
        launcher=lambda *args, **kwargs: calls.append((args, kwargs)),
    )

    assert disabled is False
    assert no_core is False
    assert calls == []


def test_ensure_mirror_uses_local_live_checkout_and_observed_commit(
    tmp_path: Path,
) -> None:
    live = tmp_path / "live"
    mirror = tmp_path / "mirror"
    runner = FakeRunner(core_root=live)

    assert prebuild._ensure_mirror(live, mirror, COMMIT, runner) is True  # noqa: SLF001

    commands = [call[0] for call in runner.calls]
    assert commands == [
        ("git", "clone", "--shared", "--no-checkout", str(live), str(mirror)),
        ("git", "-C", str(mirror), "fetch", "--quiet", "--no-tags", str(live), COMMIT),
        ("git", "-C", str(mirror), "checkout", "--force", "--detach", COMMIT),
    ]


def test_code_swap_writer_probe_ignores_reader_ops(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    locks_dir = tmp_path / "locks"
    locks_dir.mkdir()
    (locks_dir / "code-swap-v2.lock").write_text(
        json.dumps({"pid": 12, "op": "agent.runner", "command": [], "blocking": True}),
        encoding="utf-8",
    )
    monkeypatch.setattr(prebuild, "sase_subdir", lambda name: tmp_path / name)

    assert prebuild._code_swap_writer_active() is False  # noqa: SLF001


def test_lsp_package_and_binary_follows_core_checkout(
    tmp_path: Path,
) -> None:
    assert lsp_package_name(tmp_path) == "sase_macro_lsp"
    assert lsp_binary_name(tmp_path, "dev-update") == "sase-macro-lsp"


def test_run_command_bounds_builds_and_maps_timeouts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []

    def fake_run_noninteractive(
        argv: Sequence[str],
        *,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> subprocess.CompletedProcess[str]:
        calls.append({"argv": tuple(argv), "cwd": cwd, "env": env, "timeout": timeout})
        raise subprocess.TimeoutExpired(list(argv), timeout or 0.0)

    monkeypatch.setattr(prebuild, "run_noninteractive", fake_run_noninteractive)

    result = prebuild._run_command(("cargo", "build"))  # noqa: SLF001

    assert result.returncode == 124
    assert result.stderr == "command timed out"
    assert calls == [
        {
            "argv": ("cargo", "build"),
            "cwd": None,
            "env": None,
            "timeout": prebuild.COMMAND_TIMEOUT_SECONDS,
        }
    ]
