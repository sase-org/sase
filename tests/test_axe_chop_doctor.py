"""Tests for AXE job diagnostics and the ``sase axe job`` CLI handlers."""

from __future__ import annotations

import argparse
import json
import stat
from io import StringIO
from pathlib import Path

import pytest
from rich.console import Console

from sase.axe import cli
from sase.axe.chop_doctor import (
    ChopCheck,
    ChopDoctorReport,
    _aggregate_chop_status,
    _build_chop_checks,
    build_chop_doctor_report,
)
from sase.axe.chop_inventory import collect_chop_inventory
from sase.axe.config import (
    AxeConfig,
    _AxeConfigDiagnostic,
    AxeConfigError,
    ChopConfig,
    LumberjackConfig,
)


def _make_executable(path: Path) -> None:
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    mode = path.stat().st_mode
    path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _point_home(monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))


def _enable_telegram(home: Path) -> None:
    flag = home / ".sase" / "telegram_is_enabled"
    flag.parent.mkdir(parents=True, exist_ok=True)
    flag.touch()


def _point_python_bin(monkeypatch: pytest.MonkeyPatch, python_bin: Path) -> None:
    python_bin.mkdir(parents=True)
    (python_bin / "python").write_text("", encoding="utf-8")
    monkeypatch.setattr(
        "sase.axe.chop_inventory.sys.executable", str(python_bin / "python")
    )
    monkeypatch.setenv("PATH", "")


def _config_with_missing_chop() -> AxeConfig:
    return AxeConfig(
        lumberjacks={
            "hooks": LumberjackConfig(
                name="hooks",
                description="Run hook doctor checks",
                interval=10,
                chops=[ChopConfig(name="missing", description="")],
            )
        }
    )


# --- chop doctor model ---


def test_build_chop_checks_errors_on_missing_configured_chop() -> None:
    inventory = collect_chop_inventory(_config_with_missing_chop())

    checks = _build_chop_checks(inventory, which_fn=lambda _: None)

    assert _aggregate_chop_status(checks) == "ERROR"
    assert any(
        check.status == "ERROR" and "cannot be resolved" in check.summary
        for check in checks
    )


def test_build_chop_checks_errors_on_unknown_trigger_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    _make_executable(scripts_dir / "audit")
    config = AxeConfig(
        chop_script_dirs=[str(scripts_dir)],
        lumberjacks={
            "checks": LumberjackConfig(
                name="checks",
                description="Run chop doctor checks",
                interval=10,
                chops=[
                    ChopConfig(
                        name="audit",
                        description="",
                        trigger={
                            "provider": "git.commits_since",
                            "project": "missing",
                            "threshold": 10,
                        },
                    )
                ],
            )
        },
    )
    monkeypatch.setattr(
        "sase.axe.chop_doctor.check_chop_trigger_runtime",
        lambda _: "project ref 'missing' does not match a registered SASE project",
    )

    checks = _build_chop_checks(collect_chop_inventory(config), which_fn=lambda _: None)

    check = next(item for item in checks if item.id.startswith("declarative_chop:"))
    assert check.status == "ERROR"
    assert "missing" in " ".join(check.details)


def test_build_chop_checks_errors_on_unreadable_fs_trigger_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    _make_executable(scripts_dir / "hook_checks")
    config = AxeConfig(
        chop_script_dirs=[str(scripts_dir)],
        lumberjacks={
            "hooks": LumberjackConfig(
                name="hooks",
                description="Run chop doctor checks",
                interval=5,
                chops=[
                    ChopConfig(
                        name="hook_checks",
                        description="",
                        trigger={
                            "provider": "fs",
                            "paths": [str(tmp_path / "watched")],
                            "max_quiet": "60s",
                        },
                    )
                ],
            )
        },
    )
    monkeypatch.setattr(
        "sase.axe.chop_doctor.check_chop_trigger_runtime",
        lambda chop: (
            "fs trigger paths could not be read: permission denied"
            if chop.trigger.get("provider") == "fs"
            else None
        ),
    )

    checks = _build_chop_checks(collect_chop_inventory(config), which_fn=lambda _: None)

    check = next(item for item in checks if item.id.startswith("declarative_chop:"))
    assert check.status == "ERROR"
    assert "permission denied" in " ".join(check.details)


