"""Shared setup for AXE job doctor tests."""

from __future__ import annotations

import stat
from pathlib import Path

from sase.axe.chop_doctor import ChopDoctorReport, build_chop_doctor_report
from sase.axe.chop_inventory import collect_chop_inventory
from sase.axe.config import AxeConfig, ChopConfig, LumberjackConfig


def make_executable(path: Path) -> None:
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    mode = path.stat().st_mode
    path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def config_with_missing_chop() -> AxeConfig:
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


def report_for_config(config: AxeConfig) -> ChopDoctorReport:
    return build_chop_doctor_report(
        inventory=collect_chop_inventory(config),
        which_fn=lambda _: None,
    )
