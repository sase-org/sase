"""Configured projects in the ``+`` menu, the completions, and the launch toast."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from sase import workspace_provider
from sase.ace.tui.actions.agent_workflow import _launch_project_setup as setup_toast
from sase.ace.tui.actions.agent_workflow._launch_prompt_inputs import (
    LaunchPromptInputMixin,
)
from sase.agent.launch_slots import plan_launch_slots
from sase.completion.candidates.protocol import Candidate
from sase.completion.candidates.providers import candidates_for
from sase.config import core
from sase.core.paths import sase_projects_dir
from sase.macro import vcs_project_completion as vpc
from sase.macro.vcs_ref_completion import peek_vcs_ref_candidates
from sase.project_onboarding import setup_configured_project
from sase.project_onboarding.configured import load_configured_projects
from sase.project_tags import load_project_tag_catalog, peek_project_tag_catalog
from sase.project_tags import catalog as tag_catalog

from ._apply_test_support import KEY, FakeGh, fake_gh, git

__all__ = ["fake_gh"]

NOT_SET_UP = "not set up here · first launch sets it up"


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_gh: FakeGh) -> Path:
    directory = tmp_path / "config"
    directory.mkdir()
    monkeypatch.setattr(core, "CONFIG_DIR", directory)
    monkeypatch.setattr("sase.core.paths.user_config_dir", lambda: directory)
    monkeypatch.setattr(vpc, "_mru_catalog_rank", dict)
    monkeypatch.setattr(vpc, "_current_catalog_key", lambda: "gh_sase-org__bob")
    vpc._clear_vcs_project_completion_cache()
    tag_catalog._clear_project_tag_catalog_cache()
    seed = fake_gh.home / "seed"
    (seed / "sase/sase.yml").write_text("is_sase_managed: true\n")
    git(seed, "commit", "-am", "managed")
    git(seed, "push")
    fake_gh.sase_managed = True
    path = directory / "sase.yml"
    path.write_text("projects: {fleet: {repo: gh:sase-org/bob, aliases: [net]}}\n")
    return path


def register(name: str, text: str = "") -> Path:
    spec = sase_projects_dir() / name / f"{name}.sase"
    spec.parent.mkdir(parents=True)
    workspace = spec.parent / "work"
    workspace.mkdir()
    spec.write_text(f"PROJECT_NAME: {name}\nWORKSPACE_DIR: {workspace}\n{text}")
    return spec


def rows() -> list[tuple[str, str, str]]:
    return [
        (entry.tag or entry.display_tag, entry.kind, entry.description)
        for entry in vpc.build_vcs_project_completion_entries()
    ]


def shell() -> list[Candidate]:
    return candidates_for("project_tag", "", project=None, limit=50)


def test_rows_sit_between_projects_and_patches(
    config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workspace_provider, "detect_workflow_type", lambda _: "git")
    monkeypatch.setattr(
        workspace_provider, "probe_repo", lambda *_: pytest.fail("offline")
    )
    register("zebra", "\nNAME: a_patch\nSTATUS: Ready\n")
    register("asleep", "PROJECT_STATE: disabled\n")
    config.write_text(
        "projects:\n  fleet: {repo: gh:sase-org/bob, aliases: [net]}\n"
        "  Cash: gh:org/cash\n  asleep: gh:org/asleep\n  zebra: gh:org/elsewhere\n"
        "  broken: {aliases: [nope]}\n"
    )
    listed = rows()
    assert [row for row in listed if row[1] == "project"] == [
        ("+zebra", "project", ""),
        ("+Cash", "project", NOT_SET_UP),
        ("+fleet", "project", NOT_SET_UP),
    ]
    assert listed[-1] == ("#git:a_patch", "patch", "")

    fleet = vpc.build_vcs_project_completion_entries()[2]
    # Not registered, so it is neither current nor accented.
    assert (fleet.key, fleet.current, fleet.accent_index) == (KEY, False, None)
    assert fleet.provider_display == "GitHub" and fleet.display_tag == "#gh:fleet"
    assert vpc.filter_vcs_project_entries([fleet], "NE") == [fleet]

    payload: Any = vpc.vcs_project_catalog_payload()
    assert payload["schema_version"] == 5
    assert [row["description"] for row in payload["entries"]] == [r[2] for r in listed]
    json.dumps(payload)

    # The ref menu inserts the row's name. That ref has to reach the same project.
    (cash, ref) = peek_vcs_ref_candidates("gh") or []
    assert [cash.name, ref.name] == ["Cash", "fleet"]
    assert plan_launch_slots(f"#gh:{ref.name} work").workspaces == ("+fleet",)


def test_registration_moves_the_row_and_an_edit_adds_one(config: Path) -> None:
    assert rows() == [("+fleet", "project", NOT_SET_UP)]
    assert shell() == [Candidate("fleet", "not set up")]
    stale = vpc.peek_vcs_project_completion_entries()

    setup_configured_project(load_configured_projects()[0], emit=lambda _: None)
    assert vpc.peek_vcs_project_completion_entries() == stale
    (entry,) = vpc.build_vcs_project_completion_entries()
    assert (entry.tag, entry.description, entry.current) == ("+fleet", "", True)
    assert entry.accent_index is not None

    config.write_text(config.read_text().replace("}}", "}, next: gh:org/next}"))
    assert rows() == [("+fleet", "project", ""), ("+next", "project", NOT_SET_UP)]
    config.unlink()
    assert rows() == [("+fleet", "project", "")]


def test_shell_candidates_stay_off_the_providers(
    config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SASE_COMPLETION_NO_CACHE", "1")
    register("here")
    register("gh_org__renamed", "")
    register("gh_org__twin-2", "")
    register("asleep", "PROJECT_STATE: disabled\n")
    config.write_text(
        "projects:\n  fleet: https://github.com/sase-org/bob.git\n  zoo: git:zoo\n"
        "  asleep: git:other\n  other: org/renamed\n  twin: gh:org/twin\n"
        "  dir: git:here\n  Dup: org/a\n  dup: org/b\n  9lives: org/c\n"
        "  home: org/d\n  bare: {aliases: [x]}\n"
    )
    monkeypatch.setitem(sys.modules, "sase.project_onboarding.configured", None)
    monkeypatch.setattr(
        workspace_provider, "parse_repo_ref", lambda *_: pytest.fail("provider used")
    )
    missing = [row.value for row in shell() if row.description == "not set up"]
    assert missing == ["fleet", "zoo"]
    config.write_text("projects: [bad\n")
    assert all(not row.description for row in shell())


def test_shell_cache_follows_the_config(
    config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SASE_COMPLETION_NO_CACHE", raising=False)
    assert shell() == [Candidate("fleet", "not set up")]

    def edit(path: Path, text: str) -> None:
        path.write_text(text)
        newer = path.stat().st_mtime + 5
        os.utime(path, (newer, newer))

    edit(config, "projects: {next: gh:org/next}\n")
    assert shell() == [Candidate("next", "not set up")]
    edit(config.with_name("sase_more.yml"), "projects: {extra: git:extra}\n")
    assert [row.value for row in shell()] == ["extra", "next"]


def test_a_stale_snapshot_does_not_reject_a_new_tag(config: Path) -> None:
    """Edit the config, then submit at once: the files decide, not the snapshot."""
    load_project_tag_catalog()
    config.write_text("projects: {next: gh:org/next}\n")
    app = Mock(_prompt_context=object())
    accept = Mock()

    def submit(prompt: str) -> None:
        assert LaunchPromptInputMixin._preflight_project_tags(app, prompt) is False
        LaunchPromptInputMixin._recheck_project_tags(app, prompt, None, accept)

    submit("+next work")
    accept.assert_called_once_with()
    app.notify.assert_not_called()
    submit("+fleet work")
    accept.assert_called_once_with()
    assert "Unknown project tag +fleet" in app.notify.call_args.args[0]


async def test_a_prompt_edited_during_the_recheck_is_not_launched(config: Path) -> None:
    load_project_tag_catalog()
    config.write_text("projects: {next: gh:org/next}\n")
    app = Mock(_prompt_context=object(), _launch_tag_recheck_tasks=set())
    accept = Mock()
    bar = Mock()
    bar.current_prompt_text.return_value = "+next work"
    origin = Mock(bar=bar)

    async def recheck(during: Any) -> None:
        LaunchPromptInputMixin._recheck_project_tags(app, "+next work", origin, accept)
        (task,) = app._launch_tag_recheck_tasks
        during()
        await task

    await recheck(
        lambda: bar.current_prompt_text.configure_mock(return_value="+next more")
    )
    accept.assert_not_called()
    assert "changed" in app.notify.call_args.args[0]
    app.notify.reset_mock()
    # Closing the composer drops the submit without a word.
    await recheck(lambda: setattr(app, "_prompt_context", None))
    accept.assert_not_called()
    app.notify.assert_not_called()
    app._prompt_context = object()
    await recheck(lambda: None)
    accept.assert_called_once_with()


def test_setup_toast(config: Path) -> None:
    toast = setup_toast._prompt_setup_toast
    one = "Setting up +fleet on this machine. The agent starts when it is ready."
    for prompt in ("+fleet work", "+net work", "#gh:fleet work", f"#gh:{KEY} work"):
        assert toast(prompt) == one
    config.write_text("projects: {fleet: gh:sase-org/bob, next: gh:org/next}\n")
    assert toast("+fleet +next work") == (
        "Setting up +fleet and +next on this machine. "
        "The agents start when they are ready."
    )
    assert toast("%{+fleet a | +fleet b}") == (
        "Setting up +fleet on this machine. The agents start when it is ready."
    )
    for quiet in ("+home work", "`+fleet` work", "%dispatch:apollo +fleet work"):
        assert toast(quiet) is None
    setup_configured_project(load_configured_projects()[0], emit=lambda _: None)
    assert toast("+fleet work") is None


async def test_the_toast_is_shown_once_and_never_blocks(
    config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = Mock(_launch_toast_tasks=set())

    async def announced(announce: Any, value: str) -> list[Any]:
        app.notify.reset_mock()
        announce(app, value)
        app.notify.assert_not_called()
        for task in list(app._launch_toast_tasks):
            await task
        return app.notify.call_args_list

    shown = await announced(setup_toast.announce_prompt_project_setup, "+fleet work")
    assert len(shown) == 1 and "Setting up +fleet" in shown[0].args[0]
    assert not await announced(setup_toast.announce_prompt_project_setup, "+a +a x")
    request = {
        "configured_projects": [{"name": "fleet", "key": KEY}],
        "remote_configured_projects": [{"name": "other", "key": "other"}],
        "slots": [{}],
    }
    monkeypatch.setattr(
        "sase.agent.launch_request.read_launch_request", lambda _path: request
    )
    approved = setup_toast.announce_approved_project_setup
    shown = await announced(approved, str(tmp_path))
    assert [call.args[0] for call in shown] == [
        "Setting up +fleet on this machine. The agent starts when it is ready."
    ]
    assert peek_project_tag_catalog() is not None
