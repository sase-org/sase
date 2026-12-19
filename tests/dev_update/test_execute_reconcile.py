"""Tests for dev-update reconciliation and package restoration."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.dev_update import prebuild
from sase.dev_update.execute import execute_dev_update
from sase.dev_update.models import DevCommandResult, DevReconcileStep, DevUpdatePlan
from tests.dev_update._execute_helpers import (
    FakeRunner,
    SequenceRunner,
    package,
    plan,
    stale_core_package,
)


def test_execute_dev_update_missing_reconcile_step_fails_after_merge() -> None:
    step = DevReconcileStep(
        kind="uv_tool_install",
        label="Reinstall uv-tool editable Python packages",
        command=(),
        reason="uv tool receipt unavailable",
    )

    result = execute_dev_update(plan(reconcile=(step,)), run=FakeRunner())

    assert result.changed is True
    assert result.outcomes[0].status == "failed"
    assert result.outcomes[0].reason == "uv tool receipt unavailable"


def test_execute_dev_update_repairs_failed_core_health_check() -> None:
    rust_step = DevReconcileStep(
        kind="rust_dev_install",
        label="Rebuild Rust dev artifacts into the uv-tool venv",
        command=("just", "rust-dev-install-uv-tool"),
        cwd="/repo",
    )
    health_command = (
        "/tool/bin/python",
        "-c",
        "import importlib.metadata as m; import sase_core_rs; "
        "print(m.version('sase-core-rs'))",
    )
    repair_command = (
        "uv",
        "pip",
        "install",
        "--python",
        "/tool/bin/python",
        "--force-reinstall",
        "sase-core-rs<0.4.0,>=0.3.2",
    )
    health_step = DevReconcileStep(
        kind="rust_health_check",
        label="Verify sase-core-rs imports in the uv-tool venv",
        command=health_command,
        repair_command=repair_command,
        repair_label="Restore published sase-core-rs wheel",
    )
    runner = SequenceRunner(
        {
            ("just", "rust-dev-install-uv-tool"): [
                DevCommandResult(1, stderr="maturin failed")
            ],
            health_command: [
                DevCommandResult(1, stderr="No module named sase_core_rs"),
                DevCommandResult(0, stdout="0.3.7\n"),
            ],
        }
    )

    result = execute_dev_update(plan(reconcile=(rust_step, health_step)), run=runner)

    assert result.changed is True
    assert result.outcomes[0].status == "failed"
    assert "maturin failed" in result.outcomes[0].reason
    assert "environment restored to published sase-core-rs 0.3.7" in (
        result.outcomes[0].reason
    )
    reconcile_commands = [
        (command.label, command.returncode)
        for command in result.commands
        if not command.label.startswith("git ")
    ]
    assert reconcile_commands == [
        ("Rebuild Rust dev artifacts into the uv-tool venv", 1),
        ("Verify sase-core-rs imports in the uv-tool venv", 1),
        ("Restore published sase-core-rs wheel", 0),
        ("Verify sase-core-rs imports in the uv-tool venv after repair", 0),
    ]


def _binding_steps() -> tuple[DevReconcileStep, DevReconcileStep]:
    health = DevReconcileStep(
        kind="rust_health_check",
        label="Verify sase-core-rs imports in the uv-tool venv",
        command=("/tool/bin/python", "-c", "import sase_core_rs"),
    )
    binding = DevReconcileStep(
        kind="rust_binding_check",
        label="Verify sase-core-rs exposes the bindings sase requires",
        command=("/host/.venv/bin/python", "/host/tools/check_sase_core_rs_bindings"),
    )
    return health, binding


def test_execute_dev_update_binding_check_passes_and_reports_verified() -> None:
    health, binding = _binding_steps()
    runner = SequenceRunner(
        {
            health.command: [DevCommandResult(0)],
            binding.command: [DevCommandResult(0)],
        }
    )

    result = execute_dev_update(plan(reconcile=(health, binding)), run=runner)

    assert result.core_bindings_verified is True
    assert binding.command in [call[0] for call in runner.calls]
    assert result.outcomes[0].status == "updated"


def test_execute_dev_update_binding_check_failure_is_final_and_keeps_stderr_tail() -> (
    None
):
    health, binding = _binding_steps()
    runner = SequenceRunner(
        {
            health.command: [DevCommandResult(0)],
            binding.command: [
                DevCommandResult(
                    1,
                    stderr="\n".join(
                        [f"diagnostic {index}" for index in range(24)]
                        + ["missing binding: argument_list_continuation_edit"]
                    ),
                )
            ],
        }
    )

    result = execute_dev_update(plan(reconcile=(health, binding)), run=runner)

    assert result.core_bindings_verified is False
    assert result.outcomes[0].status == "failed"
    assert (
        "missing binding: argument_list_continuation_edit" in result.outcomes[0].reason
    )
    assert "Restore published sase-core-rs wheel" not in [
        command.label for command in result.commands
    ]


def test_binding_check_runs_when_rebuild_fails_but_extension_imports() -> None:
    build = DevReconcileStep(
        kind="rust_dev_install",
        label="Rebuild Rust dev artifacts into the uv-tool venv",
        command=("just", "rust-dev-install-uv-tool"),
    )
    health, binding = _binding_steps()
    runner = SequenceRunner(
        {
            build.command: [DevCommandResult(1, stderr="maturin failed")],
            health.command: [DevCommandResult(0, stdout="0.5.0\n")],
            binding.command: [DevCommandResult(0)],
        }
    )

    result = execute_dev_update(plan(reconcile=(build, health, binding)), run=runner)

    assert result.core_bindings_verified is True
    assert binding.command in [call[0] for call in runner.calls]
    assert result.outcomes[0].status == "failed"
    assert "maturin failed" in result.outcomes[0].reason


def test_binding_check_is_skipped_when_extension_still_fails_import() -> None:
    health, binding = _binding_steps()
    runner = SequenceRunner(
        {
            health.command: [
                DevCommandResult(1, stderr="No module named sase_core_rs")
            ],
        }
    )

    result = execute_dev_update(plan(reconcile=(health, binding)), run=runner)

    assert result.core_bindings_verified is None
    assert binding.command not in [call[0] for call in runner.calls]
    assert result.outcomes[0].status == "failed"


def test_execute_dev_update_runs_unified_rust_install_before_core_health_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PATH", "/sentinel/bin")
    rust_step = DevReconcileStep(
        kind="rust_dev_install",
        label="Rebuild Rust dev artifacts into the uv-tool venv",
        command=("just", "rust-dev-install-uv-tool"),
        cwd="/host",
        env={"SASE_RUST_DEV_PROFILE": "release", "SASE_RUSTC_PRIORITY": "high"},
    )
    health_step = DevReconcileStep(
        kind="rust_health_check",
        label="Verify sase-core-rs imports in the uv-tool venv",
        command=("/tool/bin/python", "-c", "import sase_core_rs"),
    )
    runner = FakeRunner()

    result = execute_dev_update(
        plan(reconcile=(rust_step, health_step)),
        run=runner,
    )

    assert result.changed is True
    assert result.outcomes[0].status == "updated"
    reconcile_commands = [
        (command.label, command.cwd, command.returncode)
        for command in result.commands
        if not command.label.startswith("git ")
    ]
    assert reconcile_commands == [
        ("Rebuild Rust dev artifacts into the uv-tool venv", "/host", 0),
        ("Verify sase-core-rs imports in the uv-tool venv", None, 0),
    ]
    just_env_calls = [
        call
        for call in runner.env_calls
        if call[0] == ("just", "rust-dev-install-uv-tool")
    ]
    assert len(just_env_calls) == 1
    assert just_env_calls[0][1] == Path("/host")
    just_env = just_env_calls[0][2]
    assert just_env is not None
    assert just_env["SASE_RUST_DEV_PROFILE"] == "release"
    assert just_env["SASE_RUSTC_PRIORITY"] == "high"
    assert just_env["PATH"] == "/sentinel/bin"


def test_execute_dev_update_gives_runner_a_complete_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PATH", "/sentinel/bin")
    env_step = DevReconcileStep(
        kind="uv_tool_install",
        label="Run command with env overlay",
        command=("env-bearing-command",),
        env={"SASE_RUST_DEV_PROFILE": "release"},
    )
    inherit_step = DevReconcileStep(
        kind="uv_tool_install",
        label="Run command with inherited env",
        command=("inherit-command",),
    )
    runner = FakeRunner()

    result = execute_dev_update(
        plan(reconcile=(env_step, inherit_step)),
        run=runner,
    )

    assert result.changed is True
    assert result.outcomes[0].status == "updated"
    env_by_command = {command: env for command, _cwd, env in runner.env_calls}
    overlay_env = env_by_command[("env-bearing-command",)]
    assert overlay_env is not None
    assert overlay_env["SASE_RUST_DEV_PROFILE"] == "release"
    assert overlay_env["PATH"] == "/sentinel/bin"
    assert env_by_command[("inherit-command",)] is None


def test_execute_dev_update_forwards_a_step_timeout_override() -> None:
    build_step = DevReconcileStep(
        kind="rust_dev_install",
        label="Rebuild Rust dev artifacts into the uv-tool venv",
        command=("just", "rust-dev-install-uv-tool"),
        timeout_seconds=3600.0,
    )
    quick_step = DevReconcileStep(
        kind="uv_tool_install",
        label="Reinstall uv-tool editable Python packages",
        command=("uv", "tool", "install"),
    )
    runner = FakeRunner()

    result = execute_dev_update(
        plan(reconcile=(build_step, quick_step)),
        run=runner,
    )

    assert result.changed is True
    timeout_by_command = dict(runner.timeout_calls)
    assert timeout_by_command[("just", "rust-dev-install-uv-tool")] == 3600.0
    assert timeout_by_command[("uv", "tool", "install")] is None


def test_execute_dev_update_prebuild_hit_skips_slow_rust_build() -> None:
    prebuild_command = ("python", "-m", "sase.dev_update.prebuild", "consume")
    rust_command = ("just", "rust-dev-install-uv-tool")
    prebuild_step = DevReconcileStep(
        kind="rust_prebuild_install",
        label="Install prebuilt Rust dev artifacts into the uv-tool venv",
        command=prebuild_command,
        cwd="/host",
    )
    rust_step = DevReconcileStep(
        kind="rust_dev_install",
        label="Rebuild Rust dev artifacts into the uv-tool venv",
        command=rust_command,
        cwd="/host",
    )
    health_step = DevReconcileStep(
        kind="rust_health_check",
        label="Verify sase-core-rs imports in the uv-tool venv",
        command=("/tool/bin/python", "-c", "import sase_core_rs"),
    )
    runner = FakeRunner(
        responses={
            prebuild_command: DevCommandResult(
                0,
                stdout=prebuild._outcome_marker(  # noqa: SLF001
                    prebuild._RustPrebuildConsumeOutcome(  # noqa: SLF001
                        True,
                        "hit",
                        set_key="cache-key",
                    )
                ),
            )
        }
    )

    result = execute_dev_update(
        plan(reconcile=(prebuild_step, rust_step, health_step)),
        run=runner,
    )

    assert result.rust_prebuild.attempted is True
    assert result.rust_prebuild.hit is True
    assert result.rust_prebuild.reason == "hit"
    assert rust_command not in [call[0] for call in runner.calls]
    reconcile_commands = [
        command.label
        for command in result.commands
        if not command.label.startswith("git ")
    ]
    assert reconcile_commands == [
        "Install prebuilt Rust dev artifacts into the uv-tool venv",
        "Verify sase-core-rs imports in the uv-tool venv",
    ]


def test_execute_dev_update_prebuild_miss_falls_back_to_rust_build() -> None:
    prebuild_command = ("python", "-m", "sase.dev_update.prebuild", "consume")
    rust_command = ("just", "rust-dev-install-uv-tool")
    prebuild_step = DevReconcileStep(
        kind="rust_prebuild_install",
        label="Install prebuilt Rust dev artifacts into the uv-tool venv",
        command=prebuild_command,
        cwd="/host",
    )
    rust_step = DevReconcileStep(
        kind="rust_dev_install",
        label="Rebuild Rust dev artifacts into the uv-tool venv",
        command=rust_command,
        cwd="/host",
    )
    health_step = DevReconcileStep(
        kind="rust_health_check",
        label="Verify sase-core-rs imports in the uv-tool venv",
        command=("/tool/bin/python", "-c", "import sase_core_rs"),
    )
    runner = FakeRunner(
        responses={
            prebuild_command: DevCommandResult(
                0,
                stdout=prebuild._outcome_marker(  # noqa: SLF001
                    prebuild._RustPrebuildConsumeOutcome(  # noqa: SLF001
                        False,
                        "commit-mismatch",
                    )
                ),
            )
        }
    )

    result = execute_dev_update(
        plan(reconcile=(prebuild_step, rust_step, health_step)),
        run=runner,
    )

    assert result.rust_prebuild.attempted is True
    assert result.rust_prebuild.hit is False
    assert result.rust_prebuild.reason == "commit-mismatch"
    assert rust_command in [call[0] for call in runner.calls]


def test_execute_dev_update_legacy_prebuild_nonzero_miss_still_falls_back() -> None:
    prebuild_command = ("python", "-m", "sase.dev_update.prebuild", "consume")
    rust_command = ("just", "rust-dev-install-uv-tool")
    prebuild_step = DevReconcileStep(
        kind="rust_prebuild_install",
        label="Install prebuilt Rust dev artifacts into the uv-tool venv",
        command=prebuild_command,
        cwd="/host",
    )
    rust_step = DevReconcileStep(
        kind="rust_dev_install",
        label="Rebuild Rust dev artifacts into the uv-tool venv",
        command=rust_command,
        cwd="/host",
    )
    health_step = DevReconcileStep(
        kind="rust_health_check",
        label="Verify sase-core-rs imports in the uv-tool venv",
        command=("/tool/bin/python", "-c", "import sase_core_rs"),
    )
    runner = FakeRunner(
        responses={
            prebuild_command: DevCommandResult(
                1,
                stdout=prebuild._outcome_marker(  # noqa: SLF001
                    prebuild._RustPrebuildConsumeOutcome(  # noqa: SLF001
                        False,
                        "commit-mismatch",
                    )
                ),
            )
        }
    )

    result = execute_dev_update(
        plan(reconcile=(prebuild_step, rust_step, health_step)),
        run=runner,
    )

    assert result.rust_prebuild.attempted is True
    assert result.rust_prebuild.hit is False
    assert result.rust_prebuild.reason == "commit-mismatch"
    assert rust_command in [call[0] for call in runner.calls]


def test_execute_dev_update_prebuild_consume_error_falls_back_to_rust_build() -> None:
    prebuild_command = ("python", "-m", "sase.dev_update.prebuild", "consume")
    rust_command = ("just", "rust-dev-install-uv-tool")
    prebuild_step = DevReconcileStep(
        kind="rust_prebuild_install",
        label="Install prebuilt Rust dev artifacts into the uv-tool venv",
        command=prebuild_command,
        cwd="/host",
    )
    rust_step = DevReconcileStep(
        kind="rust_dev_install",
        label="Rebuild Rust dev artifacts into the uv-tool venv",
        command=rust_command,
        cwd="/host",
    )
    health_step = DevReconcileStep(
        kind="rust_health_check",
        label="Verify sase-core-rs imports in the uv-tool venv",
        command=("/tool/bin/python", "-c", "import sase_core_rs"),
    )
    runner = FakeRunner(
        responses={
            prebuild_command: DevCommandResult(
                1,
                stdout=prebuild._outcome_marker(  # noqa: SLF001
                    prebuild._RustPrebuildConsumeOutcome(  # noqa: SLF001
                        False,
                        "copy-failure",
                    )
                ),
            )
        }
    )

    result = execute_dev_update(
        plan(reconcile=(prebuild_step, rust_step, health_step)),
        run=runner,
    )

    assert result.rust_prebuild.attempted is True
    assert result.rust_prebuild.hit is False
    assert result.rust_prebuild.reason == "copy-failure"
    assert rust_command in [call[0] for call in runner.calls]


def test_execute_dev_update_prebuild_missing_marker_falls_back_to_rust_build() -> None:
    prebuild_command = ("python", "-m", "sase.dev_update.prebuild", "consume")
    rust_command = ("just", "rust-dev-install-uv-tool")
    prebuild_step = DevReconcileStep(
        kind="rust_prebuild_install",
        label="Install prebuilt Rust dev artifacts into the uv-tool venv",
        command=prebuild_command,
        cwd="/host",
    )
    rust_step = DevReconcileStep(
        kind="rust_dev_install",
        label="Rebuild Rust dev artifacts into the uv-tool venv",
        command=rust_command,
        cwd="/host",
    )
    health_step = DevReconcileStep(
        kind="rust_health_check",
        label="Verify sase-core-rs imports in the uv-tool venv",
        command=("/tool/bin/python", "-c", "import sase_core_rs"),
    )
    runner = FakeRunner(
        responses={
            prebuild_command: DevCommandResult(
                0,
                stdout="no structured prebuild marker",
            )
        }
    )

    result = execute_dev_update(
        plan(reconcile=(prebuild_step, rust_step, health_step)),
        run=runner,
    )

    assert result.rust_prebuild.attempted is True
    assert result.rust_prebuild.hit is False
    assert result.rust_prebuild.reason == "stamp-missing"
    assert rust_command in [call[0] for call in runner.calls]


def test_execute_dev_update_no_actionable_roots_returns_skips() -> None:
    update_plan = DevUpdatePlan(
        packages=(package("sase", status="skipped"),),
        roots=(),
        reconcile_steps=(),
    )

    result = execute_dev_update(update_plan, run=FakeRunner())

    assert result.changed is False
    assert result.outcomes[0].status == "skipped"


def test_execute_dev_update_runs_core_restore_without_actionable_roots() -> None:
    step = DevReconcileStep(
        kind="rust_dev_install",
        label="Rebuild Rust dev artifacts into the uv-tool venv",
        command=("just", "rust-dev-install-uv-tool"),
        cwd="/host",
    )
    update_plan = DevUpdatePlan(
        packages=(package("sase", status="skipped"), stale_core_package()),
        roots=(),
        reconcile_steps=(step,),
    )
    runner = FakeRunner()

    result = execute_dev_update(update_plan, run=runner)

    assert runner.calls == [(("just", "rust-dev-install-uv-tool"), Path("/host"))]
    assert result.changed is True
    statuses = {outcome.record.name: outcome.status for outcome in result.outcomes}
    assert statuses == {"sase-core-rs": "updated", "sase": "skipped"}
    core_outcome = next(
        outcome for outcome in result.outcomes if outcome.record.name == "sase-core-rs"
    )
    assert core_outcome.old_version == "0.4.1"
    assert core_outcome.new_version == "0.5.0"


def test_execute_dev_update_core_restore_failure_reports_failed_core() -> None:
    step = DevReconcileStep(
        kind="rust_dev_install",
        label="Rebuild Rust dev artifacts into the uv-tool venv",
        command=("just", "rust-dev-install-uv-tool"),
        cwd="/host",
    )
    update_plan = DevUpdatePlan(
        packages=(stale_core_package(),),
        roots=(),
        reconcile_steps=(step,),
    )
    runner = FakeRunner(
        responses={
            ("just", "rust-dev-install-uv-tool"): DevCommandResult(
                1, stderr="cargo build failed"
            )
        }
    )

    result = execute_dev_update(update_plan, run=runner)

    assert result.changed is True
    assert result.outcomes[0].status == "failed"
    assert "cargo build failed" in result.outcomes[0].reason
