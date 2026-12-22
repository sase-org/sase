"""Rust rebuild tool lookup, PATH, and preflight for dev updates."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

import sase.dev_update._plan_roots as plan_mod
from sase.dev_update.command import run_dev_update_command
from sase.dev_update.execute import execute_dev_update
from sase.dev_update.models import DevCommandResult, DevUpdatePlan
from sase.dev_update.plan import plan_dev_update
from sase.dev_update.rust_tools import resolve_rust_rebuild_tools
from tests.dev_update._execute_helpers import FakeRunner
from tests.dev_update._plan_helpers import probe, record, status
from tests.dev_update._progress_helpers import RecordingProgress
from tests.dev_update._rust_tools_helpers import install_tools, restricted_env


def _core_plan(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> DevUpdatePlan:
    """Plan an update whose only change is an editable core behind upstream."""
    host_root = tmp_path / "sase"
    host_root.mkdir()
    monkeypatch.setattr(plan_mod, "fetch_git_upstream", lambda _status: None)
    monkeypatch.setattr(
        plan_mod, "classify_git_upstream", lambda _root: status("/repo")
    )
    monkeypatch.setattr(plan_mod, "probe_git_metadata_at_ref", probe)
    return plan_dev_update(
        [record("sase-core-rs", role="core", source_root="/repo")],
        host_record=record("sase", role="host", source_root=str(host_root)),
        tool_python="/tool/bin/python",
    )


class _RealJustRunner(FakeRunner):
    """Fake every command except ``just``, which really runs."""

    def __call__(
        self,
        argv: Sequence[str],
        *,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> DevCommandResult:
        result = super().__call__(argv, cwd=cwd, env=env, timeout=timeout)
        if Path(argv[0]).name != "just":
            return result
        return run_dev_update_command(argv, cwd=cwd, env=env, timeout=30)


def test_prebuild_miss_rebuilds_with_tools_only_in_cargo_bin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path_dir, cargo_bin = restricted_env(monkeypatch, tmp_path)
    install_tools(path_dir, "uv")
    install_tools(cargo_bin, "just", "cargo")

    plan = _core_plan(monkeypatch, tmp_path)
    prebuild, rebuild = plan.reconcile_steps[:2]
    assert rebuild.command == (str(cargo_bin / "just"), "rust-dev-install-uv-tool")
    for step in (prebuild, rebuild):
        assert step.env is not None
        assert step.env["PATH"] == f"{path_dir}:{cargo_bin}"

    result = execute_dev_update(plan, run=_RealJustRunner())

    assert result.rust_prebuild.hit is False
    executed = next(c for c in result.commands if c.command == rebuild.command)
    assert (executed.returncode, executed.stderr) == (0, "")
    assert executed.stdout.splitlines() == [
        str(cargo_bin / "just"),
        str(path_dir / "uv"),
        str(cargo_bin / "cargo"),
        "nested just ran",
    ]
    assert [outcome.status for outcome in result.outcomes] == ["updated"]


@pytest.mark.parametrize("missing", ["just", "uv", "cargo"])
def test_missing_tool_fails_before_any_command_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, missing: str
) -> None:
    _path_dir, cargo_bin = restricted_env(monkeypatch, tmp_path)
    install_tools(cargo_bin, *({"just", "uv", "cargo"} - {missing}))

    plan = _core_plan(monkeypatch, tmp_path)
    assert plan.actionable_roots
    assert plan.reconcile_steps[1].available is False

    runner = FakeRunner()
    progress = RecordingProgress()
    result = execute_dev_update(plan, run=runner, progress=progress)

    assert runner.calls == []
    assert result.commands == ()
    assert result.changed is False
    assert [outcome.status for outcome in result.outcomes] == ["failed"]
    assert f"`{missing}` not found" in result.outcomes[0].reason
    assert progress.finishes("reconcile:1") == [
        ("finish", "reconcile:1", "failed", result.outcomes[0].reason)
    ]


def test_ordinary_path_is_passed_through_unchanged(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path_dir, cargo_bin = restricted_env(monkeypatch, tmp_path)
    install_tools(path_dir, "just", "uv", "cargo")
    install_tools(cargo_bin, "just", "cargo")
    ordinary = f"/opt/first:{path_dir}:/usr/bin"
    monkeypatch.setenv("PATH", ordinary)

    tools = resolve_rust_rebuild_tools()

    assert tools.command == (str(path_dir / "just"), "rust-dev-install-uv-tool")
    assert tools.path == ordinary
    assert tools.missing_reason is None


@pytest.mark.parametrize("has_cargo", [True, False])
def test_stale_core_restore_uses_cargo_bin_and_keeps_wheel_without_cargo(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, has_cargo: bool
) -> None:
    path_dir, cargo_bin = restricted_env(monkeypatch, tmp_path)
    install_tools(path_dir, "uv")
    install_tools(cargo_bin, "just", *(["cargo"] if has_cargo else []))
    monkeypatch.delenv("SASE_CORE_DIR", raising=False)
    host_root = tmp_path / "sase"
    core_root = tmp_path / "sase-core"
    host_root.mkdir()
    core_root.mkdir()
    (core_root / "Cargo.toml").write_text(
        '[workspace.package]\nversion = "0.5.0"\n', encoding="utf-8"
    )
    monkeypatch.setattr(plan_mod, "fetch_git_upstream", lambda _status: None)
    monkeypatch.setattr(
        plan_mod,
        "classify_git_upstream",
        lambda _root: status(str(host_root), behind=0),
    )
    monkeypatch.setattr(plan_mod, "probe_git_metadata_at_ref", probe)
    host = record("sase", role="host", source_root=str(host_root))

    plan = plan_dev_update(
        [host],
        host_record=host,
        stale_core_record=record(
            "sase-core-rs", role="core", source_root=None, install_type="wheel"
        ),
    )

    core = next(pkg for pkg in plan.packages if pkg.record.role == "core")
    if has_cargo:
        assert core.status == "actionable"
        assert plan.reconcile_steps[1].available is True
    else:
        assert core.status == "skipped"
        assert "cargo is not available" in core.reason
        assert plan.reconcile_steps == ()
