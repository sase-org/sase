"""``sase role list``: each value, and the file it came from."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.config.layers import ConfigLayer
from sase.main.parser import create_parser
from sase.main.role_handler import handle_role_command

DEFAULTS = {
    "default": {"description": "The rest", "weight": 1, "capacity": None},
    "worker": {"description": "Builds"},
    "planner": {},
    "researcher": {},
}


@pytest.fixture
def role_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """Serve a user file and one project's file through the real merge order."""
    user = tmp_path / "user.yml"
    project = tmp_path / "project.yml"
    user_roles = {"worker": {"capacity": "0.75x"}}
    local_roles = {"worker": {"weight": 4, "capacity": 2}, "reviewer": {"weight": 2}}
    layers = [
        ConfigLayer("default", None, True, "concatenate", data={"roles": DEFAULTS}),
        ConfigLayer("user", str(user), True, "replace", data={"roles": user_roles}),
        # The current directory's project is not the one asked about.
        ConfigLayer("local", "/cwd.yml", True, "", data={"roles": {"worker": {}}}),
    ]
    merged = {
        **DEFAULTS,
        **local_roles,
        "worker": {"description": "Builds", "weight": 4, "capacity": "0.75x"},
    }
    names = {"heavy": "gh_org__heavy"}
    monkeypatch.setattr("sase.config.core.load_config_layers", lambda: layers)
    monkeypatch.setattr(
        "sase.config.core.local_config_snapshot",
        lambda path: SimpleNamespace(effective={"roles": local_roles}),
    )
    monkeypatch.setattr("sase.config.core.get_max_running_agents", lambda: 32)
    monkeypatch.setattr(
        "sase.core.runner_slots.project_role_config_path",
        lambda key: project if key == "gh_org__heavy" else None,
    )
    monkeypatch.setattr(
        "sase.core.runner_slots._queue_weight._role_config",
        lambda key: merged if key == "gh_org__heavy" else DEFAULTS,
    )
    monkeypatch.setattr(
        "sase.project_display_names.load_project_ref_display_snapshot",
        lambda: SimpleNamespace(
            project_key_for_ref=names.get,
            label_for_ref={key: name for name, key in names.items()}.get,
        ),
    )
    return {"user": user, "project": project}


def _run(*argv: str) -> int:
    return handle_role_command(create_parser().parse_args(["role", "list", *argv]))


def _roles(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    payload = json.loads(capsys.readouterr().out)
    assert payload["machine_limit"] == 32
    return {role["name"]: role for role in payload["roles"]}


def test_each_value_names_its_own_file(
    role_files: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run("-p", "heavy", "-j") == 0
    roles = _roles(capsys)
    assert sorted(roles) == ["default", "planner", "researcher", "reviewer", "worker"]
    assert roles["worker"] == {
        "name": "worker",
        "description": "Builds",
        "weight": {
            "value": 4.0,
            "source": "project",
            "path": str(role_files["project"]),
            "from": None,
            "inherited": False,
        },
        "capacity": {
            "value": "0.75x",
            "units": 24.0,
            "source": "user",
            "path": str(role_files["user"]),
            "from": None,
            "inherited": False,
        },
    }
    assert roles["reviewer"]["weight"]["value"] == 2.0
    assert roles["reviewer"]["description"] is None
    capacity = roles["reviewer"]["capacity"]
    assert (capacity["value"], capacity["units"]) == (None, 32)
    assert (capacity["source"], capacity["inherited"]) == ("built-in", True)


def test_the_table_shows_values_files_and_a_role_that_cannot_start(
    role_files: dict[str, Path],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COLUMNS", "160")
    monkeypatch.setattr("sase.config.core.get_max_running_agents", lambda: 2)
    assert _run("-p", "heavy") == 0
    out = capsys.readouterr().out
    assert "Roles · heavy · this machine's limit is 2 units" in out
    assert "4 (project)" in out
    # A role's budget is lifted to its weight, but never above the machine's.
    assert "0.75x = 2 units (user)" in out
    assert "worker can't start here: it needs 4 units." in out
    assert f"project: {role_files['project']}" in out
    assert "gh_org__heavy" not in out


def test_an_inherited_value_names_the_repo_it_came_from(
    role_files: dict[str, Path],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = role_files["project"].parent / "child/sase"
    root.mkdir(parents=True)
    (root / "sase.yml").write_text("repo_type: project\n")
    (root / "inherited.yml").write_text(
        "parent: gh:bugyi-life/dev\nsettings: {roles: {worker: {weight: 4}}}\n"
    )
    monkeypatch.setenv("COLUMNS", "160")
    monkeypatch.setattr(
        "sase.core.runner_slots.project_role_config_path",
        lambda _key: root / "sase.yml",
    )
    monkeypatch.setattr(
        "sase.config.core.local_config_snapshot",
        lambda _path: SimpleNamespace(effective={}),
    )
    assert _run("-p", "heavy", "-j") == 0
    weight = _roles(capsys)["worker"]["weight"]
    assert (weight["source"], weight["from"]) == ("inherited", "dev")
    assert weight["path"] == str(root / "inherited.yml")
    assert _run("-p", "heavy") == 0
    out = capsys.readouterr().out
    assert "4 (from dev)" in out
    assert f"inherited: {root / 'inherited.yml'}" in out


def test_an_unknown_project_is_refused(
    role_files: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run("-p", "nope") == 2
    assert "unknown project 'nope'" in capsys.readouterr().err


def test_a_bare_role_command_lists() -> None:
    args = create_parser().parse_args(["role"])
    assert (args.role_subcommand, args.json, args.project) == ("list", False, None)