def test_build_chop_checks_warns_on_unconfigured_telegram(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    python_bin = tmp_path / "venv" / "bin"
    _point_python_bin(monkeypatch, python_bin)
    _make_executable(python_bin / "sase_chop_tg_inbound")

    _point_home(monkeypatch, tmp_path)
    monkeypatch.delenv("SASE_TELEGRAM_BOT_CHAT_ID", raising=False)
    monkeypatch.delenv("SASE_TELEGRAM_BOT_USERNAME", raising=False)
    monkeypatch.delenv("SASE_TELEGRAM_BOT_TOKEN", raising=False)

    inventory = collect_chop_inventory(AxeConfig())
    checks = _build_chop_checks(inventory, which_fn=lambda _: None)

    statuses = {check.id: check.status for check in checks}
    assert statuses["available_unconfigured_chops"] == "WARN"
    assert statuses["telegram_env"] == "WARN"
    assert statuses["telegram_bot_token"] == "WARN"
    assert statuses["telegram_entrypoints"] == "WARN"
    entrypoint_check = next(
        check for check in checks if check.id == "telegram_entrypoints"
    )
    assert "sase_job_tg_inbound" in entrypoint_check.next_steps[0]
    assert _aggregate_chop_status(checks) == "WARN"


def test_build_chop_checks_accepts_canonical_telegram_job_entrypoint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    python_bin = tmp_path / "venv" / "bin"
    _point_python_bin(monkeypatch, python_bin)
    _make_executable(python_bin / "sase_job_tg_inbound")
    _point_home(monkeypatch, tmp_path)

    inventory = collect_chop_inventory(AxeConfig())
    checks = _build_chop_checks(inventory, which_fn=lambda _: None)

    entrypoint_check = next(
        check for check in checks if check.id == "telegram_entrypoints"
    )
    assert entrypoint_check.status == "OK"
    assert "sase_job_tg_inbound" in entrypoint_check.details[0]


def test_build_chop_checks_dedupes_telegram_job_and_legacy_aliases(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    python_bin = tmp_path / "venv" / "bin"
    _point_python_bin(monkeypatch, python_bin)
    job_script = python_bin / "sase_job_tg_inbound"
    _make_executable(job_script)
    (python_bin / "sase_chop_tg_inbound").symlink_to(job_script)
    _point_home(monkeypatch, tmp_path)

    inventory = collect_chop_inventory(AxeConfig())
    available = [script.name for script in inventory.available_scripts]
    checks = _build_chop_checks(inventory, which_fn=lambda _: None)

    assert available.count("sase_job_tg_inbound") == 1
    assert "sase_chop_tg_inbound" not in available
    entrypoint_check = next(
        check for check in checks if check.id == "telegram_entrypoints"
    )
    assert entrypoint_check.status == "OK"
    assert "sase_chop_tg_inbound" not in entrypoint_check.details[0]


def test_build_chop_checks_accepts_telegram_chop_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    python_bin = tmp_path / "venv" / "bin"
    _point_python_bin(monkeypatch, python_bin)
    _make_executable(python_bin / "sase_chop_tg_inbound")
    _point_home(monkeypatch, tmp_path)
    monkeypatch.delenv("SASE_TELEGRAM_BOT_CHAT_ID", raising=False)
    monkeypatch.delenv("SASE_TELEGRAM_BOT_USERNAME", raising=False)
    monkeypatch.delenv("SASE_TELEGRAM_BOT_TOKEN", raising=False)

    config = AxeConfig(
        lumberjacks={
            "telegram": LumberjackConfig(
                name="telegram",
                description="Run Telegram doctor checks",
                interval=10,
                chops=[
                    ChopConfig(
                        name="tg_inbound",
                        description="",
                        env={
                            "SASE_TELEGRAM_BOT_CHAT_ID": "123",
                            "SASE_TELEGRAM_BOT_USERNAME": "sase_bot",
                        },
                    )
                ],
            )
        }
    )

    checks = _build_chop_checks(collect_chop_inventory(config), which_fn=lambda _: None)

    statuses = {check.id: check.status for check in checks}
    assert statuses["telegram_env"] == "OK"
    assert statuses["telegram_bot_token"] == "WARN"


@pytest.mark.parametrize(
    ("machine", "status"),
    [("athena", "OK"), ("work_laptop", "OK"), ("mac", "WARN"), (None, "WARN")],
)
def test_build_chop_checks_knows_the_telegram_group(
    machine: str | None,
    status: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The group replaces the chat environment only on a machine it lists."""
    python_bin = tmp_path / "venv" / "bin"
    _point_python_bin(monkeypatch, python_bin)
    _make_executable(python_bin / "sase_job_tg_outbound")
    _point_home(monkeypatch, tmp_path)
    monkeypatch.delenv("SASE_TELEGRAM_BOT_CHAT_ID", raising=False)
    monkeypatch.delenv("SASE_TELEGRAM_BOT_USERNAME", raising=False)
    group = {
        "chat_id": "-1001234567890",
        "owner_id": "1234567890",
        "default": "athena",
        "machines": {
            "athena": {"bot": "sase_athena_bot"},
            "mac": {"bot": "sase_mac_bot", "machine_name": "work_laptop"},
        },
    }
    monkeypatch.setattr(
        "sase.axe.chop_doctor.load_merged_config",
        lambda: {"telegram": {"group": group}},
    )
    monkeypatch.setattr("sase.axe.chop_doctor.get_machine_name", lambda: machine)

    checks = _build_chop_checks(
        collect_chop_inventory(AxeConfig()), which_fn=lambda _: None
    )

    check = next(check for check in checks if check.id == "telegram_env")
    assert check.status == status
    assert ("telegram.group" in check.summary) is (status == "OK")


def test_build_chop_checks_accepts_telegram_token_from_chop_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    python_bin = tmp_path / "venv" / "bin"
    _point_python_bin(monkeypatch, python_bin)
    _make_executable(python_bin / "sase_chop_tg_inbound")
    _point_home(monkeypatch, tmp_path)
    monkeypatch.delenv("SASE_TELEGRAM_BOT_TOKEN", raising=False)

    config = AxeConfig(
        lumberjacks={
            "telegram": LumberjackConfig(
                name="telegram",
                description="Run Telegram doctor checks",
                interval=10,
                chops=[
                    ChopConfig(
                        name="tg_inbound",
                        description="",
                        env={"SASE_TELEGRAM_BOT_TOKEN": "token"},
                    )
                ],
            )
        }
    )

    checks = _build_chop_checks(collect_chop_inventory(config), which_fn=lambda _: None)

    token_check = next(check for check in checks if check.id == "telegram_bot_token")
    assert token_check.status == "OK"
    assert "SASE_TELEGRAM_BOT_TOKEN" in token_check.summary


def test_build_chop_checks_accepts_telegram_token_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    python_bin = tmp_path / "venv" / "bin"
    _point_python_bin(monkeypatch, python_bin)
    _make_executable(python_bin / "sase_chop_tg_inbound")
    _point_home(monkeypatch, tmp_path)
    monkeypatch.delenv("SASE_TELEGRAM_BOT_TOKEN", raising=False)
    token_file = tmp_path / ".sase" / "telegram_bot_token"
    token_file.parent.mkdir()
    token_file.write_text("token\n", encoding="utf-8")
    token_file.chmod(0o600)

    checks = _build_chop_checks(
        collect_chop_inventory(AxeConfig()), which_fn=lambda _: None
    )

    token_check = next(check for check in checks if check.id == "telegram_bot_token")
    assert token_check.status == "OK"
    assert "~/.sase/telegram_bot_token" in token_check.summary


def test_build_chop_checks_errors_when_enabled_configured_and_token_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    python_bin = tmp_path / "venv" / "bin"
    _point_python_bin(monkeypatch, python_bin)
    _make_executable(python_bin / "sase_chop_tg_inbound")
    _point_home(monkeypatch, tmp_path)
    _enable_telegram(tmp_path)
    monkeypatch.delenv("SASE_TELEGRAM_BOT_TOKEN", raising=False)

    config = AxeConfig(
        lumberjacks={
            "telegram": LumberjackConfig(
                name="telegram",
                description="Run Telegram doctor checks",
                interval=10,
                chops=[
                    ChopConfig(
                        name="tg_inbound",
                        description="",
                        env={
                            "SASE_TELEGRAM_BOT_CHAT_ID": "123",
                            "SASE_TELEGRAM_BOT_USERNAME": "sase_bot",
                        },
                    )
                ],
            )
        }
    )

    checks = _build_chop_checks(collect_chop_inventory(config), which_fn=lambda _: None)

    token_check = next(check for check in checks if check.id == "telegram_bot_token")
    assert token_check.status == "ERROR"
    assert "SASE_TELEGRAM_BOT_TOKEN" in token_check.next_steps[0]
    assert _aggregate_chop_status(checks) == "ERROR"


def test_build_chop_doctor_report_no_error_when_all_resolve() -> None:
    report = build_chop_doctor_report(
        inventory=collect_chop_inventory(AxeConfig()),
        which_fn=lambda _: "/usr/bin/pass",
    )

    # No configured script chops are missing, so nothing escalates to ERROR even
    # if unconfigured scripts or Telegram prerequisites raise WARN.
    assert report.status != "ERROR"
    assert all(check.status != "ERROR" for check in report.checks)


def test_build_chop_doctor_report_surfaces_config_validation_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    error = AxeConfigError(
        [
            _AxeConfigDiagnostic(
                code="agent_chop_removed",
                message="agent jobs are no longer supported",
                path="axe.lumberjacks.audits.chops[0].agent",
                layer="overlay:test.yml:/tmp/test.yml",
            )
        ]
    )

    def _raise_config_error() -> AxeConfig:
        raise error

    monkeypatch.setattr("sase.axe.chop_inventory.load_axe_config", _raise_config_error)

    report = build_chop_doctor_report(which_fn=lambda _: None)

    assert report.status == "ERROR"
    config_check = next(
        check for check in report.checks if check.id.startswith("axe_config:")
    )
    assert "axe.lumberjacks.audits.chops[0].agent" in config_check.details[0]
    assert "overlay:test.yml:/tmp/test.yml" in config_check.details[0]


def test_sase_doctor_axe_jobs_does_not_rewrite_exact_values(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.doctor.checks_axe import _check_axe_chops
    from sase.doctor.runner import DoctorContext

    inventory = collect_chop_inventory(_config_with_missing_chop())
    report = ChopDoctorReport(
        status="ERROR",
        inventory=inventory,
        checks=(
            ChopCheck(
                id="configured_chop:hooks:chop-test",
                status="ERROR",
                summary="Configured job script /tmp/sase_chop_test cannot be resolved.",
                details=(
                    "script=/tmp/sase_chop_test",
                    "path=axe.lumberjacks.hooks.chops[0].script",
                ),
                next_steps=(
                    "Fix axe.lumberjacks in /tmp/lumberjack.yml and rerun "
                    "`sase axe job doctor`.",
                ),
            ),
        ),
    )
    monkeypatch.setattr(
        "sase.doctor.checks_axe.build_chop_doctor_report", lambda: report
    )

    check = _check_axe_chops(
        DoctorContext(
            cwd=tmp_path,
            project=None,
            sase_home=tmp_path / ".sase",
            verbose=True,
        )
    )

    rendered = "\n".join((*check.details, *check.next_steps))
    assert "configured_chop:hooks:chop-test" in rendered
    assert "/tmp/sase_chop_test" in rendered
    assert "/tmp/sase_job_test" not in rendered
    assert "axe.routines.hooks.jobs" not in rendered
    structured = check.data["checks"][0]
    structured_details = "\n".join(structured["details"])
    assert "axe.lumberjacks.hooks.chops[0].script" in structured_details
    assert "/tmp/sase_job_test" not in structured_details


# --- sase axe job list handler ---


def test_handle_axe_chop_list_json_has_schema_version(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = AxeConfig(
        lumberjacks={
            "hooks": LumberjackConfig(
                name="hooks",
                description="Run hook inventory checks",
                interval=10,
                chops=[
                    ChopConfig(
                        name="friendly",
                        description="d",
                        script="full_executable",
                    )
                ],
            )
        }
    )
    monkeypatch.setattr(cli, "load_axe_config", lambda: config)

    args = argparse.Namespace(json=True, available=False, verbose=False)
    with pytest.raises(SystemExit) as exc:
        cli.handle_axe_chop_list(args)

    assert exc.value.code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema_version"] == 1
    assert payload["command"] == "list"
    assert "chops" in payload
    assert any(c["name"] == "friendly" for c in payload["chops"]["configured"])


def test_handle_axe_job_list_json_uses_public_contract(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = AxeConfig(
        lumberjacks={
            "hooks": LumberjackConfig(
                name="hooks",
                description="Run hook inventory checks",
                interval=10,
                chops=[ChopConfig(name="friendly", description="")],
            )
        }
    )
    monkeypatch.setattr(cli, "load_axe_config", lambda: config)

    args = argparse.Namespace(
        axe_subcommand="job",
        json=True,
        available=False,
        verbose=False,
    )
    with pytest.raises(SystemExit) as exc:
        cli.handle_axe_chop_list(args)

    assert exc.value.code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema_version"] == 2
    assert payload["command"] == "list"
    assert "jobs" in payload
    assert "chops" not in payload
    configured = payload["jobs"]["configured"]
    assert configured[0]["routine"] == "hooks"
    assert "lumberjack" not in configured[0]


def test_handle_axe_chop_list_json_keeps_per_lumberjack_rows(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A chop name in two lumberjacks yields one configured entry per lumberjack."""
    config = AxeConfig(
        lumberjacks={
            "jack1": LumberjackConfig(
                name="jack1",
                description="Run first shared-chop checks",
                interval=10,
                chops=[ChopConfig(name="shared", description="")],
            ),
            "jack2": LumberjackConfig(
                name="jack2",
                description="Run second shared-chop checks",
                interval=10,
                chops=[ChopConfig(name="shared", description="")],
            ),
        }
    )
    monkeypatch.setattr(cli, "load_axe_config", lambda: config)

    args = argparse.Namespace(json=True, available=False, verbose=False)
    with pytest.raises(SystemExit) as exc:
        cli.handle_axe_chop_list(args)

    assert exc.value.code == 0
    payload = json.loads(capsys.readouterr().out)
    lumberjacks = sorted(
        c["lumberjack"] for c in payload["chops"]["configured"] if c["name"] == "shared"
    )
    assert lumberjacks == ["jack1", "jack2"]


# --- sase axe job doctor handler ---


def test_handle_axe_chop_doctor_exit_one_on_error(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        "sase.axe.chop_doctor.collect_chop_inventory",
        lambda config=None: collect_chop_inventory(_config_with_missing_chop()),
    )

    args = argparse.Namespace(json=True, verbose=False)
    with pytest.raises(SystemExit) as exc:
        cli.handle_axe_chop_doctor(args)

    assert exc.value.code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema_version"] == 1
    assert payload["command"] == "doctor"
    assert payload["status"] == "ERROR"


def test_handle_axe_job_doctor_json_uses_public_contract(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        "sase.axe.chop_doctor.collect_chop_inventory",
        lambda config=None: collect_chop_inventory(_config_with_missing_chop()),
    )

    args = argparse.Namespace(axe_subcommand="job", json=True, verbose=False)
    with pytest.raises(SystemExit) as exc:
        cli.handle_axe_chop_doctor(args)

    assert exc.value.code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema_version"] == 2
    assert payload["command"] == "doctor"
    assert payload["status"] == "ERROR"
    assert "jobs" in payload
    assert "chops" not in payload
    assert payload["checks"][0]["id"].startswith("configured_job:")


def test_handle_axe_job_doctor_json_preserves_exact_legacy_script_path(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = AxeConfig(
        lumberjacks={
            "hooks": LumberjackConfig(
                name="hooks",
                description="Run hook doctor checks",
                interval=10,
                chops=[
                    ChopConfig(
                        name="chop-test",
                        description="",
                        script="/tmp/sase_chop_test",
                    )
                ],
            )
        }
    )
    monkeypatch.setattr(
        "sase.axe.chop_doctor.collect_chop_inventory",
        lambda config_arg=None: collect_chop_inventory(config),
    )
    monkeypatch.setattr(cli, "load_axe_config", lambda: config)

    args = argparse.Namespace(axe_subcommand="job", json=True, verbose=False)
    with pytest.raises(SystemExit) as exc:
        cli.handle_axe_chop_doctor(args)

    assert exc.value.code == 1
    output = capsys.readouterr().out
    payload = json.loads(output)
    assert payload["checks"][0]["summary"] == (
        "Configured job script /tmp/sase_chop_test cannot be resolved."
    )
    assert "script=/tmp/sase_chop_test" in payload["checks"][0]["details"]
    assert "/tmp/sase_job_test" not in output


def test_handle_axe_chop_doctor_exit_zero_when_clean(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sase.axe.chop_doctor.collect_chop_inventory",
        lambda config=None: collect_chop_inventory(AxeConfig()),
    )

    args = argparse.Namespace(json=False, verbose=False)
    with pytest.raises(SystemExit) as exc:
        cli.handle_axe_chop_doctor(args)

    assert exc.value.code == 0


# --- rendering ---


def test_render_chop_doctor_has_sections_and_no_traceback() -> None:
    from sase.axe.chop_render import render_chop_doctor

    report = build_chop_doctor_report(
        inventory=collect_chop_inventory(_config_with_missing_chop()),
        which_fn=lambda _: None,
    )
    output = StringIO()
    console = Console(file=output, force_terminal=False, color_system=None, width=140)

    render_chop_doctor(report, console=console)

    text = output.getvalue()
    assert "Job Doctor" in text
    assert "Checks" in text
    assert "Configured Jobs" in text
    assert "Traceback" not in text
