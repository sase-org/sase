"""Tests for the output and exit codes of the ``sase plan approve`` command."""

from __future__ import annotations

import argparse
from pathlib import Path
from unittest.mock import patch

import pytest

from sase.main.plan_approve_handler import (
    get_tmux_prefix,
    handle_plan_approve_command,
)
from sase.plan_approval_actions import PlanApprovalActionResult
from tests._plan_approve_cli_helpers import (
    append_plan_notification,
    make_response_dir,
    visible_plan_agents,  # noqa: F401 (registers the autouse fixture)
    write_plan_file,
)
from tests.plan_validation_helpers import VALID_TALE_PLAN


def test_tmux_prefix_uses_runtime_neutral_project_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.env_contracts import PROVIDER_PROJECT_DIR_ENV_VARS

    for env_name in PROVIDER_PROJECT_DIR_ENV_VARS:
        monkeypatch.delenv(env_name, raising=False)
    monkeypatch.setenv("CODEX_PROJECT_DIR", str(tmp_path / "codex-project"))
    monkeypatch.delenv("TMUX_PANE", raising=False)

    assert get_tmux_prefix() == "[codex-project]"


def test_plan_approve_cli_renders_validation_schema_and_exits_one(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    response_dir = make_response_dir(tmp_path)
    plan = write_plan_file(tmp_path)
    plan.write_text(VALID_TALE_PLAN, encoding="utf-8")
    append_plan_notification("abcdef12-plan", plan, response_dir)
    args = argparse.Namespace(
        selector="abcdef12",
        kind="epic",
        prompt=None,
        model=None,
    )

    with pytest.raises(SystemExit) as exc_info:
        handle_plan_approve_command(args)

    assert exc_info.value.code == 1
    captured = capsys.readouterr()
    assert "Expected epic frontmatter schema" in captured.err
    assert "Minimal valid epic plan" in captured.err
    assert "Validation failed" in captured.err
    assert not (response_dir / "plan_response.json").exists()


def test_plan_approve_cli_prints_monitor_follow_hint(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = argparse.Namespace(
        selector="abcdef12",
        kind="epic",
        prompt=None,
        model=None,
    )
    result = PlanApprovalActionResult(
        notification_id="abcdef12-plan",
        response_file="plan_response.json",
        response_path=tmp_path / "plan_response.json",
        response_json={"action": "epic"},
        message="Epic approved",
        epic_launch_monitor_id="mon-123",
    )

    with (
        patch(
            "sase.main.plan_approve_cli._approve_plan_from_cli",
            return_value=result,
        ),
        pytest.raises(SystemExit) as exc_info,
    ):
        handle_plan_approve_command(args)

    assert exc_info.value.code == 0
    output = capsys.readouterr().out
    assert "Monitor mon-123" in output
    assert "sase monitor show mon-123 --follow" in output


def test_plan_approve_bad_wait_spec_exits_2_before_resolving_plan(
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = argparse.Namespace(
        selector="abcdef12",
        kind="approve",
        prompt=None,
        model=None,
        wait="time=5m",
    )

    with (
        patch("sase.main.plan_approve_cli.resolve_pending_plan_selector") as resolve,
        pytest.raises(SystemExit) as exc_info,
    ):
        handle_plan_approve_command(args)

    assert exc_info.value.code == 2
    resolve.assert_not_called()
    assert "wait spec does not accept time=" in capsys.readouterr().err


def test_plan_approve_direct_dry_run_does_not_execute(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A non-pending plan uses the direct resolver, but dry runs stay read-only."""
    plan = write_plan_file(tmp_path)
    plan.write_text(VALID_TALE_PLAN, encoding="utf-8")
    args = argparse.Namespace(
        selector=str(plan),
        kind=None,
        prompt=None,
        model=None,
        wait=None,
        dry_run=True,
        project="demo",
    )
    monkeypatch.chdir(tmp_path)

    with (
        patch("sase.main.plan_direct_approval_run.execute_direct_approval") as execute,
        pytest.raises(SystemExit) as exc_info,
    ):
        handle_plan_approve_command(args)

    assert exc_info.value.code == 0
    execute.assert_not_called()
    output = capsys.readouterr().out
    assert "Dry run" in output
    assert "Nothing was changed" in output


def test_plan_approve_rejects_project_for_live_gate(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    response_dir = make_response_dir(tmp_path)
    plan = write_plan_file(tmp_path)
    append_plan_notification("abcdef12-plan", plan, response_dir)
    args = argparse.Namespace(
        selector="abcdef12",
        kind="tale",
        prompt=None,
        model=None,
        wait=None,
        dry_run=False,
        project="demo",
    )

    with pytest.raises(SystemExit) as exc_info:
        handle_plan_approve_command(args)

    assert exc_info.value.code == 2
    assert (
        "only applies to plans without a live approval gate" in capsys.readouterr().err
    )
    assert not (response_dir / "plan_response.json").exists()
