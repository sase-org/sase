"""Leg step-runner tests for the exercise_release tool."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from tests._exercise_release_tool_helpers import CORE_VERSION
from tests._exercise_release_tool_helpers import FakeRunner
from tests._exercise_release_tool_helpers import load_tool


pytestmark = pytest.mark.contract

CANDIDATE_VERSION = "0.18.0"


@pytest.fixture(scope="module")
def tool() -> ModuleType:
    return load_tool()


def _version_payload(core_version: str = CORE_VERSION) -> str:
    return json.dumps(
        {
            "packages": [
                {"name": "sase", "role": "host", "distribution_version": "0.18.0"},
                {
                    "name": "sase-core-rs",
                    "role": "core",
                    "distribution_version": core_version,
                },
            ]
        }
    )


def _write_run_record(run_dir: Path, marker: str) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "submitted_prompt.md").write_text(marker + "\n", encoding="utf-8")
    (run_dir / "agent_meta.json").write_text(
        json.dumps({"llm_provider": "fakey", "model": "fakey-large"}), encoding="utf-8"
    )
    (run_dir / "done.json").write_text(
        json.dumps({"outcome": "completed", "exec_llm_provider": "fakey"}),
        encoding="utf-8",
    )
    (run_dir / "invocation-1.json").write_text("{}", encoding="utf-8")


def _isolate_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, tool: ModuleType
) -> Path:
    home = tmp_path / "home"
    (tmp_path / "tool-bin").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SASE_HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("UV_TOOL_DIR", str(tmp_path / "tool-dir"))
    monkeypatch.setenv("UV_TOOL_BIN_DIR", str(tmp_path / "tool-bin"))
    monkeypatch.setenv("SASE_AGENT_NAME", "session-leak")
    monkeypatch.setattr(
        tool.shutil,
        "which",
        lambda command, *args, **kwargs: (
            "/usr/bin/tmux" if command == "tmux" else "/usr/bin/uv"
        ),
    )
    return home


def _leg_config(tool: ModuleType, tmp_path: Path, **overrides: Any) -> Any:
    dist = tmp_path / "sase-0.18.0-py3-none-any.whl"
    dist.write_bytes(b"wheel-bytes")
    kwargs: dict[str, Any] = {
        "os_name": "ubuntu-latest",
        "artifact": "wheel",
        "dist_path": dist,
        "candidate_version": CANDIDATE_VERSION,
        "core_version": CORE_VERSION,
        "run_id": "7",
        "attempt": "1",
        "previous_version": "0.17.0",
        "apply_probe": "none",
        "work_dir": tmp_path / "work",
        "out_path": tmp_path / "leg.json",
        "candidate_id": "candidate-abc",
        "generation": 1,
    }
    kwargs.update(overrides)
    return tool.LegConfig(**kwargs)


def _prepare_green(
    tool: ModuleType,
    runner: FakeRunner,
    home: Path,
    marker: str,
    upgrade_marker: str | None = None,
) -> None:
    run_dir = home / "projects" / "home" / "artifacts" / "run-1"
    _write_run_record(run_dir, marker)
    entries = [{"artifacts_dir": str(run_dir), "status": "DONE"}]
    if upgrade_marker is not None:
        upgrade_dir = home / "projects" / "home" / "artifacts" / "run-2"
        _write_run_record(upgrade_dir, upgrade_marker)
        entries.append({"artifacts_dir": str(upgrade_dir), "status": "DONE"})
    runner.list_entries = entries
    runner.version_stdout = _version_payload()


def test_full_wheel_leg_is_green(
    tool: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _isolate_env(monkeypatch, tmp_path, tool)
    runner = FakeRunner(tool)
    (tmp_path / "tool-bin" / "sase").write_bytes(b"exe")
    marker = "exercise-linux-wheel-7-1"
    _prepare_green(tool, runner, home, marker, upgrade_marker="upgrade-linux-7-1")
    leg = tool.run_leg(_leg_config(tool, tmp_path), runner)
    assert leg["verdict"] == "pass"
    assert leg["failing_step"] is None
    assert [s["name"] for s in leg["steps"]] == list(tool.STEP_NAMES)
    assert all(s["ok"] for s in leg["steps"])


def test_sdist_leg_skips_upgrade(
    tool: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _isolate_env(monkeypatch, tmp_path, tool)
    runner = FakeRunner(tool)
    (tmp_path / "tool-bin" / "sase").write_bytes(b"exe")
    _prepare_green(tool, runner, home, "exercise-linux-sdist-7-1")
    config = _leg_config(tool, tmp_path, artifact="sdist", previous_version="")
    leg = tool.run_leg(config, runner)
    assert leg["verdict"] == "pass"
    upgrade = next(s for s in leg["steps"] if s["name"] == "upgrade-nminus1")
    assert upgrade["ok"] is True


def test_first_failure_stops_the_leg(
    tool: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _isolate_env(monkeypatch, tmp_path, tool)
    runner = FakeRunner(tool)
    (tmp_path / "tool-bin" / "sase").write_bytes(b"exe")

    calls = runner.run

    def failing_install(
        argv: Any, *, env: Any = None, cwd: Any = None, timeout: int = 300
    ) -> Any:
        if "tool install" in " ".join(argv):
            return tool.Completed(
                args=list(argv), returncode=1, stdout="", stderr="boom"
            )
        return calls(argv, env=env, cwd=cwd, timeout=timeout)

    runner.run = failing_install  # type: ignore[method-assign]
    leg = tool.run_leg(_leg_config(tool, tmp_path), runner)
    assert leg["verdict"] == "fail"
    assert leg["failing_step"] == "install"
    assert "boom" in (leg["reason"] or "")
    ran = [s["name"] for s in leg["steps"] if not s["skipped"]]
    assert ran == ["install"]
    assert home.is_dir()


def test_core_pin_mismatch_is_red(
    tool: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _isolate_env(monkeypatch, tmp_path, tool)
    runner = FakeRunner(tool)
    (tmp_path / "tool-bin" / "sase").write_bytes(b"exe")
    _prepare_green(tool, runner, home, "exercise-linux-wheel-7-1")
    runner.version_stdout = _version_payload(core_version="0.41.0")
    leg = tool.run_leg(_leg_config(tool, tmp_path), runner)
    assert leg["verdict"] == "fail"
    assert leg["failing_step"] == "core-pin"
    assert "0.41.0" in (leg["reason"] or "")


def test_probe_deletes_the_module_on_macos_only(
    tool: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for os_name, deleted in (("macos-latest", True), ("ubuntu-latest", False)):
        home = _isolate_env(monkeypatch, tmp_path / os_name.replace("-", "_"), tool)
        runner = FakeRunner(tool)
        pkg = tmp_path / os_name.replace("-", "_") / "pkg"
        pkg.mkdir(parents=True, exist_ok=True)
        init = pkg / "__init__.py"
        init.write_text("# probe target\n", encoding="utf-8")
        runner.sase_init = pkg / "entry.py"
        runner.sase_init.write_text("# probe target\n", encoding="utf-8")
        runner.version_stdout = _version_payload()
        config = _leg_config(
            tool,
            tmp_path / os_name.replace("-", "_"),
            os_name=os_name,
            apply_probe="break-macos",
        )
        ctx = tool.LegContext(
            config=config,
            runner=runner,
            env=tool.build_leg_env(dict(os.environ)),
            sase_home=home,
            tool_bin=tmp_path / "tool-bin",
            tool_python=tmp_path / "tool-bin" / "python",
            exe=tmp_path / "tool-bin" / "sase",
        )
        (tmp_path / "tool-bin").mkdir(parents=True, exist_ok=True)
        (tmp_path / "tool-bin" / "sase").write_bytes(b"exe")
        step = tool.step_install(ctx)
        assert step.ok is True
        assert init.exists()
        assert runner.sase_init.exists() is not deleted
        assert ("probe break-macos" in step.detail) is deleted


def test_await_done_times_out_when_missing(tool: ModuleType, tmp_path: Path) -> None:
    assert tool._await_done(tmp_path / "norun", timeout_s=0) is False


def test_await_prompt_artifacts_times_out_when_missing(
    tool: ModuleType, tmp_path: Path
) -> None:
    assert tool._await_prompt_artifacts(tmp_path, "missing-marker", timeout_s=0) is None


def test_durable_reload_waits_for_delayed_prompt_artifacts_and_lists_after_done(
    tool: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _isolate_env(monkeypatch, tmp_path, tool)
    runner = FakeRunner(tool)
    (tmp_path / "tool-bin" / "sase").write_bytes(b"exe")
    run_dir = home / "projects" / "home" / "artifacts" / "run-delayed"
    events: list[str] = []

    real_find = tool._find_prompt_artifacts
    polls = 0

    def delayed_find(sase_home: Path, prompt_marker: str) -> Path | None:
        nonlocal polls
        polls += 1
        if polls == 2:
            run_dir.mkdir(parents=True, exist_ok=True)
            (run_dir / "submitted_prompt.md").write_text(
                prompt_marker + "\n", encoding="utf-8"
            )
            (run_dir / "agent_meta.json").write_text(
                json.dumps({"llm_provider": "fakey", "model": "fakey-large"}),
                encoding="utf-8",
            )
            events.append("prompt-materialized")
        return real_find(sase_home, prompt_marker)

    monkeypatch.setattr(tool, "_find_prompt_artifacts", delayed_find)
    monkeypatch.setattr(tool.time, "sleep", lambda _s: None)

    base_run = runner.run

    def scripted_run(
        argv: Any, *, env: Any = None, cwd: Any = None, timeout: int = 300
    ) -> Any:
        words = list(argv)
        tail = words[1:]
        if tail[:2] == ["agent", "wait"]:
            events.append("wait")
            assert (run_dir / "submitted_prompt.md").is_file()
            (run_dir / "done.json").write_text(
                json.dumps({"outcome": "completed", "exec_llm_provider": "fakey"}),
                encoding="utf-8",
            )
            runner.list_entries = [{"artifacts_dir": str(run_dir), "status": "DONE"}]
        elif tail[:2] == ["agent", "list"]:
            events.append("list")
            assert (run_dir / "done.json").is_file()
        return base_run(argv, env=env, cwd=cwd, timeout=timeout)

    runner.run = scripted_run  # type: ignore[method-assign]
    ctx = tool.LegContext(
        config=_leg_config(tool, tmp_path),
        runner=runner,
        env=tool.build_leg_env(dict(os.environ)),
        sase_home=home,
        tool_bin=tmp_path / "tool-bin",
        tool_python=tmp_path / "tool-bin" / "python",
        exe=tmp_path / "tool-bin" / "sase",
    )
    step = tool.step_durable_reload(ctx)
    assert step.ok is True
    assert events == ["prompt-materialized", "wait", "list"]
    assert polls >= 2


def test_upgrade_nminus1_waits_for_prev_artifacts_before_wait_and_upgrade(
    tool: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _isolate_env(monkeypatch, tmp_path, tool)
    runner = FakeRunner(tool)
    (tmp_path / "tool-bin" / "sase").write_bytes(b"exe")
    run_dir = home / "projects" / "home" / "artifacts" / "run-prev-delayed"
    events: list[str] = []

    real_find = tool._find_prompt_artifacts
    polls = 0

    def delayed_find(sase_home: Path, prompt_marker: str) -> Path | None:
        nonlocal polls
        polls += 1
        if polls == 2:
            run_dir.mkdir(parents=True, exist_ok=True)
            (run_dir / "submitted_prompt.md").write_text(
                prompt_marker + "\n", encoding="utf-8"
            )
            events.append("prev-prompt-materialized")
        return real_find(sase_home, prompt_marker)

    monkeypatch.setattr(tool, "_find_prompt_artifacts", delayed_find)
    monkeypatch.setattr(tool.time, "sleep", lambda _s: None)

    base_run = runner.run

    def scripted_run(
        argv: Any, *, env: Any = None, cwd: Any = None, timeout: int = 300
    ) -> Any:
        words = list(argv)
        tail = words[1:]
        if tail[:2] == ["agent", "wait"]:
            events.append("prev-wait")
            assert (run_dir / "submitted_prompt.md").is_file()
            (run_dir / "done.json").write_text(
                json.dumps({"outcome": "completed", "exec_llm_provider": "fakey"}),
                encoding="utf-8",
            )
        elif tail[:2] == ["tool", "install"] and "--refresh" in tail:
            events.append("upgrade")
            assert (run_dir / "done.json").is_file()
        return base_run(argv, env=env, cwd=cwd, timeout=timeout)

    runner.run = scripted_run  # type: ignore[method-assign]
    ctx = tool.LegContext(
        config=_leg_config(tool, tmp_path),
        runner=runner,
        env=tool.build_leg_env(dict(os.environ)),
        sase_home=home,
        tool_bin=tmp_path / "tool-bin",
        tool_python=tmp_path / "tool-bin" / "python",
        exe=tmp_path / "tool-bin" / "sase",
    )
    step = tool.step_upgrade_nminus1(ctx)
    assert step.ok is True
    assert events == ["prev-prompt-materialized", "prev-wait", "upgrade"]


def test_session_env_is_scrubbed(tool: ModuleType) -> None:
    env = {
        "PATH": "/usr/bin",
        "HOME": "/tmp/ex-home",
        "SASE_HOME": "/tmp/ex-home",
        "SASE_AGENT_NAME": "sase-9x9.9",
        "SASE_AGENT_WORKSPACE_NUM": "17",
        "SASE_ARTIFACTS_DIR": "/tmp/ex-home/projects/exercise/artifacts",
    }
    scrubbed = tool.scrub_session_env(env)
    assert scrubbed["SASE_HOME"] == "/tmp/ex-home"
    assert scrubbed["SASE_ARTIFACTS_DIR"].endswith("artifacts")
    assert "SASE_AGENT_NAME" not in scrubbed
    assert "SASE_AGENT_WORKSPACE_NUM" not in scrubbed


def test_owner_identity_is_seeded(tool: ModuleType, tmp_path: Path) -> None:
    home = tmp_path / "home"
    tool.seed_owner_identity(home, tmp_path / "config")
    assert (home / "machine_name").read_text(encoding="utf-8").strip() == (
        tool.SEED_MACHINE_NAME
    )
    overlay = tmp_path / "config" / "sase" / "sase_exercise.yml"
    assert tool.SEED_USERNAME in overlay.read_text(encoding="utf-8")
