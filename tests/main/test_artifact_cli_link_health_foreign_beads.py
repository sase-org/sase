"""Dangling checks for beads that belong to another project."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.artifact_cli._link_health_refs import dangling_refs
from sase.bead import cross_project
from sase.bead.model import IssueType
from sase.bead.project import BeadProject
from sase.core.project_lifecycle_wire import ProjectRecordWire
from sase.sdd.artifact_link_store import ArtifactLinkStore
from tests._conftest_environment import redirect_sase_home


def _bead_store(root: Path, prefix: str) -> tuple[Path, str]:
    """Create a real bead store with one bead and return its directory and ID."""

    with BeadProject.init(root):
        pass
    beads_dir = root / "sdd" / "beads"
    config_path = beads_dir / "config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config_path.write_text(
        json.dumps({**config, "issue_prefix": prefix}), encoding="utf-8"
    )
    with BeadProject(root) as project:
        issue = project.create("Bead", IssueType.TASK, task_type="bug", size="small")
    assert issue.id.startswith(f"{prefix}-")
    return beads_dir, issue.id


def _project(name: str, workspace: Path) -> ProjectRecordWire:
    return ProjectRecordWire(
        schema_version=1,
        project_name=f"gh_org__{name}",
        project_dir=str(workspace / "project"),
        project_file=str(workspace / "project" / f"{name}.sase"),
        archive_file=None,
        workspace_dir=str(workspace),
        state="enabled",
        state_explicit=True,
        system_managed=False,
        active_claim_count=0,
        launchable=True,
        display_name=name,
    )


def _enable(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    stores: dict[str, Path | None],
) -> None:
    records = [_project(name, tmp_path / name) for name in stores]
    monkeypatch.setattr(cross_project, "list_project_records", lambda *a, **k: records)
    monkeypatch.setattr(
        "sase.bead.store_locator.canonical_beads_dir_for_project",
        lambda project: stores[project.removeprefix("gh_org__")],
    )


def _dangling(
    store: ArtifactLinkStore,
    *bead_ids: str,
    resolved: list[str] | None = None,
) -> list[str]:
    def resolve(ref: str, **_kwargs: object) -> Any:
        assert resolved is not None, f"{ref} fell back to artifact resolution"
        resolved.append(ref)
        return SimpleNamespace(resolution=SimpleNamespace(status="missing"))

    dangling, unpublished = dangling_refs(
        [
            {"source_ref": f"bead:{bead_ids[0]}", "target_ref": f"bead:{bead_id}"}
            for bead_id in bead_ids
        ],
        store,
        context=SimpleNamespace(),  # type: ignore[arg-type]
        resolve_reference=resolve,
    )
    assert unpublished == []
    return dangling


@pytest.fixture
def local(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[ArtifactLinkStore, str]:
    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    beads_dir, bead_id = _bead_store(tmp_path / "here", "here")
    store = ArtifactLinkStore(
        project_key="gh_org__here", sidecar_roots={}, beads_dir=beads_dir
    )
    return store, bead_id


def test_foreign_bead_is_checked_against_its_own_store(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    local: tuple[ArtifactLinkStore, str],
) -> None:
    store, local_id = local
    other_dir, other_id = _bead_store(tmp_path / "other", "other")
    _enable(monkeypatch, tmp_path, {"here": store.beads_dir, "other": other_dir})

    assert _dangling(store, local_id, other_id) == []
    assert _dangling(store, local_id, other_id, "other-zz9") == ["bead:other-zz9"]


def test_missing_local_bead_is_still_dangling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    local: tuple[ArtifactLinkStore, str],
) -> None:
    store, local_id = local
    _enable(monkeypatch, tmp_path, {"here": store.beads_dir})

    assert _dangling(store, local_id, "here-zz9", "zz9") == [
        "bead:here-zz9",
        "bead:zz9",
    ]


def test_bead_that_cannot_be_checked_is_skipped(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    local: tuple[ArtifactLinkStore, str],
) -> None:
    store, local_id = local
    broken, _broken_id = _bead_store(tmp_path / "broken", "broken")
    streams = broken / "events" / "streams"
    for stream in streams.glob("*.jsonl"):
        stream.write_text("{not json\n", encoding="utf-8")
    empty = tmp_path / "empty" / "sdd" / "beads"
    empty.mkdir(parents=True)
    _enable(
        monkeypatch,
        tmp_path,
        {
            "here": store.beads_dir,
            "uncloned": None,
            "empty": empty,
            "broken": broken,
        },
    )

    assert (
        _dangling(store, local_id, "uncloned-1", "empty-1", "broken-1", "nobody-1")
        == []
    )


def test_unreadable_project_registry_skips_foreign_beads(
    monkeypatch: pytest.MonkeyPatch,
    local: tuple[ArtifactLinkStore, str],
) -> None:
    store, local_id = local

    def fail(*_args: object, **_kwargs: object) -> list[ProjectRecordWire]:
        raise RuntimeError("registry unavailable")

    monkeypatch.setattr(cross_project, "list_project_records", fail)

    assert _dangling(store, local_id, "other-1", "here-zz9") == ["bead:here-zz9"]


def test_foreign_bead_is_checked_when_the_local_store_is_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    store = ArtifactLinkStore(project_key="gh_org__here", sidecar_roots={})
    other_dir, other_id = _bead_store(tmp_path / "other", "other")
    _enable(monkeypatch, tmp_path, {"here": None, "other": other_dir})
    resolved: list[str] = []

    assert _dangling(store, other_id, "other-zz9", "here-1", resolved=resolved) == [
        "bead:here-1",
        "bead:other-zz9",
    ]
    assert resolved == ["bead:here-1"]
