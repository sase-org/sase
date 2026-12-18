"""Retry-retired outbox tests."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest

from sase.agents_sync import git_sync
from sase.agents_sync.git import run_git
from sase.agents_sync.inventory import (
    ProjectHoodInventory,
    build_project_hood_inventory,
)
from sase.agents_sync.models import (
    ProjectTarget,
    SyncOutcome,
    TargetSelection,
)
from sase.agents_sync.prompt_archive import deferred as prompt_deferred
from sase.agents_sync.publication import publish_agent_hood
from sase.agents_sync.publication_outbox import (
    AgentPublicationOutboxItem,
    enqueue_agent_publication,
    list_agent_publications,
)
from sase.agents_sync.v2_models import V2PublicationCounts
from sase.core.agent_identity_facade import AgentIdentitySnapshot, AgentOwnerIdentity
from sase.sdd.plan_header_block import (
    PlanHeaderEntry,
    PlanHeaderSection,
    PlanHeaderSectionKind,
    render_plan_header_block,
)

from tests.agents_sync.commit_publication_fixtures import git, setup_target
from tests.agents_sync.git_sync_fixtures import plant_fulfilled_publication, target
from tests.agents_sync.test_git_sync_outbox._helpers import retire_publication
from tests.agents_sync.test_git_sync_outbox._real_sync_helpers import (
    clone_remote,
    push_remote_file,
    seed_legacy_research_row,
    setup_real_sync_env,
    write_agent_artifact,
)
from tests.agents_sync.test_transcript_publication_protection import (
    MARKER as PROTECTION_MARKER,
    _install_marker_scanner,
)


def _stub_mocked_sync(
    monkeypatch: pytest.MonkeyPatch,
    sync_target: ProjectTarget,
    *,
    outcome: SyncOutcome | None = None,
    extra_targets: tuple[ProjectTarget, ...] = (),
) -> None:
    targets = (sync_target, *extra_targets)
    monkeypatch.setattr(
        git_sync,
        "resolve_sync_targets",
        lambda _projects: TargetSelection(targets, ()),
    )
    monkeypatch.setattr(
        git_sync,
        "require_agent_owner_identity",
        lambda: AgentOwnerIdentity("alice", "athena"),
    )
    monkeypatch.setattr(
        git_sync,
        "_sync_project",
        lambda *_args, **_kwargs: (
            outcome
            or SyncOutcome(sync_target.project_key, sync_target.project, pulled=True)
        ),
    )
    monkeypatch.setattr(
        "sase.agents_sync.status.rewrite_agents_sync_status_after_sync",
        lambda _projects: None,
    )


def test_retry_retired_revives_and_acknowledges_a_legacy_mismatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "state"))
    sync_target = target(tmp_path, tmp_path / "remote.git", tmp_path / "sidecar")
    item = enqueue_agent_publication(
        AgentPublicationOutboxItem(
            project_key=sync_target.project_key,
            project=sync_target.project,
            local_agent="foo",
            global_agent="alice.athena.foo",
            primary_revision="a" * 40,
            local_hood="foo",
        )
    )
    retire_publication(item)
    plant_fulfilled_publication(sync_target.sidecar_path)
    _stub_mocked_sync(monkeypatch, sync_target)

    [outcome] = git_sync.sync_agents(("proj",), retry_retired=True)

    assert outcome.error is None
    assert "retried 1 retired publication request" in outcome.diagnostics
    assert "legacy mismatch" in outcome.diagnostics[1]
    assert list_agent_publications("proj") == ()

    [repeat] = git_sync.sync_agents(("proj",), retry_retired=True)
    assert all("retried" not in line for line in repeat.diagnostics)
    assert list_agent_publications("proj") == ()


def test_retry_retired_does_not_ack_a_page_without_the_requested_revision(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "state"))
    sync_target = target(tmp_path, tmp_path / "remote.git", tmp_path / "sidecar")
    item = enqueue_agent_publication(
        AgentPublicationOutboxItem(
            project_key=sync_target.project_key,
            project=sync_target.project,
            local_agent="foo",
            global_agent="alice.athena.foo",
            primary_revision="a" * 40,
            local_hood="foo",
        )
    )
    retire_publication(item)
    plant_fulfilled_publication(sync_target.sidecar_path, revision="b" * 40)
    _stub_mocked_sync(monkeypatch, sync_target)

    git_sync.sync_agents(("proj",), retry_retired=True)

    [remaining] = list_agent_publications("proj")
    assert remaining.logical_key == item.logical_key
    assert remaining.attempts == 1
    assert not remaining.terminal
    assert "did not materialize" not in str(remaining.last_error)
    assert "not acknowledged:" in str(remaining.last_error)


def test_retry_retired_acknowledges_a_session_page_not_an_unrelated_readme(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "state"))
    sync_target = target(tmp_path, tmp_path / "remote.git", tmp_path / "sidecar")
    item = enqueue_agent_publication(
        AgentPublicationOutboxItem(
            project_key=sync_target.project_key,
            project=sync_target.project,
            local_agent="foo.bar",
            global_agent="alice.athena.foo.bar",
            primary_revision="a" * 40,
            local_hood="foo",
        )
    )
    retire_publication(item)
    decoy = sync_target.sidecar_path / "agents" / "alice.athena.foo.bar" / "README.md"
    decoy.parent.mkdir(parents=True)
    decoy.write_text("# unrelated preexisting run page\n")
    plant_fulfilled_publication(
        sync_target.sidecar_path,
        local_agent="foo.bar",
        global_agent="alice.athena.foo.bar",
        kind="session",
    )
    _stub_mocked_sync(monkeypatch, sync_target)

    git_sync.sync_agents(("proj",), retry_retired=True)

    assert list_agent_publications("proj") == ()


def test_retry_retired_handles_multiple_primary_revisions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "state"))
    sync_target = target(tmp_path, tmp_path / "remote.git", tmp_path / "sidecar")
    first = enqueue_agent_publication(
        AgentPublicationOutboxItem(
            project_key=sync_target.project_key,
            project=sync_target.project,
            local_agent="foo",
            global_agent="alice.athena.foo",
            primary_revision="a" * 40,
            local_hood="foo",
        )
    )
    second = enqueue_agent_publication(
        AgentPublicationOutboxItem(
            project_key=sync_target.project_key,
            project=sync_target.project,
            local_agent="foo",
            global_agent="alice.athena.foo",
            primary_revision="b" * 40,
            local_hood="foo",
        )
    )
    retire_publication(first)
    retire_publication(second, "second revision mismatch")
    plant_fulfilled_publication(
        sync_target.sidecar_path,
        extra_revisions=("b" * 40,),
    )
    _stub_mocked_sync(monkeypatch, sync_target)

    [outcome] = git_sync.sync_agents(("proj",), retry_retired=True)

    assert "retried 2 retired publication request" in outcome.diagnostics[0]
    assert list_agent_publications("proj") == ()


def test_retry_retired_leaves_failed_push_retryable_and_isolates_projects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "state"))
    sync_target = target(tmp_path, tmp_path / "remote.git", tmp_path / "sidecar")
    item = enqueue_agent_publication(
        AgentPublicationOutboxItem(
            project_key=sync_target.project_key,
            project=sync_target.project,
            local_agent="foo",
            global_agent="alice.athena.foo",
            primary_revision="a" * 40,
            local_hood="foo",
        )
    )
    other = enqueue_agent_publication(
        AgentPublicationOutboxItem(
            project_key="other",
            project="Other",
            local_agent="bar",
            global_agent="alice.athena.bar",
            primary_revision="c" * 40,
            local_hood="bar",
        )
    )
    retire_publication(item)
    retire_publication(other, "other project failure")
    plant_fulfilled_publication(sync_target.sidecar_path)
    _stub_mocked_sync(
        monkeypatch,
        sync_target,
        outcome=SyncOutcome("proj", "Project", error="git push failed"),
    )

    [outcome] = git_sync.sync_agents(("proj",), retry_retired=True)

    assert outcome.error == "git push failed"
    [remaining] = list_agent_publications("proj")
    assert remaining.logical_key == item.logical_key
    assert not remaining.terminal
    assert remaining.attempts == 0
    [still_other] = list_agent_publications("other")
    assert still_other.terminal
    assert still_other.terminal_reason == "other project failure"


def test_retry_retired_does_not_clear_referenced_by_terminal_rows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.agents_sync.referenced_by_outbox import (
        ReferencedByOutboxItem,
        enqueue_referenced_by_request,
        list_referenced_by_requests,
        update_referenced_by_requests,
    )

    monkeypatch.setenv("SASE_HOME", str(tmp_path / "state"))
    sync_target = target(tmp_path, tmp_path / "remote.git", tmp_path / "sidecar")
    item = enqueue_agent_publication(
        AgentPublicationOutboxItem(
            project_key=sync_target.project_key,
            project=sync_target.project,
            local_agent="foo",
            global_agent="alice.athena.foo",
            primary_revision="a" * 40,
            local_hood="foo",
        )
    )
    cited = enqueue_referenced_by_request(
        ReferencedByOutboxItem(
            project_key="proj",
            project="Project",
            global_agent="alice.athena.worker",
            agent_url="https://example.test/agents/worker",
            primary_revision="a" * 40,
            sidecar_role="plans",
            provider="plan",
            artifact_id="plan:202608/example.md",
            repo_relpath="202608/example.md",
            identity_value=None,
            canonical_ref="plan:202608/example.md",
            destination="https://example.test/prompts/1",
            uses=1,
            published_date="2026-08-12",
        )
    )
    retire_publication(item)
    for _ in range(2):
        update_referenced_by_requests(
            "proj",
            (cited.logical_key,),
            error="write-back failed",
            increment_attempts=True,
            quarantine_threshold=2,
            terminal_reason="write-back failed",
        )
    plant_fulfilled_publication(sync_target.sidecar_path)
    _stub_mocked_sync(monkeypatch, sync_target)

    git_sync.sync_agents(("proj",), retry_retired=True)

    assert list_agent_publications("proj") == ()
    [still_cited] = list_referenced_by_requests("proj")
    assert still_cited.terminal
    assert still_cited.terminal_reason == "write-back failed"


def test_retry_retired_e2e_publishes_to_a_local_bare_remote(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "state"))
    sync_target, remote = setup_target(tmp_path)
    item = enqueue_agent_publication(
        AgentPublicationOutboxItem(
            project_key=sync_target.project_key,
            project=sync_target.project,
            local_agent="foo",
            global_agent="alice.athena.foo",
            primary_revision="a" * 40,
            local_hood="foo",
        )
    )
    retire_publication(item)
    monkeypatch.setattr(
        git_sync,
        "resolve_sync_targets",
        lambda _projects: TargetSelection((sync_target,), ()),
    )
    monkeypatch.setattr(
        git_sync,
        "require_agent_owner_identity",
        lambda: AgentOwnerIdentity("alice", "athena"),
    )
    monkeypatch.setattr(
        git_sync,
        "build_project_hood_inventory",
        lambda *_args, **_kwargs: ProjectHoodInventory(
            AgentOwnerIdentity("alice", "athena"),
            "proj",
            (),
        ),
    )

    def reconcile(_target: ProjectTarget, repo: Path, **_kwargs: object):
        plant_fulfilled_publication(repo)
        (repo / "README.md").write_text("# Agents\n", encoding="utf-8")
        (repo / "schema.json").write_text("{}\n", encoding="utf-8")
        for directory in ("users", "families", "sessions"):
            (repo / directory).mkdir(exist_ok=True)
            (repo / directory / ".gitkeep").write_text("", encoding="utf-8")
        return V2PublicationCounts(hoods_published=1)

    monkeypatch.setattr(git_sync, "reconcile_agent_hoods", reconcile)
    monkeypatch.setattr(
        "sase.agents_sync.status.rewrite_agents_sync_status_after_sync",
        lambda _projects: None,
    )

    [outcome] = git_sync.sync_agents(("proj",), retry_retired=True)

    assert outcome.error is None
    assert outcome.pushed
    assert list_agent_publications("proj") == ()
    verify = tmp_path / "verify-retired"
    git(tmp_path, "clone", str(remote), str(verify))
    assert (verify / "agents" / "alice.athena.foo" / "README.md").is_file()
    assert "foo" in (verify / "agents" / "alice.athena.foo" / "README.md").read_text()


@pytest.mark.parametrize("source_mode", ["artifacts_dir", "matching_archive"])
def test_retry_retired_e2e_legacy_research_row_recovers_linked_and_skips_unrequested_sibling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    source_mode: str,
) -> None:
    sync_target, remote, state, head_sha = setup_real_sync_env(tmp_path, monkeypatch)
    prompt_text = "Recover commit-free research.9o.final"
    if source_mode == "artifacts_dir":
        art = write_agent_artifact(
            state, "20260812120001", "research.9o.final", prompt=prompt_text
        )
        artifacts_dir: Path | None = art
    else:
        art = write_agent_artifact(
            state, "20260812120001", "research.9o.final", prompt=None
        )
        artifacts_dir = None
        archive_doc = (
            render_plan_header_block(
                (
                    PlanHeaderSection(
                        PlanHeaderSectionKind.AGENTS,
                        entries=(
                            PlanHeaderEntry(
                                "alice.athena.research.9o.final",
                                "https://example.test/agents/alice.athena.research.9o.final",
                            ),
                        ),
                    ),
                )
            )
            + "\nExisting archive prompt\n"
        )
        push_remote_file(
            tmp_path,
            remote,
            "prompts/202608/alice.athena.research.9o.final.md",
            archive_doc,
            clone_name="seed-archive",
            message="seed existing prompt archive",
        )
    # Commit-free sibling in another unrequested swarm must stay unpublished.
    write_agent_artifact(
        state, "20260812120002", "research.unrequested.solo", prompt="unrequested"
    )
    seed_legacy_research_row(
        state,
        local_agent="research.9o.final",
        primary_revision=head_sha,
        artifacts_dir=artifacts_dir,
    )

    [outcome] = git_sync.sync_agents((sync_target.project_key,), retry_retired=True)

    assert outcome.error is None
    assert outcome.pushed
    assert list_agent_publications(sync_target.project_key) == ()

    verify = clone_remote(tmp_path, remote)
    agent_page = verify / "agents" / "alice.athena.research.9o.final" / "README.md"
    assert agent_page.is_file()
    agent_md = agent_page.read_text(encoding="utf-8")
    assert "research.9o" in agent_md
    assert "hoods/research.9o/README.md" in agent_md
    assert (
        verify
        / "users"
        / "alice"
        / "machines"
        / "athena"
        / "hoods"
        / "research.9o"
        / "README.md"
    ).is_file()
    assert not (
        verify / "agents" / "alice.athena.research.unrequested.solo" / "README.md"
    ).exists()
    prompt_files = [
        p for p in (verify / "prompts").glob("*/*.md") if p.name != "README.md"
    ]
    assert prompt_files
    if source_mode == "artifacts_dir":
        assert any(prompt_text in p.read_text(encoding="utf-8") for p in prompt_files)


def test_retry_retired_e2e_recovers_linked_session_and_quarantined_flag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sync_target, remote, state, head_sha = setup_real_sync_env(tmp_path, monkeypatch)
    sess_art = write_agent_artifact(
        state,
        "20260812120010",
        "research.9o.sess--code",
        prompt="Linked session prompt",
        agent_session_name="research.9o.sess",
    )
    quarantined_art = write_agent_artifact(
        state,
        "20260812120011",
        "research.9p.quarantined",
        prompt="Quarantined prompt",
    )
    sess_item = seed_legacy_research_row(
        state,
        local_agent="research.9o.sess",
        primary_revision=head_sha,
        artifacts_dir=sess_art,
        status="retired",
    )
    quarantined_item = seed_legacy_research_row(
        state,
        local_agent="research.9p.quarantined",
        primary_revision=head_sha,
        artifacts_dir=quarantined_art,
        status="quarantined",
    )

    [first] = git_sync.sync_agents((sync_target.project_key,), retry_retired=True)
    assert first.error is None
    assert first.pushed

    remaining = list_agent_publications(sync_target.project_key)
    assert [row.logical_key for row in remaining] == [quarantined_item.logical_key]
    assert remaining[0].quarantined

    verify1 = clone_remote(tmp_path, remote, "verify-1")
    assert (verify1 / "sessions" / "alice.athena.research.9o.sess.md").is_file()
    assert (
        verify1 / "agents" / "alice.athena.research.9o.sess--code" / "README.md"
    ).is_file()
    assert (
        verify1
        / "users"
        / "alice"
        / "machines"
        / "athena"
        / "hoods"
        / "research.9o"
        / "README.md"
    ).is_file()
    assert not (
        verify1 / "agents" / "alice.athena.research.9p.quarantined" / "README.md"
    ).exists()
    assert any(
        "Linked session prompt" in p.read_text(encoding="utf-8")
        for p in (verify1 / "prompts").glob("*/*.md")
        if p.name != "README.md"
    )
    assert sess_item.logical_key not in {row.logical_key for row in remaining}

    [second] = git_sync.sync_agents(
        (sync_target.project_key,),
        retry_retired=True,
        retry_quarantined=True,
    )
    assert second.error is None
    assert second.pushed
    assert list_agent_publications(sync_target.project_key) == ()

    verify2 = clone_remote(tmp_path, remote, "verify-2")
    assert (
        verify2 / "agents" / "alice.athena.research.9p.quarantined" / "README.md"
    ).is_file()
    assert (
        verify2
        / "users"
        / "alice"
        / "machines"
        / "athena"
        / "hoods"
        / "research.9p"
        / "README.md"
    ).is_file()


def test_retry_retired_e2e_keeps_missing_source_and_grace_aged_unresolved_prompt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sync_target, remote, state, head_sha = setup_real_sync_env(tmp_path, monkeypatch)
    # Publish a snapshot with a prompt file first, then remove the local artifact
    # so only the published snapshot remembers a prompt existed (without an archive).
    unresolved_art = write_agent_artifact(
        state,
        "20260812120020",
        "research.9p.unresolved",
        prompt="Ephemeral prompt before local deletion",
    )
    identity = AgentIdentitySnapshot(AgentOwnerIdentity("alice", "athena"))
    inv = build_project_hood_inventory(sync_target, identity, git_runner=run_git)
    prepublish = clone_remote(tmp_path, remote, "prepublish")
    git(prepublish, "config", "user.name", "Tests")
    git(prepublish, "config", "user.email", "tests@example.test")
    publish_agent_hood(
        sync_target,
        prepublish,
        "research.9p.unresolved",
        identity=identity,
        inventory=inv,
    )
    git(prepublish, "add", ".")
    git(prepublish, "commit", "-m", "prepublish snapshot without prompt archive")
    git(prepublish, "push", "origin", "HEAD")
    shutil.rmtree(unresolved_art)

    missing_item = seed_legacy_research_row(
        state,
        local_agent="research.9o.missing",
        primary_revision=head_sha,
        artifacts_dir=None,
        created_at=1.0,
    )
    unresolved_item = seed_legacy_research_row(
        state,
        local_agent="research.9p.unresolved",
        primary_revision=head_sha,
        artifacts_dir=None,
        created_at=10_000.0,
    )

    # Inside deferred-prompt grace: unresolved prompt remains pending without charging attempts.
    monkeypatch.setattr(prompt_deferred.time, "time", lambda: 10_060.0)
    [inside_grace] = git_sync.sync_agents(
        (sync_target.project_key,), retry_retired=True
    )
    assert inside_grace.error is None
    by_key = {
        row.logical_key: row for row in list_agent_publications(sync_target.project_key)
    }
    assert set(by_key) == {missing_item.logical_key, unresolved_item.logical_key}
    assert by_key[unresolved_item.logical_key].attempts == 0
    assert by_key[missing_item.logical_key].attempts == 1
    assert by_key[missing_item.logical_key].last_error

    # Past deferred-prompt grace: unresolved prompt stops being pending and charges an attempt.
    monkeypatch.setattr(
        prompt_deferred.time,
        "time",
        lambda: 10_000.0 + prompt_deferred.DEFERRED_PROMPT_GRACE_SECONDS + 5.0,
    )
    [past_grace] = git_sync.sync_agents((sync_target.project_key,), retry_retired=True)
    assert past_grace.error is None
    by_key_after = {
        row.logical_key: row for row in list_agent_publications(sync_target.project_key)
    }
    assert set(by_key_after) == {missing_item.logical_key, unresolved_item.logical_key}
    assert by_key_after[unresolved_item.logical_key].attempts == 1
    assert prompt_deferred.DEFERRED_PROMPT_RESTORE_ERROR_PREFIX in (
        by_key_after[unresolved_item.logical_key].last_error or ""
    )

    verify = clone_remote(tmp_path, remote)
    assert not (
        verify / "agents" / "alice.athena.research.9o.missing" / "README.md"
    ).exists()
    assert (
        verify / "agents" / "alice.athena.research.9p.unresolved" / "README.md"
    ).is_file()


def test_retry_retired_e2e_parks_withheld_content_without_attempt_charges(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_marker_scanner(monkeypatch)
    sync_target, remote, state, head_sha = setup_real_sync_env(tmp_path, monkeypatch)
    secret = f"Prompt carrying {PROTECTION_MARKER.decode()} token\n"
    art = write_agent_artifact(
        state,
        "20260812120030",
        "research.9o.secret",
        prompt=secret,
    )
    item = seed_legacy_research_row(
        state,
        local_agent="research.9o.secret",
        primary_revision=head_sha,
        artifacts_dir=art,
    )

    [outcome] = git_sync.sync_agents((sync_target.project_key,), retry_retired=True)

    assert outcome.error is None
    [row] = list_agent_publications(sync_target.project_key)
    assert row.logical_key == item.logical_key
    assert row.is_parked
    assert row.attempts == 0
    assert not row.terminal

    verify = clone_remote(tmp_path, remote)
    for path in verify.rglob("*"):
        if path.is_file() and ".git" not in path.parts:
            assert PROTECTION_MARKER not in path.read_bytes()


def test_retry_retired_e2e_failed_push_and_missing_revision_sha_keep_outbox_rows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sync_target, remote, state, head_sha = setup_real_sync_env(tmp_path, monkeypatch)
    art = write_agent_artifact(
        state,
        "20260812120040",
        "research.9o.final",
        prompt="Prompt for retryable push",
    )
    linked_item = seed_legacy_research_row(
        state,
        local_agent="research.9o.final",
        primary_revision=head_sha,
        artifacts_dir=art,
        scope="linked",
    )
    missing_sha = "b" * 40
    revision_item = seed_legacy_research_row(
        state,
        local_agent="research.9o.final",
        primary_revision=missing_sha,
        artifacts_dir=art,
        scope="revision",
    )

    def fail_push(
        cwd: Path,
        args: list[str],
        *,
        network: bool = False,
        op: str = "",
    ) -> subprocess.CompletedProcess[str]:
        if op == "agents_sync.push":
            return subprocess.CompletedProcess(args, 1, "", "simulated push failure")
        return run_git(cwd, args, network=network, op=op)

    [failed] = git_sync.sync_agents(
        (sync_target.project_key,),
        retry_retired=True,
        git_runner=fail_push,
    )
    assert failed.error is not None
    assert not failed.pushed
    after_fail = {
        row.logical_key: row for row in list_agent_publications(sync_target.project_key)
    }
    assert set(after_fail) == {linked_item.logical_key, revision_item.logical_key}
    assert not after_fail[linked_item.logical_key].terminal
    assert after_fail[linked_item.logical_key].attempts == 0

    [recovered] = git_sync.sync_agents(
        (sync_target.project_key,),
        retry_retired=True,
    )
    assert recovered.error is None
    assert recovered.pushed

    remaining = list_agent_publications(sync_target.project_key)
    assert [row.logical_key for row in remaining] == [revision_item.logical_key]
    assert remaining[0].attempts == 1
    assert remaining[0].last_error

    verify = clone_remote(tmp_path, remote)
    assert (
        verify / "agents" / "alice.athena.research.9o.final" / "README.md"
    ).is_file()


def test_retry_retired_e2e_bounded_retry_limit_keeps_unselected_rows_intact(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sync_target, remote, state, head_sha = setup_real_sync_env(tmp_path, monkeypatch)
    first_art = write_agent_artifact(
        state,
        "20260812120050",
        "research.9o.first",
        prompt="First bounded retry",
    )
    second_art = write_agent_artifact(
        state,
        "20260812120051",
        "research.9p.second",
        prompt="Second bounded retry",
    )
    first_item = seed_legacy_research_row(
        state,
        local_agent="research.9o.first",
        primary_revision=head_sha,
        artifacts_dir=first_art,
    )
    second_item = seed_legacy_research_row(
        state,
        local_agent="research.9p.second",
        primary_revision=head_sha,
        artifacts_dir=second_art,
    )

    [outcome] = git_sync.sync_agents(
        (sync_target.project_key,),
        retry_retired=True,
        retry_limit=1,
    )

    assert outcome.error is None
    remaining = list_agent_publications(sync_target.project_key)
    assert len(remaining) == 1
    unselected = remaining[0]
    assert unselected.logical_key in {first_item.logical_key, second_item.logical_key}
    assert unselected.terminal
    selected = (
        second_item if unselected.logical_key == first_item.logical_key else first_item
    )

    verify = clone_remote(tmp_path, remote)
    assert (verify / "agents" / selected.global_agent / "README.md").is_file()
    assert not (verify / "agents" / unselected.global_agent / "README.md").exists()


def test_retry_retired_e2e_concurrent_enqueue_and_push_rejection_recomputes_with_stable_requests(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sync_target, remote, state, head_sha = setup_real_sync_env(tmp_path, monkeypatch)
    art = write_agent_artifact(
        state,
        "20260812120060",
        "research.9o.final",
        prompt="Prompt recomputed after push rejection",
    )
    concurrent_art = write_agent_artifact(
        state,
        "20260812120061",
        "research.9p.concurrent",
        prompt="Concurrently enqueued later",
    )
    retired_item = seed_legacy_research_row(
        state,
        local_agent="research.9o.final",
        primary_revision=head_sha,
        artifacts_dir=art,
    )

    concurrent_item = AgentPublicationOutboxItem(
        project_key="proj",
        project="Project",
        local_agent="research.9p.concurrent",
        global_agent="alice.athena.research.9p.concurrent",
        primary_revision=head_sha,
        local_hood="research.9p",
        artifacts_dir=str(concurrent_art),
        scope="linked",
    )
    push_ops: list[str] = []

    def push_conflict_once(
        cwd: Path,
        args: list[str],
        *,
        network: bool = False,
        op: str = "",
    ) -> subprocess.CompletedProcess[str]:
        if op in {"agents_sync.push", "agents_sync.retry_push"}:
            push_ops.append(op)
            if len(push_ops) == 1:
                enqueue_agent_publication(concurrent_item)
                push_remote_file(
                    tmp_path,
                    remote,
                    "notes/competitor.md",
                    "concurrent writer commit\n",
                    clone_name="competitor-push",
                    message="competing push",
                )
        return run_git(cwd, args, network=network, op=op)

    [outcome] = git_sync.sync_agents(
        (sync_target.project_key,),
        retry_retired=True,
        git_runner=push_conflict_once,
    )

    assert outcome.error is None
    assert outcome.pushed
    assert push_ops == ["agents_sync.push", "agents_sync.retry_push"]

    remaining = list_agent_publications(sync_target.project_key)
    assert [row.logical_key for row in remaining] == [concurrent_item.logical_key]
    assert remaining[0].attempts == 0
    assert retired_item.logical_key not in {row.logical_key for row in remaining}

    verify = clone_remote(tmp_path, remote)
    assert (verify / "notes" / "competitor.md").is_file()
    assert (
        verify / "agents" / "alice.athena.research.9o.final" / "README.md"
    ).is_file()
    assert not (
        verify / "agents" / "alice.athena.research.9p.concurrent" / "README.md"
    ).exists()
