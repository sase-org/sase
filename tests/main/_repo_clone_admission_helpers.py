"""Shared fixtures and helpers for repo clone admission tests."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from sase.core import clone_admission
from sase.linked_repos import opened_external_repo_records, opened_linked_repo_records
from sase.main.parser import create_parser
from sase.main.repo_handler import handle_repo_command
from sase.repo_inventory import RepoInventory
from sase.repo_open_log import read_repo_open_events
from tests.main.repo_handler_helpers import project_context

__all__ = [
    "host_fixture",
    "invoke",
    "refusal",
    "stats",
]


def stats(available: int) -> SimpleNamespace:
    return SimpleNamespace(f_bavail=available, f_frsize=1)


@pytest.fixture(name="host")
def host_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(tmp_path / "artifacts"))
    monkeypatch.setenv("SASE_AGENT_NAME", "admission-test")
    monkeypatch.delenv("SASE_WORKSPACE_ROOT", raising=False)
    monkeypatch.setattr(
        "sase.main.workspace_handler.load_merged_config",
        lambda: {"workspace": {"root": "adjacent"}},
    )
    ctx = project_context(tmp_path)
    monkeypatch.setattr(
        "sase.main.workspace_handler._resolve_project_context", lambda _: ctx
    )
    monkeypatch.setattr(
        "sase.main.repo_open_external.list_project_records", lambda *args, **kwargs: []
    )
    monkeypatch.setattr(
        "sase.main.repo_handler.collect_repo_inventory",
        lambda **kwargs: RepoInventory(()),
    )
    # A project-local override must not reduce the machine floor.
    monkeypatch.setattr(
        "sase.main.repo_handler.load_merged_config",
        lambda: {"workspace": {"repo_clone_min_free_bytes": 0}},
    )
    monkeypatch.setattr(
        "sase.config.core.load_merged_config_for_local_path",
        lambda path, **kwargs: {
            "workspace": {"repo_clone_min_free_bytes": 100 if path is None else 0}
        },
    )
    monkeypatch.setattr(clone_admission, "statvfs", lambda path: stats(99))
    return Path(ctx.primary_workspace_dir)


def invoke(name: str, workspace: int = 12, *, ensure: bool = False) -> int:
    argv = (
        ["path", name, "--ensure"] if ensure else ["open", name, "-r", "exercise floor"]
    )
    args = create_parser().parse_args(
        ["repo", *argv, "-p", "demo", "-w", str(workspace)]
    )
    with pytest.raises(SystemExit) as result:
        handle_repo_command(args)
    return int(result.value.code)


def refusal(capsys: pytest.CaptureFixture[str], tmp_path: Path, detail: str) -> None:
    output = capsys.readouterr()
    assert output.out == ""
    assert detail in output.err
    assert "100 bytes" in output.err and "retry" in output.err
    assert not read_repo_open_events(project="demo")
    assert not opened_external_repo_records(tmp_path / "artifacts")
    assert not opened_linked_repo_records(tmp_path / "artifacts")
