"""Automatic bare Git setup, with a second interpreter waiting on real locks."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import multiprocessing
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from sase import project_aliases, workspace_provider
from sase.config import core
from sase.main.project_handler_lifecycle import (
    get_project_record,
    set_project_state_locked,
)
from sase.project_onboarding import setup_configured_project
from sase.project_onboarding._apply_locks import hold_apply_locks
from sase.project_onboarding.configured import (
    ConfiguredProject,
    load_configured_projects,
)
from sase.project_onboarding.journal import journals_dir, lookup_journal
from sase.project_tags import ProjectTagError
from sase.workspace_provider.plugins import bare_git_init

from ._apply_test_support import git, marker_commits, step_ids
from .test_cli_bare_git import _bare_git_create_home


@pytest.fixture
def source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home, sase_home = _bare_git_create_home(tmp_path, monkeypatch)
    monkeypatch.setattr(core, "CONFIG_DIR", home)
    (home / "sase.yml").write_text(
        "projects: {fleet: {repo: git:tools, aliases: [net]}}\n"
    )
    repo = sase_home / "repos/tools.git"
    repo.parent.mkdir(parents=True)
    return repo


def _seed(repo: Path) -> None:
    seed = repo.parent / "seed"
    seed.mkdir()
    git(seed, "init", "--initial-branch=main")
    git(seed, "commit", "--allow-empty", "-m", "existing project")
    git(seed, "clone", "--bare", str(seed), str(repo))


def _waiter(project: ConfiguredProject, directory: Path, pipe: Connection) -> None:
    core.CONFIG_DIR = directory
    events: list[dict[str, Any]] = []
    assert _receive(pipe) == "start"

    def progress(event: dict[str, Any]) -> None:
        events.append(event)
        if event.get("id") == "wait":
            pipe.send(event["label"])

    with patch.object(
        workspace_provider, "probe_repo", wraps=workspace_provider.probe_repo
    ) as probe:
        try:
            result = setup_configured_project(
                project, requested_tag="net", emit=progress, lock_timeout=30
            )
        except ProjectTagError as exc:
            result = str(exc)
        pipe.send((result, step_ids(events), probe.call_count))


@contextmanager
def _other_launch(project: ConfiguredProject) -> Iterator[Connection]:
    context = multiprocessing.get_context("spawn")
    reader, writer = context.Pipe()
    process = context.Process(target=_waiter, args=(project, core.CONFIG_DIR, writer))
    process.start()
    writer.close()
    try:
        yield reader
    finally:
        reader.close()
        process.join(timeout=30)
        if process.is_alive():
            process.terminate()
            process.join()
        assert process.exitcode == 0


def _receive(reader: Connection) -> Any:
    assert reader.poll(30), "timed out waiting for concurrent launch"
    return reader.recv()


def test_concurrent_launch_clones_once_without_writes(
    source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(source)
    project = load_configured_projects()[0]
    assert project.parsed
    checkout = Path(project.parsed.checkout_dir)
    before = marker_commits(source)
    commands = []
    original = bare_git_init._run_git

    def observe(args: list[str], **kwargs: Any) -> Any:
        commands.append(args[0])
        return original(args, **kwargs)

    monkeypatch.setattr(bare_git_init, "_run_git", observe)
    events: list[dict[str, Any]] = []
    with _other_launch(project) as reader:

        def progress(event: dict[str, Any]) -> None:
            events.append(event)
            if event.get("id") == "checkout" and event["status"] == "running":
                reader.send("start")
                assert (
                    _receive(reader)
                    == "Waiting for another launch to finish setting up +fleet"
                )

        assert setup_configured_project(project, emit=progress) == "tools"
        journal = next(journals_dir().glob("*.json"))
        timestamp = journal.stat().st_mtime_ns
        assert _receive(reader) == ("tools", ["wait"], 0)
        assert journal.stat().st_mtime_ns == timestamp

    assert step_ids(events) == ["checkout", "checkout", "identity", "identity"]
    assert commands.count("clone") == 1
    assert not {"commit", "push", "init"}.intersection(commands)
    assert marker_commits(source) == marker_commits(checkout / ".git") == before
    assert not (checkout / "sase").exists()
    assert get_project_record("tools").aliases == ["net"]


@pytest.mark.parametrize("disable", [True, False])
def test_waiter_observes_new_alias_or_disable(source: Path, disable: bool) -> None:
    _seed(source)
    setup_configured_project(load_configured_projects()[0])
    (core.CONFIG_DIR / "sase.yml").write_text(
        "projects: {fleet: {repo: git:tools, aliases: [net, extra]}}\n"
    )
    project = load_configured_projects()[0]
    assert project.status == "update" and project.parsed
    parsed = project.parsed
    before = lookup_journal(parsed.identity_key)
    with _other_launch(project) as reader:
        with hold_apply_locks(parsed.identity_key, parsed.checkout_dir, timeout=1):
            reader.send("start")
            assert "Waiting" in _receive(reader)
            project_aliases.add_project_alias_locked("tools", "local")
            if disable:
                set_project_state_locked("tools", "disabled")
        result, steps, probes = _receive(reader)
    record = get_project_record("tools")
    assert probes == 0
    if disable:
        assert "disabled" in result and steps == ["wait"]
        assert record.state == "disabled" and record.aliases == ["local", "net"]
        assert lookup_journal(parsed.identity_key) == before
    else:
        assert result == "tools" and steps == ["wait", "identity", "identity"]
        assert record.aliases == ["extra", "local", "net"]


@pytest.mark.parametrize("empty", [True, False])
def test_missing_or_empty_source_cannot_be_created_or_rebuilt(
    source: Path, empty: bool
) -> None:
    if empty:
        git(source.parent, "init", "--bare", str(source))
    project = load_configured_projects()[0]
    assert project.parsed
    checkout = Path(project.parsed.checkout_dir)
    checkout.mkdir(parents=True)
    git(checkout, "init", "--initial-branch=main")
    git(checkout, "commit", "--allow-empty", "-m", "must not be pushed")
    git(checkout, "remote", "add", "origin", str(source))
    with pytest.raises(ProjectTagError, match="empty bare repository|not found"):
        setup_configured_project(project)
    assert source.exists() == empty
    assert not (source / "refs/heads/main").exists()
    assert load_configured_projects()[0].status == "not_set_up"


def test_failed_bare_registration_can_retry_without_recloning(source: Path) -> None:
    _seed(source)
    project = load_configured_projects()[0]
    with patch.object(bare_git_init, "set_bare_repo_dir", return_value=False):
        with pytest.raises(
            ProjectTagError, match="Failed to register the bare repository"
        ):
            setup_configured_project(project)
    assert load_configured_projects()[0].status == "not_set_up"
    with patch.object(bare_git_init, "_clone_existing_bare") as clone:
        assert setup_configured_project(project) == "tools"
        clone.assert_not_called()


def test_launch_resolves_real_bare_checkout(source: Path) -> None:
    from sase.ace.tui.actions.agent_workflow._ref_resolution import (
        resolve_ref_from_prompt,
    )
    from sase.agent.launch_configured import preflight_projects, prompt_projects
    from sase.agent.launch_project_scope import launch_project_scope

    _seed(source)
    project = load_configured_projects()[0]
    assert project.parsed
    with launch_project_scope():
        preflight_projects(prompt_projects(["+net work"]))
        result = resolve_ref_from_prompt("#git:fleet work", "git", skip_workspace=True)
    assert result
    assert result[1:4] == (project.project_key, project.parsed.checkout_dir, 0)
    assert (Path(result[2]) / ".git").exists()
