"""Helpers for real bare-remote retry-retired sync end-to-end tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sase import config as sase_config
from sase.agents_sync import (
    _commit_publication_support as publication_support,
    git_sync,
    targets as agents_sync_targets,
)
from sase.agents_sync.models import ProjectTarget, TargetSelection
from sase.agents_sync.prompt_archive import publish as archive_publish
from sase.agents_sync.publication_outbox import (
    AgentPublicationOutboxItem,
    enqueue_agent_publication,
    update_agent_publications,
)
from sase.core.agent_identity_facade import AgentOwnerIdentity

from tests.agents_sync.commit_publication_fixtures import git, setup_target
from tests.agents_sync.test_deferred_prompt_archive._helpers import HostedLinks
from tests.agents_sync.test_git_sync_outbox._helpers import retire_publication


def setup_real_sync_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    name: str = "real",
) -> tuple[ProjectTarget, Path, Path, str]:
    """Create a real primary/remote/sidecar project with minimal external stubs."""
    root = tmp_path / name
    root.mkdir()
    state = root / "state"
    monkeypatch.setenv("SASE_HOME", str(state))
    sync_target, remote = setup_target(root)
    primary = sync_target.primary_checkout
    git(primary, "init", "-q")
    git(primary, "config", "user.name", "Tests")
    git(primary, "config", "user.email", "tests@example.test")
    (primary / "README.md").write_text("base\n", encoding="utf-8")
    git(primary, "add", "README.md")
    git(primary, "commit", "-m", "base commit")
    head_sha = git(primary, "rev-parse", "HEAD").stdout.strip()

    project_dir = state / "projects" / "proj"
    project_dir.mkdir(parents=True)
    (project_dir / "proj.sase").write_text("NAME: Project\n", encoding="utf-8")

    owner = AgentOwnerIdentity("alice", "athena")
    selection = TargetSelection((sync_target,), ())
    for module in (
        git_sync,
        agents_sync_targets,
        publication_support,
        archive_publish,
    ):
        monkeypatch.setattr(
            module,
            "resolve_sync_targets",
            lambda _projects, _sel=selection: _sel,
        )
    for module in (
        git_sync,
        sase_config,
        publication_support,
        archive_publish,
    ):
        if hasattr(module, "require_agent_owner_identity"):
            monkeypatch.setattr(
                module,
                "require_agent_owner_identity",
                lambda _owner=owner: _owner,
            )
    monkeypatch.setattr(
        archive_publish, "_hosted_resolver", lambda *_args: HostedLinks()
    )
    monkeypatch.setattr("sase.file_references.format_with_prettier", lambda text: text)
    monkeypatch.setattr(
        "sase.agents_sync.status.rewrite_agents_sync_status_after_sync",
        lambda _projects: None,
    )
    return sync_target, remote, state, head_sha


def write_agent_artifact(
    state: Path,
    timestamp: str,
    local_name: str,
    *,
    prompt: str | None = None,
    agent_session_name: str | None = None,
) -> Path:
    """Create minimal ace-run agent artifacts under ``SASE_HOME``."""
    artifact = state / "projects" / "proj" / "artifacts" / "ace-run" / timestamp
    artifact.mkdir(parents=True, exist_ok=True)
    if prompt is not None:
        (artifact / "raw_prompt.md").write_text(prompt, encoding="utf-8")
    meta: dict[str, object] = {
        "name": local_name,
        "artifact_agent_id": timestamp,
        "model": "gpt",
    }
    if agent_session_name is not None:
        meta["agent_session_name"] = agent_session_name
    (artifact / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    (artifact / "done.json").write_text(
        json.dumps(
            {
                "name": local_name,
                "outcome": "completed",
                "finished_at": "2026-08-12T12:01:00+00:00",
            }
        ),
        encoding="utf-8",
    )
    return artifact


def seed_legacy_research_row(
    state: Path,
    *,
    local_agent: str,
    primary_revision: str,
    artifacts_dir: Path | None = None,
    scope: str = "linked",
    status: str = "retired",
    created_at: float | None = None,
) -> AgentPublicationOutboxItem:
    """Enqueue an outbox row stamped with legacy ``local_hood='research'``."""
    item = enqueue_agent_publication(
        AgentPublicationOutboxItem(
            project_key="proj",
            project="Project",
            local_agent=local_agent,
            global_agent=f"alice.athena.{local_agent}",
            primary_revision=primary_revision,
            local_hood="research",
            artifacts_dir=str(artifacts_dir) if artifacts_dir is not None else None,
            scope=scope,  # type: ignore[arg-type]
        )
    )
    if status == "retired":
        retire_publication(item, "legacy retired")
    elif status == "quarantined":
        for _ in range(2):
            update_agent_publications(
                "proj",
                (item.logical_key,),
                error="prior transient failure",
                increment_attempts=True,
                quarantine_threshold=2,
            )

    outbox_path = state / "projects" / "proj" / "agents-publication-outbox.json"
    payload = json.loads(outbox_path.read_text(encoding="utf-8"))
    for row in payload["items"]:
        if (
            row["global_agent"] == item.global_agent
            and row["primary_revision"] == primary_revision
        ):
            row["local_hood"] = "research"
            if created_at is not None:
                row["created_at"] = created_at
    outbox_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return item


def push_remote_file(
    tmp_path: Path,
    remote: Path,
    relpath: str,
    content: str,
    *,
    clone_name: str = "competitor",
    message: str = "remote update",
) -> None:
    """Push a file update directly to the bare remote from a peer clone."""
    clone = tmp_path / clone_name
    if not clone.exists():
        git(tmp_path, "clone", str(remote), str(clone))
        git(clone, "config", "user.name", "Other")
        git(clone, "config", "user.email", "other@example.test")
    else:
        git(clone, "pull", "--rebase")
    target_path = clone / relpath
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(content, encoding="utf-8")
    git(clone, "add", relpath)
    git(clone, "commit", "-m", message)
    git(clone, "push", "origin", "HEAD")


def clone_remote(tmp_path: Path, remote: Path, name: str = "verify") -> Path:
    """Clone the bare remote into a fresh verification checkout."""
    verify = tmp_path / name
    git(tmp_path, "clone", str(remote), str(verify))
    return verify
