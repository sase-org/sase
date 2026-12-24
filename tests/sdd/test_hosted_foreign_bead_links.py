"""Tests for linking another project's beads to that project's pages."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from sase.bead import cross_project
from sase.core.project_lifecycle_wire import ProjectRecordWire
from sase.sdd._artifact_link_projection import render_artifact_link_projection
from sase.sdd.store import write_sdd_store_record
from tests.sdd._hosted_artifact_link_helpers import (
    BEADS_BLOB,
    BEADS_REMOTE,
    hosted_sidecars,
)

_BOB_BLOB = "https://github.com/bobs-org/bob-cli--beads/blob/HEAD"


def _project(
    root: Path,
    name: str,
    *,
    owner: str = "bobs-org",
    beads_remote: str | None = "",
    aliases: tuple[str, ...] = (),
) -> ProjectRecordWire:
    """Record a project whose beads sidecar is known but never cloned.

    ``beads_remote=None`` records a store without a beads sidecar.
    """

    workspace = root / name
    workspace.mkdir(parents=True)
    sidecars = {
        "plans": {
            "repo": f"{owner}/{name}--plans",
            "remote_url": f"git@github.com:{owner}/{name}--plans.git",
        }
    }
    if beads_remote is not None:
        sidecars["beads"] = {
            "repo": f"{owner}/{name}--beads",
            "remote_url": beads_remote or f"git@github.com:{owner}/{name}--beads.git",
        }
    write_sdd_store_record(
        workspace,
        {
            "schema_version": 3 if beads_remote is not None else 2,
            "storage": "sidecar_repos",
            "provider": "github",
            "host": "github.com",
            "discovery": "found",
            "sidecars": sidecars,
        },
    )
    return ProjectRecordWire(
        schema_version=1,
        project_name=f"gh_{owner}__{name}",
        project_dir=str(root / "projects" / name),
        project_file=str(root / "projects" / name / f"{name}.sase"),
        archive_file=None,
        workspace_dir=str(workspace),
        state="enabled",
        state_explicit=True,
        system_managed=False,
        active_claim_count=0,
        launchable=True,
        aliases=list(aliases),
        display_name=name,
    )


def _enable(
    monkeypatch: pytest.MonkeyPatch, *records: ProjectRecordWire
) -> list[tuple[Any, ...]]:
    """Make *records* the enabled projects and return the lookups made."""

    lookups: list[tuple[Any, ...]] = []

    def list_records(*args: Any, **_kwargs: Any) -> list[ProjectRecordWire]:
        lookups.append(args)
        assert args[1] == "enabled"
        return list(records)

    monkeypatch.setattr(cross_project, "list_project_records", list_records)
    return lookups


def _row(target_ref: str) -> dict[str, Any]:
    return {
        "source_ref": "bead:sase-12",
        "relation": "related",
        "target_ref": target_ref,
        "description": "same failure",
        "origin": "manual",
        "uses": 1,
    }


def test_foreign_bead_links_to_its_own_project_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    resolver = hosted_sidecars(tmp_path / "sase", research_cloned=False).resolver
    _enable(monkeypatch, _project(tmp_path, "bob-cli", aliases=("bob",)))

    assert resolver.artifact_url("bead:bob-cli-15m") == (
        f"{_BOB_BLOB}/pages/bob-cli-15m/README.md"
    )
    assert resolver.artifact_url("bead:bob-cli-15m.1.2") == (
        f"{_BOB_BLOB}/pages/bob-cli-15m/bob-cli-15m.1.2.md"
    )
    assert resolver.artifact_url("bead:bob-7") == f"{_BOB_BLOB}/pages/bob-7/README.md"


def test_foreign_bead_link_ignores_whether_its_store_is_cloned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    urls = []
    for name, cloned in (("absent", False), ("present", True)):
        root = tmp_path / name
        _enable(monkeypatch, _project(root, "bob-cli"))
        if cloned:
            clone = root / "bob-cli" / "sase" / "repos" / "beads"
            clone.mkdir(parents=True)
            (clone / "config.json").write_text('{"issue_prefix": "other"}')
        sidecars = hosted_sidecars(root / "sase", research_cloned=False)
        urls.append(sidecars.resolver.artifact_url("bead:bob-cli-15m"))
        # The other project's repository is never asked for its branch.
        assert sidecars.git.calls == []

    assert urls[0] == urls[1] == f"{_BOB_BLOB}/pages/bob-cli-15m/README.md"


def test_bead_without_a_hosted_owner_stays_plain_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    resolver = hosted_sidecars(tmp_path / "sase", research_cloned=False).resolver
    unrecorded = _project(tmp_path, "unrecorded")
    (tmp_path / "unrecorded" / ".sase" / "sdd-store.json").unlink()
    _enable(
        monkeypatch,
        _project(tmp_path, "unhosted", beads_remote=None),
        unrecorded,
        _project(tmp_path, "first", aliases=("shared",)),
        _project(tmp_path, "second", aliases=("shared",)),
    )

    assert resolver.artifact_url("bead:nobody-1") is None
    assert resolver.artifact_url("bead:unhosted-1") is None
    assert resolver.artifact_url("bead:unrecorded-1") is None
    assert resolver.artifact_url("bead:shared-1") is None


def test_unreadable_store_record_stays_plain_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    resolver = hosted_sidecars(tmp_path / "sase", research_cloned=False).resolver
    _enable(monkeypatch, _project(tmp_path, "bob-cli"))
    (tmp_path / "bob-cli" / ".sase" / "sdd-store.json").write_text("{not json")

    assert resolver.artifact_url("bead:bob-cli-15m") is None
    assert resolver.artifact_url("bead:sase-12") == resolver.bead_url("sase-12")


def test_local_beads_keep_the_local_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    resolver = hosted_sidecars(tmp_path / "store", research_cloned=False).resolver
    _enable(
        monkeypatch,
        _project(tmp_path, "bob-cli"),
        _project(
            tmp_path,
            "sase",
            beads_remote=BEADS_REMOTE,
            owner="sase-org",
            aliases=("old-sase",),
        ),
    )

    for bead_id in ("sase-12", "sase-12.1", "old-sase-3", "gh_sase-org__sase-4"):
        url = resolver.artifact_url(f"bead:{bead_id}")
        assert url == resolver.bead_url(bead_id)
        assert url is not None and url.startswith(f"{BEADS_BLOB}/pages/")


def test_page_with_only_local_links_is_byte_for_byte_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    resolver = hosted_sidecars(tmp_path / "sase", research_cloned=False).resolver
    _enable(monkeypatch, _project(tmp_path, "bob-cli"))

    class StoreLocalLinks:
        """Every bead on this project's pages, as links once resolved."""

        def artifact_url(self, artifact_ref: str) -> str | None:
            return resolver.bead_url(artifact_ref.removeprefix("bead:"))

    def render(links: Any, *targets: str) -> str:
        return render_artifact_link_projection(
            "# X\n",
            artifact_id="bead:sase-12",
            rows=[_row(target) for target in targets],
            resolver=links,
        )

    local = ("bead:sase-13", "bead:sase-14.2")
    assert render(resolver, *local) == render(StoreLocalLinks(), *local)
    assert f"{BEADS_BLOB}/pages/sase-14/sase-14.2.md" in render(resolver, *local)
    foreign = render(resolver, *local, "bead:bob-cli-15m", "bead:nobody-1")
    assert f"{_BOB_BLOB}/pages/bob-cli-15m/README.md" in foreign
    assert "bead:nobody-1" in foreign
    assert "pages/nobody-1" not in foreign


def test_each_project_is_looked_up_once_per_resolver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sidecars = hosted_sidecars(tmp_path / "sase", research_cloned=False)
    lookups = _enable(monkeypatch, _project(tmp_path, "bob-cli"))

    for number in range(25):
        assert sidecars.resolver.artifact_url(f"bead:bob-cli-{number}")
        assert sidecars.resolver.artifact_url(f"bead:nobody-{number}") is None
        assert sidecars.resolver.artifact_url(f"bead:sase-{number}")

    assert len(lookups) == 2
    # Only this project's own branch is ever resolved.
    assert len(sidecars.git.calls) == 1
