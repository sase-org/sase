"""Tests for the one hosted-page dispatch behind every Links table cell."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.agents_sync.models import ProjectTarget, TargetSelection
from sase.core.agent_identity_facade import AgentIdentitySnapshot, AgentOwnerIdentity
from sase.sdd._artifact_link_projection import render_artifact_link_projection
from sase.sdd.hosted_artifact_links import foreign_agent_page_path
from sase.sdd.hosted_links import HostedLinkResolver
from sase.sdd.store import SddStore
from tests.sdd._hosted_artifact_link_helpers import (
    BEADS_BLOB,
    CORE_COMMIT,
    PLANS_BLOB,
    PRIMARY_COMMIT,
    PRIMARY_REMOTE,
    RESEARCH_BLOB,
    FakeGit,
    hosted_sidecars,
    stub_stitch_repositories,
)

_AGENTS_REMOTE = "git@github.com:sase-org/sase--agents.git"
_AGENTS_BLOB = "https://github.com/sase-org/sase--agents/blob/main"
_SHA = "abcdef1234567"


def test_research_links_from_the_recorded_remote_without_a_clone(
    tmp_path: Path,
) -> None:
    sidecars = hosted_sidecars(tmp_path, research_cloned=False)

    assert not sidecars.research.exists()
    assert sidecars.resolver.artifact_url("research:202612/a b/report.md") == (
        f"{RESEARCH_BLOB}/202612/a%20b/report.md"
    )
    # No git call was needed to resolve the uncloned sidecar.
    assert not any(cwd == sidecars.research for cwd, _args in sidecars.git.calls)


def test_research_links_render_identically_with_and_without_a_clone(
    tmp_path: Path,
) -> None:
    rows = [
        {
            "source_ref": "plan:202612/x.md",
            "relation": "derives-from",
            "target_ref": "research:202612/x/x__final.md",
            "description": "final report",
            "origin": "manual",
            "uses": 1,
        }
    ]
    rendered = []
    for name, cloned in (("absent", False), ("present", True)):
        sidecars = hosted_sidecars(
            tmp_path / name,
            research_cloned=cloned,
            research_branch="trunk",
        )
        rendered.append(
            render_artifact_link_projection(
                "# X\n",
                artifact_id="plan:202612/x.md",
                rows=rows,
                resolver=sidecars.resolver,
            )
        )

    assert rendered[0] == rendered[1]
    assert f"{RESEARCH_BLOB}/202612/x/x__final.md" in rendered[0]


def test_unrecorded_document_kinds_have_no_hosted_page(tmp_path: Path) -> None:
    resolver = hosted_sidecars(tmp_path, research_cloned=True).resolver

    assert resolver.artifact_url("job:nightly/run.md") is None
    assert resolver.artifact_url("notes:202612/x.md") is None


def test_plan_and_bead_refs_keep_their_existing_pages(tmp_path: Path) -> None:
    resolver = hosted_sidecars(tmp_path, research_cloned=False).resolver

    assert resolver.artifact_url("plan:202612/x.md") == f"{PLANS_BLOB}/202612/x.md"
    assert resolver.artifact_url("plan:202612/x.md#L3-L5") == (
        f"{PLANS_BLOB}/202612/x.md"
    )
    assert resolver.artifact_url("bead:sase-12") == resolver.bead_url("sase-12")
    assert (resolver.artifact_url("bead:sase-12") or "").startswith(BEADS_BLOB)


def test_in_tree_document_path_keeps_the_sdd_kind_prefix(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "sdd" / "research").mkdir(parents=True)
    store = SddStore("in_tree", repo / "sdd", repo)
    git = FakeGit(branches={repo: "main"}, remotes={repo: PRIMARY_REMOTE})
    resolver = HostedLinkResolver(store, primary_root=repo, git_runner=git)

    assert resolver.artifact_url("research:202612/r.md") == (
        "https://github.com/sase-org/sase/blob/main/sdd/research/202612/r.md"
    )
    # A kind this checkout does not store stays unlinked.
    assert resolver.artifact_url("job:202612/r.md") is None


def test_stitch_refs_link_to_their_own_repository(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sidecars = hosted_sidecars(tmp_path, research_cloned=False)
    stub_stitch_repositories(monkeypatch, sidecars)
    resolver = sidecars.resolver

    assert resolver.artifact_url(f"stitch:sase@{_SHA}") == f"{PRIMARY_COMMIT}/{_SHA}"
    assert resolver.artifact_url(f"stitch:sase-core@{_SHA}") == (
        f"{CORE_COMMIT}/{_SHA}"
    )
    assert resolver.artifact_url(f"stitch:core@{_SHA}") == f"{CORE_COMMIT}/{_SHA}"
    assert resolver.artifact_url(f"commit:sase-core@{_SHA}") == (
        f"{CORE_COMMIT}/{_SHA}"
    )
    assert resolver.artifact_url(f"stitch:{_SHA}") == f"{PRIMARY_COMMIT}/{_SHA}"
    assert resolver.artifact_url(f"stitch:unknown-repo@{_SHA}") is None


def test_stitch_repository_inventory_is_built_once_per_resolver(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sidecars = hosted_sidecars(tmp_path, research_cloned=False)
    calls = 0

    def context(*, is_home_mode: bool) -> object:
        nonlocal calls
        calls += 1
        raise RuntimeError("no workspace")

    monkeypatch.setattr(
        "sase.artifact_ref_context.launch_artifact_ref_context",
        context,
    )

    assert sidecars.resolver.artifact_url(f"stitch:sase@{_SHA}") is None
    assert sidecars.resolver.artifact_url(f"stitch:sase-core@{_SHA}") is None
    assert calls == 1


@pytest.mark.parametrize(
    "ref",
    [
        "file:explicit:0123456789abcdef01234567",
        "patch:foo",
        "job:foo",
        "",
        "garbage",
        "research:../escape.md",
        "bead:sase-12#L3",
        "commit:not-a-sha",
    ],
)
def test_refs_without_a_hosted_page_return_none_without_raising(
    tmp_path: Path,
    ref: str,
) -> None:
    resolver = hosted_sidecars(tmp_path, research_cloned=True).resolver

    if ref == "bead:sase-12#L3":
        # A fragment never changes the hosting page.
        assert resolver.artifact_url(ref) == resolver.bead_url("sase-12")
    else:
        assert resolver.artifact_url(ref) is None


def _foreign_snapshot() -> AgentIdentitySnapshot:
    return AgentIdentitySnapshot(
        AgentOwnerIdentity("alice", "athena"),
        ("athena",),
        ("alice.athena", "alice.apollo", "athena", "apollo"),
    )


def _agents_resolver(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[HostedLinkResolver, Path]:
    primary = tmp_path / "primary"
    primary.mkdir()
    sidecar = tmp_path / "agents"
    (sidecar / ".git").mkdir(parents=True)
    target = ProjectTarget(
        "sase",
        "sase",
        primary,
        (primary.resolve(),),
        sidecar,
        _AGENTS_REMOTE,
    )
    monkeypatch.setattr(
        "sase.agents_sync.targets.resolve_sync_targets",
        lambda _projects: TargetSelection((target,), ()),
    )
    monkeypatch.setattr(
        "sase.agent.names.get_reserved_agent_session_names_for_display",
        lambda: set(),
    )
    snapshot = _foreign_snapshot()
    monkeypatch.setattr(
        AgentIdentitySnapshot,
        "current",
        classmethod(lambda _cls: snapshot),
    )
    plans = tmp_path / "plans"
    plans.mkdir()
    resolver = HostedLinkResolver(
        SddStore("sidecar_repos", plans, plans),
        project="sase",
        primary_root=primary,
        git_runner=FakeGit(branches={sidecar: "main"}),
    )
    return resolver, sidecar


def test_foreign_owner_agent_links_to_its_session_page(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resolver, sidecar = _agents_resolver(tmp_path, monkeypatch)
    page = sidecar / "sessions" / "alice.apollo.j6.md"
    page.parent.mkdir()
    page.touch()

    assert resolver.artifact_url("agent:alice.apollo.j6") == (
        f"{_AGENTS_BLOB}/sessions/alice.apollo.j6.md"
    )


def test_foreign_owner_agent_falls_back_to_its_link_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resolver, _sidecar = _agents_resolver(tmp_path, monkeypatch)

    # A bare sibling-machine root belongs to the current user on that machine.
    assert resolver.agent_url("apollo.bar") == (
        f"{_AGENTS_BLOB}/agents/alice.apollo.bar/README.md"
    )
    assert resolver.agent_url("alice.apollo.foo.bar--code") == (
        f"{_AGENTS_BLOB}/sessions/alice.apollo.foo.bar.md"
    )
    # The current owner's agents keep their local resolution.
    assert resolver.agent_url("alice.athena.j6") == (
        f"{_AGENTS_BLOB}/agents/alice.athena.j6/README.md"
    )


def test_foreign_agent_page_path_ignores_unknown_owner_roots(tmp_path: Path) -> None:
    snapshot = _foreign_snapshot()

    assert foreign_agent_page_path("bob.zeus.foo", snapshot, agents_sidecar=None) is (
        None
    )
    assert foreign_agent_page_path("foo", snapshot, agents_sidecar=None) is None
    assert foreign_agent_page_path(
        "alice.apollo.foo",
        snapshot,
        agents_sidecar=tmp_path,
    ) == ("agents/alice.apollo.foo/README.md")
