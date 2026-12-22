"""End-to-end retry-retired tests that publish recovered rows to a bare remote."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.agents_sync import git_sync
from sase.agents_sync.inventory import ProjectHoodInventory
from sase.agents_sync.models import ProjectTarget, TargetSelection
from sase.agents_sync.publication_outbox import (
    AgentPublicationOutboxItem,
    enqueue_agent_publication,
    list_agent_publications,
)
from sase.agents_sync.v2_models import V2PublicationCounts
from sase.core.agent_identity_facade import AgentOwnerIdentity
from sase.sdd.plan_header_block import (
    PlanHeaderEntry,
    PlanHeaderSection,
    PlanHeaderSectionKind,
    render_plan_header_block,
)

from tests.agents_sync.commit_publication_fixtures import git, setup_target
from tests.agents_sync.git_sync_fixtures import plant_fulfilled_publication
from tests.agents_sync.test_git_sync_outbox._helpers import retire_publication
from tests.agents_sync.test_git_sync_outbox._real_sync_helpers import (
    clone_remote,
    push_remote_file,
    seed_legacy_research_row,
    setup_real_sync_env,
    write_agent_artifact,
)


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
