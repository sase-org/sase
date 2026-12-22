"""Publication entry points request only the hoods they publish."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.agents_sync import (
    _commit_publication_locked as publication_locked,
    _commit_publication_support as publication_support,
    publication,
)
from sase.agents_sync.git import run_git
from sase.agents_sync.inventory_models import ProjectHoodInventory
from sase.agents_sync.io import AgentsSyncFormatError
from sase.agents_sync.models import ProjectTarget, TargetSelection
from sase.agents_sync.publication_outbox import (
    AgentPublicationOutboxItem,
    enqueue_agent_publication,
)
from sase.core.agent_identity_facade import AgentIdentitySnapshot
from tests.agents_sync._inventory_scope_helpers import IDENTITY, OWNER
from tests.agents_sync.commit_publication_fixtures import (
    fulfilled_completion,
    setup_target,
)
from tests.agents_sync.inventory_fixtures import make_target


def test_publish_agent_hood_builds_inventory_for_that_hood_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    def build(
        _target: ProjectTarget,
        _identity: AgentIdentitySnapshot,
        **kwargs: object,
    ) -> ProjectHoodInventory:
        captured.update(kwargs)
        return ProjectHoodInventory(OWNER, "proj", ())

    monkeypatch.setattr(publication, "build_project_hood_inventory", build)
    with pytest.raises(AgentsSyncFormatError, match="has no publishable runs"):
        publication.publish_agent_hood(
            make_target(tmp_path),
            tmp_path / "sidecar",
            "foo.bar",
            identity=IDENTITY,
        )

    assert captured["requested_hoods"] == frozenset({"foo"})


def test_commit_drain_passes_selected_hoods_to_inventory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "state"))
    target, _remote = setup_target(tmp_path)
    monkeypatch.setattr(
        publication_support,
        "resolve_sync_targets",
        lambda _projects: TargetSelection((target,), ()),
    )
    monkeypatch.setattr(
        publication_support, "require_agent_owner_identity", lambda: OWNER
    )
    captured: dict[str, object] = {}

    def build(*_args: object, **kwargs: object) -> ProjectHoodInventory:
        captured["requested_hoods"] = kwargs.get("requested_hoods")
        return ProjectHoodInventory(OWNER, "proj", ())

    monkeypatch.setattr(publication_locked, "build_project_hood_inventory", build)
    monkeypatch.setattr(
        "sase.agents_sync.publication_completion.publication_request_completion",
        fulfilled_completion,
    )
    monkeypatch.setattr(
        "sase.agents_sync.prompt_archive.deferred.restore_deferred_prompt_archives",
        lambda *_args, **_kwargs: {},
    )
    for hood, revision in (("alpha", "a" * 40), ("beta", "b" * 40)):
        enqueue_agent_publication(
            AgentPublicationOutboxItem(
                project_key="proj",
                project="Project",
                local_agent=f"{hood}--code",
                global_agent=f"alice.athena.{hood}--code",
                primary_revision=revision,
                local_hood=hood,
            )
        )

    publication_locked.publish_queued_locked(target, OWNER, run_git)

    assert captured["requested_hoods"] == frozenset({"alpha", "beta"})
