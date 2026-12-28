"""Tests for Telegram job entry points, configuration, and credentials."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.axe.config import AxeConfig, ChopConfig, LumberjackConfig
from tests._axe_chop_doctor_helpers import make_executable, report_for_config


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


def test_build_chop_checks_warns_on_unconfigured_telegram(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    python_bin = tmp_path / "venv" / "bin"
    _point_python_bin(monkeypatch, python_bin)
    make_executable(python_bin / "sase_chop_tg_inbound")

    _point_home(monkeypatch, tmp_path)
    monkeypatch.delenv("SASE_TELEGRAM_BOT_CHAT_ID", raising=False)
    monkeypatch.delenv("SASE_TELEGRAM_BOT_USERNAME", raising=False)
    monkeypatch.delenv("SASE_TELEGRAM_BOT_TOKEN", raising=False)

    report = report_for_config(AxeConfig())

    statuses = {check.id: check.status for check in report.checks}
    assert statuses["available_unconfigured_chops"] == "WARN"
    assert statuses["telegram_env"] == "WARN"
    assert statuses["telegram_bot_token"] == "WARN"
    assert statuses["telegram_entrypoints"] == "WARN"
    entrypoint_check = next(
        check for check in report.checks if check.id == "telegram_entrypoints"
    )
    assert "sase_job_tg_inbound" in entrypoint_check.next_steps[0]
    assert report.status == "WARN"


def test_build_chop_checks_accepts_canonical_telegram_job_entrypoint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    python_bin = tmp_path / "venv" / "bin"
    _point_python_bin(monkeypatch, python_bin)
    make_executable(python_bin / "sase_job_tg_inbound")
    _point_home(monkeypatch, tmp_path)

    report = report_for_config(AxeConfig())

    entrypoint_check = next(
        check for check in report.checks if check.id == "telegram_entrypoints"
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
    make_executable(job_script)
    (python_bin / "sase_chop_tg_inbound").symlink_to(job_script)
    _point_home(monkeypatch, tmp_path)

    report = report_for_config(AxeConfig())
    available = [script.name for script in report.inventory.available_scripts]

    assert available.count("sase_job_tg_inbound") == 1
    assert "sase_chop_tg_inbound" not in available
    entrypoint_check = next(
        check for check in report.checks if check.id == "telegram_entrypoints"
    )
    assert entrypoint_check.status == "OK"
    assert "sase_chop_tg_inbound" not in entrypoint_check.details[0]


def test_build_chop_checks_accepts_telegram_chop_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    python_bin = tmp_path / "venv" / "bin"
    _point_python_bin(monkeypatch, python_bin)
    make_executable(python_bin / "sase_chop_tg_inbound")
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

    report = report_for_config(config)

    statuses = {check.id: check.status for check in report.checks}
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
    make_executable(python_bin / "sase_job_tg_outbound")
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

    report = report_for_config(AxeConfig())

    check = next(check for check in report.checks if check.id == "telegram_env")
    assert check.status == status
    assert ("telegram.group" in check.summary) is (status == "OK")


def test_build_chop_checks_accepts_telegram_token_from_chop_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    python_bin = tmp_path / "venv" / "bin"
    _point_python_bin(monkeypatch, python_bin)
    make_executable(python_bin / "sase_chop_tg_inbound")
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

    report = report_for_config(config)

    token_check = next(
        check for check in report.checks if check.id == "telegram_bot_token"
    )
    assert token_check.status == "OK"
    assert "SASE_TELEGRAM_BOT_TOKEN" in token_check.summary


def test_build_chop_checks_accepts_telegram_token_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    python_bin = tmp_path / "venv" / "bin"
    _point_python_bin(monkeypatch, python_bin)
    make_executable(python_bin / "sase_chop_tg_inbound")
    _point_home(monkeypatch, tmp_path)
    monkeypatch.delenv("SASE_TELEGRAM_BOT_TOKEN", raising=False)
    token_file = tmp_path / ".sase" / "telegram_bot_token"
    token_file.parent.mkdir()
    token_file.write_text("token\n", encoding="utf-8")
    token_file.chmod(0o600)

    report = report_for_config(AxeConfig())

    token_check = next(
        check for check in report.checks if check.id == "telegram_bot_token"
    )
    assert token_check.status == "OK"
    assert "~/.sase/telegram_bot_token" in token_check.summary


def test_build_chop_checks_errors_when_enabled_configured_and_token_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    python_bin = tmp_path / "venv" / "bin"
    _point_python_bin(monkeypatch, python_bin)
    make_executable(python_bin / "sase_chop_tg_inbound")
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

    report = report_for_config(config)

    token_check = next(
        check for check in report.checks if check.id == "telegram_bot_token"
    )
    assert token_check.status == "ERROR"
    assert "SASE_TELEGRAM_BOT_TOKEN" in token_check.next_steps[0]
    assert report.status == "ERROR"
