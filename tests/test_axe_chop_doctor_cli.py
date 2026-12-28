"""Tests for the AXE job list and doctor CLI handlers and their legacy aliases."""

from __future__ import annotations

import argparse
import json

import pytest

from sase.axe import cli
from sase.axe.chop_inventory import collect_chop_inventory
from sase.axe.config import AxeConfig, ChopConfig, LumberjackConfig
from tests._axe_chop_doctor_helpers import config_with_missing_chop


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
        lambda config=None: collect_chop_inventory(config_with_missing_chop()),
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
        lambda config=None: collect_chop_inventory(config_with_missing_chop()),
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
