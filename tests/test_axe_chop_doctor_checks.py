"""Tests for AXE job diagnostics, reports, and rendering."""

from __future__ import annotations

from io import StringIO
from pathlib import Path

import pytest
from rich.console import Console

from sase.axe._config_types import AxeConfigDiagnostic
from sase.axe.chop_doctor import ChopCheck, ChopDoctorReport, build_chop_doctor_report
from sase.axe.chop_inventory import collect_chop_inventory
from sase.axe.config import AxeConfig, AxeConfigError, ChopConfig, LumberjackConfig
from tests._axe_chop_doctor_helpers import (
    config_with_missing_chop,
    make_executable,
    report_for_config,
)


def test_build_chop_checks_errors_on_missing_configured_chop() -> None:
    report = report_for_config(config_with_missing_chop())

    assert report.status == "ERROR"
    assert any(
        check.status == "ERROR" and "cannot be resolved" in check.summary
        for check in report.checks
    )


def test_build_chop_checks_errors_on_unknown_trigger_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    make_executable(scripts_dir / "audit")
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

    report = report_for_config(config)

    check = next(
        item for item in report.checks if item.id.startswith("declarative_chop:")
    )
    assert check.status == "ERROR"
    assert "missing" in " ".join(check.details)


def test_build_chop_checks_errors_on_unreadable_fs_trigger_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    make_executable(scripts_dir / "hook_checks")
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

    report = report_for_config(config)

    check = next(
        item for item in report.checks if item.id.startswith("declarative_chop:")
    )
    assert check.status == "ERROR"
    assert "permission denied" in " ".join(check.details)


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
            AxeConfigDiagnostic(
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
    from sase.diagnostics import DiagnosticRegistry
    from sase.doctor.checks_axe import axe_check_specs
    from sase.doctor.runner import DoctorContext

    inventory = collect_chop_inventory(config_with_missing_chop())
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

    context = DoctorContext(
        cwd=tmp_path,
        project=None,
        sase_home=tmp_path / ".sase",
        verbose=True,
    )
    (check,) = DiagnosticRegistry(axe_check_specs(context)).run(("axe.jobs",))

    rendered = "\n".join((*check.details, *check.next_steps))
    assert "configured_chop:hooks:chop-test" in rendered
    assert "/tmp/sase_chop_test" in rendered
    assert "/tmp/sase_job_test" not in rendered
    assert "axe.routines.hooks.jobs" not in rendered
    structured = check.data["checks"][0]
    structured_details = "\n".join(structured["details"])
    assert "axe.lumberjacks.hooks.chops[0].script" in structured_details
    assert "/tmp/sase_job_test" not in structured_details


def test_render_chop_doctor_has_sections_and_no_traceback() -> None:
    from sase.axe.chop_render import render_chop_doctor

    report = report_for_config(config_with_missing_chop())
    output = StringIO()
    console = Console(file=output, force_terminal=False, color_system=None, width=140)

    render_chop_doctor(report, console=console)

    text = output.getvalue()
    assert "Job Doctor" in text
    assert "Checks" in text
    assert "Configured Jobs" in text
    assert "Traceback" not in text
