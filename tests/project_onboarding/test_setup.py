"""First-launch add policy against disposable provider checkouts."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from sase import project_aliases, workspace_provider
from sase.config import core
from sase.main.project_handler_lifecycle import get_project_record
from sase.project_display_names import project_display_name_for
from sase.project_onboarding import setup_configured_project
from sase.project_onboarding._apply_locks import hold_apply_locks
from sase.project_onboarding.configured import (
    ConfiguredProject,
    load_configured_projects,
)
from sase.project_onboarding.journal import lookup_journal, record_intent
from sase.project_tags import (
    ProjectTagError,
    expand_project_tags,
    load_project_tag_catalog,
)

from ._apply_test_support import (
    IDENTITY,
    KEY,
    REF,
    FakeGh,
    fake_gh,
    git,
    marker_commits,
    step_ids,
)

__all__ = ["fake_gh"]


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "config"
    directory.mkdir()
    monkeypatch.setattr(core, "CONFIG_DIR", directory)
    path = directory / "sase.yml"
    path.write_text("projects: {fleet: {repo: gh:sase-org/bob, aliases: [net]}}\n")
    return path


@pytest.fixture
def managed(config: Path, fake_gh: FakeGh) -> ConfiguredProject:
    seed = fake_gh.home / "seed"
    (seed / "sase/sase.yml").write_text("is_sase_managed: true\n")
    git(seed, "commit", "-am", "managed")
    git(seed, "push")
    fake_gh.sase_managed = True
    return load_configured_projects()[0]


def test_first_launch_and_offline_retries(
    managed: ConfiguredProject,
    fake_gh: FakeGh,
    config: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = Mock(wraps=fake_gh.probe)
    monkeypatch.setattr(workspace_provider, "probe_repo", probe)
    before = marker_commits(fake_gh.origin)
    events: list[dict[str, Any]] = []
    assert load_project_tag_catalog().targets[0].state == "not_set_up"
    assert (
        setup_configured_project(managed, requested_tag="+NET", emit=events.append)
        == KEY
    )
    assert step_ids(events) == ["checkout", "checkout", "identity", "identity"]
    assert events[-1]["message"] == "+fleet is ready"
    assert events[-1]["next_argv"] == []
    assert project_display_name_for(KEY) == "fleet"
    assert expand_project_tags("+net work") == f"#gh:{KEY} work"
    stored = lookup_journal(IDENTITY)
    events.clear()
    assert setup_configured_project(managed, emit=events.append) == KEY
    assert not step_ids(events)
    assert lookup_journal(IDENTITY) == stored

    project_aliases.add_project_alias_locked(KEY, "local")
    config.write_text(
        "projects: {gateway: {repo: gh:sase-org/bob, aliases: [route]}}\n"
    )
    # The registered checkout need not be the provider's default.
    fake_gh.checkouts[IDENTITY] = str(fake_gh.home / "new-default")
    update = load_configured_projects()[0]
    assert update.status == "update"
    events.clear()
    assert setup_configured_project(update, emit=events.append) == KEY
    assert step_ids(events) == ["identity", "identity"]
    assert get_project_record(KEY).aliases == ["local", "net", "route"]
    assert project_display_name_for(KEY) == "gateway"
    assert marker_commits(fake_gh.origin) == before
    assert fake_gh.create_calls == []
    probe.assert_called_once_with("gh", REF)
    assert fake_gh.resolve_calls == [REF]


@pytest.mark.parametrize("marker", [None, "is_sase_managed: abc\n", "bad: ["])
def test_inconclusive_probe_requires_local_marker_twice(
    config: Path, fake_gh: FakeGh, marker: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    config.write_text("projects: {bob: gh:sase-org/bob}\n")
    project = load_configured_projects()[0]
    monkeypatch.setattr(fake_gh, "sase_managed", None)
    if marker is None:
        git(fake_gh.home / "seed", "rm", "sase/sase.yml")
    else:
        (fake_gh.home / "seed/sase/sase.yml").write_text(marker)
    git(fake_gh.home / "seed", "commit", "-am", "unmanaged")
    git(fake_gh.home / "seed", "push")
    for _ in range(2):
        with pytest.raises(ProjectTagError, match="sase project add bob --setup"):
            setup_configured_project(project)
        assert load_configured_projects()[0].status == "ready"
    assert fake_gh.resolve_calls == [REF]
    assert lookup_journal(IDENTITY)["status"] == "failed"


@pytest.mark.parametrize(
    ("status", "message"),
    [
        ("found", "sase project add fleet --setup"),
        ("unavailable", "unreachable"),
        ("not_found", "not found"),
    ],
)
def test_blocked_before_clone(
    config: Path, fake_gh: FakeGh, status: str, message: str
) -> None:
    fake_gh.probe_status = status
    fake_gh.probe_message = "unreachable"
    with pytest.raises(ProjectTagError, match=message):
        setup_configured_project(load_configured_projects()[0])
    assert not fake_gh.resolve_calls and not fake_gh.create_calls
    assert lookup_journal(IDENTITY) is None


def test_naming_failure_after_registration_is_recoverable(
    managed: ConfiguredProject, fake_gh: FakeGh, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[dict[str, Any]] = []
    with monkeypatch.context() as patch:
        patch.setattr(
            project_aliases,
            "merge_configured_identity_locked",
            Mock(side_effect=ValueError("name collision")),
        )
        with pytest.raises(ProjectTagError, match="name collision"):
            setup_configured_project(managed, emit=events.append)
    assert events[-1]["status"] == "partial"
    assert get_project_record(KEY).display_name == "bob"
    monkeypatch.setattr(
        workspace_provider, "probe_repo", lambda *_: pytest.fail("should be offline")
    )
    assert setup_configured_project(managed, requested_tag="net") == KEY
    assert fake_gh.resolve_calls == [REF]
    assert get_project_record(KEY).display_name == "fleet"


def test_wrong_provider_result_stops_before_naming(
    managed: ConfiguredProject, fake_gh: FakeGh
) -> None:
    fake_gh.allocate_key = KEY + "_1"
    with pytest.raises(ProjectTagError, match="different project"):
        setup_configured_project(managed)
    assert get_project_record(fake_gh.allocate_key).display_name == "bob"


def test_stale_binding_or_spelling_cannot_set_up_another_project(
    managed: ConfiguredProject, config: Path, fake_gh: FakeGh
) -> None:
    for project in (
        replace(managed, project_key=KEY + "_2"),
        replace(managed, name="gone"),
    ):
        with pytest.raises(ProjectTagError, match="changed"):
            setup_configured_project(project)
    config.write_text("projects: {fleet: gh:sase-org/bob}\n")
    with pytest.raises(ProjectTagError, match="no longer resolves"):
        setup_configured_project(managed, requested_tag="+net")
    config.write_text("projects: {fleet: gh:other/owner}\n")
    with pytest.raises(ProjectTagError, match="changed"):
        setup_configured_project(managed)
    assert fake_gh.resolve_calls == []
    assert lookup_journal(IDENTITY) is None


def test_ready_project_requires_matching_origin_and_provider(
    managed: ConfiguredProject, fake_gh: FakeGh, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup_configured_project(managed)
    with monkeypatch.context() as patch:
        patch.setattr(workspace_provider, "detect_workflow_type", lambda _: "git")
        with pytest.raises(ProjectTagError, match="no longer resolves"):
            setup_configured_project(managed)
    git(
        Path(fake_gh.checkouts[IDENTITY]),
        "remote",
        "set-url",
        "origin",
        "different/repo",
    )
    with pytest.raises(ProjectTagError, match="different/repo"):
        setup_configured_project(managed)


@pytest.mark.parametrize("ready", [False, True])
def test_interrupted_manual_add_is_preserved(
    managed: ConfiguredProject, ready: bool
) -> None:
    if ready:
        setup_configured_project(managed)
    stored = record_intent(
        identity_key=IDENTITY,
        ref=REF,
        display=REF,
        workflow_type="gh",
        mode="add",
        intent_fingerprint="manual",
        setup_required=ready,
    )
    with pytest.raises(ProjectTagError, match="unfinished"):
        setup_configured_project(managed)
    assert lookup_journal(IDENTITY) == stored


def test_timeout_emits_one_wait_step(
    managed: ConfiguredProject, fake_gh: FakeGh
) -> None:
    events: list[dict[str, Any]] = []
    with hold_apply_locks(IDENTITY, fake_gh.checkouts[IDENTITY], timeout=1):
        with pytest.raises(ProjectTagError, match="Timed out"):
            setup_configured_project(managed, lock_timeout=0.12, emit=events.append)
    assert step_ids(events) == ["wait"]
    assert (
        events[0]["label"] == "Waiting for another launch to finish setting up +fleet"
    )
    assert lookup_journal(IDENTITY) is None


def test_plan_cannot_authorize_a_newly_taken_key(
    managed: ConfiguredProject, fake_gh: FakeGh
) -> None:
    from sase.core.paths import sase_projects_dir

    def claim_key(event: dict[str, Any]) -> None:
        if event["event"] == "plan":
            spec = sase_projects_dir() / "other/other.sase"
            spec.parent.mkdir(parents=True)
            spec.write_text(f"PROJECT_ALIASES: {KEY}\n")

    with pytest.raises(ProjectTagError, match="changed"):
        setup_configured_project(managed, emit=claim_key)
    assert fake_gh.resolve_calls == []
    assert lookup_journal(IDENTITY) is None


def test_recheck_origin_before_ready_event(
    managed: ConfiguredProject, fake_gh: FakeGh
) -> None:
    events: list[dict[str, Any]] = []

    def redirect(event: dict[str, Any]) -> None:
        events.append(event)
        if event.get("id") == "identity" and event.get("status") == "done":
            git(
                Path(fake_gh.checkouts[IDENTITY]),
                "remote",
                "set-url",
                "origin",
                "different/repo",
            )

    with pytest.raises(ProjectTagError, match="different/repo"):
        setup_configured_project(managed, emit=redirect)
    assert events[-1]["status"] == "blocked"
    assert lookup_journal(IDENTITY)["status"] == "failed"


def test_checkout_conflict_and_failed_clone_never_report_success(
    managed: ConfiguredProject,
    fake_gh: FakeGh,
) -> None:
    checkout = Path(fake_gh.checkouts[IDENTITY])
    checkout.mkdir()
    unexpected = checkout / "notes.txt"
    unexpected.write_text("keep")
    with pytest.raises(ProjectTagError, match="not a matching clone"):
        setup_configured_project(managed)
    assert unexpected.read_text() == "keep"
    assert lookup_journal(IDENTITY) is None
    unexpected.unlink()
    fake_gh.fail_resolve = "permission denied"
    with pytest.raises(ProjectTagError, match="permission denied"):
        setup_configured_project(managed)
    assert lookup_journal(IDENTITY)["status"] == "failed"
    fake_gh.fail_resolve = ""
    assert setup_configured_project(managed) == KEY
