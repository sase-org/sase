"""A start file is trusted only if everything about it fits."""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from sase.agent.runner_start_read import read_runner_start
from tests._runner_start_helpers import start_file, start_record
from tests._runner_start_turns import TurnRig

SECRET = "sk-sentinel-31337"


@pytest.fixture
def ready(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TurnRig:
    rig = TurnRig(tmp_path, monkeypatch)
    rig.launch(extra_env={"SASE_BEAD_ID": "proj-7.1"})
    rig.boot()
    assert read_runner_start(rig.artifacts).status == "ready"
    return rig


def test_a_usable_file(ready: TurnRig) -> None:
    start = read_runner_start(ready.artifacts).start

    assert start is not None
    assert start.agent_name == "worker"
    assert start.prompt == "Do the work."
    assert (start.workspace_dir, start.workspace_num) == (str(ready.workspace), 12)
    assert start.values["SASE_BEAD_ID"] == "proj-7.1"


def _set(*path: str, to: Any) -> Callable[[dict[str, Any]], None]:
    def change(record: dict[str, Any]) -> None:
        target = record
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = to

    return change


def _drop(name: str) -> Callable[[dict[str, Any]], None]:
    return lambda record: record.pop(name)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (_set("schema_version", to=2), "unknown version"),
        (_drop("schema_version"), "unknown version"),
        (_drop("undone"), "bad undone"),
        (_set("start_id", to="other"), "another launch"),
        (_set("arguments", to=None), "bad arguments"),
        (_set("arguments", "timestamp", to="261226_120001"), "is for proj"),
        (_set("arguments", "timestamp", to="../../evil"), "bad timestamp"),
        (_set("arguments", "is_home_mode", to=True), "is for home"),
        (_set("arguments", "is_home_mode", to="1"), "bad is_home_mode"),
        (_set("arguments", "project_file", to="/etc/passwd"), "outside SASE"),
        (_set("arguments", "project_file", to=7), "bad project_file"),
        (_set("arguments", "output_path", to="/etc/passwd"), "output file"),
        (_set("arguments", "workspace_num", to="12"), "bad workspace number"),
        (_set("arguments", "workspace_num", to=True), "bad workspace number"),
        (_set("arguments", "workspace_num", to=13), "another workspace"),
        (_set("arguments", "workspace_dir", to="work"), "relative workspace"),
        (_set("arguments", "workspace_dir", to="/gone"), "directory is gone"),
        (_set("arguments", "workflow_name", to=""), "bad workflow_name"),
        (_set("arguments", "cl_name", to="a\0b"), "bad cl_name"),
        (_set("deferred_workspace", to=1), "bad deferred_workspace"),
        (_set("vcs_ref", to=["git"]), "bad VCS reference"),
        (_set("unsaved", to=["X"]), "does not keep"),
        (_drop("unsaved"), "does not keep"),
        (_set("values", to=[]), "bad launch values"),
        (_set("values", "LD_PRELOAD", to=SECRET), "does not belong"),
        (_set("values", "SASE_REPEAT_TOTAL", to=SECRET), "bad SASE_REPEAT_TOTAL"),
        (_set("files", "SASE_PLAN", to={"name": "p", "text": "t"}), "bad saved file"),
        (_set("boot", to=SECRET), "bad boot facts"),
        (_set("boot", "prompt_sha256", to=SECRET), "bad prompt digest"),
        (_set("boot", "prompt_sha256", to="0" * 64), "not the one it was launched"),
        (_set("boot", "local_macros", to={"a": {"name": SECRET}}), "bad local macros"),
        (_set("boot", "local_macros", to={"a": SECRET}), "bad local macros"),
    ],
)
def test_something_in_it_does_not_fit(
    ready: TurnRig, change: Callable[[dict[str, Any]], None], reason: str
) -> None:
    record = start_record(ready.artifacts)
    change(record)
    ready.write_start(record)

    read = read_runner_start(ready.artifacts)

    assert (read.status, read.start) == ("invalid", None)
    assert reason in read.reason
    assert SECRET not in read.reason


def test_a_saved_file_cannot_leave_its_folder(ready: TurnRig) -> None:
    record = start_record(ready.artifacts)
    record["values"]["SASE_PLAN"] = "/tmp/plan.md"
    for name in ("../plan.md", "/etc/passwd", "..", ""):
        record["files"] = {"SASE_PLAN": {"name": name, "text": "t"}}
        ready.write_start(record)
        assert read_runner_start(ready.artifacts).status == "invalid", name


@pytest.mark.parametrize("content", [b"", b"[]", b'{"a": ', b"\xff\xfe"])
def test_a_damaged_file(ready: TurnRig, content: bytes) -> None:
    start_file(ready.artifacts).write_bytes(content)
    read = read_runner_start(ready.artifacts)
    assert (read.status, read.reason) == ("invalid", "its start file is damaged")


def test_a_file_that_others_could_have_written(ready: TurnRig) -> None:
    path = start_file(ready.artifacts)
    path.chmod(0o644)
    assert "open to other users" in read_runner_start(ready.artifacts).reason
    path.chmod(0o600)
    ready.monkeypatch.setattr(os, "geteuid", lambda: 12345)
    assert "another user" in read_runner_start(ready.artifacts).reason


def test_a_file_that_is_no_regular_file(ready: TurnRig) -> None:
    path = start_file(ready.artifacts)
    real = path.rename(path.with_name("elsewhere.json"))
    path.symlink_to(real)
    assert "is a link" in read_runner_start(ready.artifacts).reason
    path.unlink()
    os.mkfifo(path, 0o600)
    assert "not a regular file" in read_runner_start(ready.artifacts).reason


def test_a_copy_in_another_turn(ready: TurnRig) -> None:
    other = ready.artifacts.with_name("20261226120001")
    shutil.copytree(ready.artifacts, other)
    read = read_runner_start(other)
    assert read.status == "invalid"
    assert "is for proj" in read.reason


@pytest.mark.parametrize("content", [None, "", "Do other work."])
def test_another_submitted_prompt(ready: TurnRig, content: str | None) -> None:
    prompt = ready.artifacts / "submitted_prompt.md"
    prompt.unlink() if content is None else prompt.write_text(content)
    read = read_runner_start(ready.artifacts)
    assert read.status == "invalid"
    assert "submitted prompt" in read.reason


def test_records_that_do_not_go_with_it(ready: TurnRig) -> None:
    ready.write_records(name=None)
    assert "no name" in read_runner_start(ready.artifacts).reason
    ready.write_records(runner_start_id=None)
    assert "another launch" in read_runner_start(ready.artifacts).reason
    (ready.artifacts / "agent_meta.json").write_text("{", encoding="utf-8")
    assert "metadata is damaged" in read_runner_start(ready.artifacts).reason


def test_a_failed_read_is_not_an_absent_file(ready: TurnRig) -> None:
    real_open = os.open

    def fail(path: Any, *args: Any, **kwargs: Any) -> int:
        if Path(path) == start_file(ready.artifacts):
            raise OSError(5, "Input/output error")
        return real_open(path, *args, **kwargs)

    ready.monkeypatch.setattr(os, "open", fail)
    read = read_runner_start(ready.artifacts)
    assert read.status == "unreadable"
    assert "Input/output error" in read.reason


def test_a_turn_without_any_records(tmp_path: Path) -> None:
    assert read_runner_start(tmp_path / "nothing").status == "missing"
