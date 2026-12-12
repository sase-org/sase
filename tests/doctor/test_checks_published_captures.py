"""Tests for the deep audit of captures published before the privacy gate."""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import stat

import pytest

from sase._repo_inventory_models import RepoInventory, RepoRecord
from sase.agents_sync.models import ProjectTarget, TargetSelection
from sase.agents_sync.prompt_archive.capture_audit import PRIVATE_AUDIT_DIRECTORY
from sase.bead.attachments.remote_visibility import set_remote_visibility_prober
from sase.diagnostics import DiagnosticCheck
from sase.doctor import checks_published_captures
from sase.doctor.runner import DoctorContext, build_doctor_registry
from tests.agents_sync._capture_privacy_helpers import (
    PRIVATE_ORIGIN,
    PUBLIC_ORIGIN,
    install_prober,
    make_source_repo,
    object_relpath,
    sha256,
)
from tests.agents_sync._prompt_archive_helpers import make_record, write_manifest
from tests.agents_sync.commit_publication_fixtures import git

PROJECT_KEY = "gh_example__widgets"
SIDECAR_URL = "git@github.com:example/agents-sidecar.git"
OLD_README = b"# Widgets, first edition\n"
NOTE = b"dear diary\n"
PHOTO = b"\x89PNG\x00private pixels\xff"
ENTRY = b"committed, but only in a private repository\n"


@pytest.fixture
def audited(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """One project whose public sidecar already holds four captured objects."""

    monkeypatch.setenv("SASE_HOME", str(tmp_path / "state"))
    install_prober(destination="public")
    widgets = make_source_repo(tmp_path / "widgets", {"README.md": OLD_README})
    # Only history still holds the published edition, and under another name.
    (widgets / "README.md").rename(widgets / "INTRO.md")
    (widgets / "INTRO.md").write_bytes(b"# Widgets, second edition\n")
    git(widgets, "add", "--all")
    git(widgets, "commit", "-m", "second edition")
    git(widgets, "update-ref", "refs/remotes/origin/main", "HEAD")
    diary = make_source_repo(
        tmp_path / "diary", {"entry.md": ENTRY}, origin=PRIVATE_ORIGIN
    )
    sidecar = make_source_repo(
        tmp_path / "agents",
        {
            "prompts/202608/worker.md": (
                f"See ../../{object_relpath(NOTE)} and ../../{object_relpath(PHOTO)}\n"
            ).encode(),
            **{object_relpath(d): d for d in (OLD_README, NOTE, PHOTO, ENTRY)},
        },
        origin=SIDECAR_URL,
    )
    note_row = make_record(
        artifacts_dir=tmp_path / "run",
        raw_ref="@file:~/vault/note.md",
        label="note.md",
        sha256=sha256(NOTE),
    )
    write_manifest(widgets, [{**note_row, "source_path": "/home/user/vault/note.md"}])
    target = ProjectTarget(
        PROJECT_KEY, "Widgets", widgets, (widgets,), sidecar, SIDECAR_URL
    )
    records = [
        _record("widgets", "primary", widgets, PUBLIC_ORIGIN),
        _record("diary", "linked", diary, PRIVATE_ORIGIN),
        _record("agents", "sidecar", sidecar, SIDECAR_URL),
    ]
    _use(monkeypatch, [target], records)
    set_remote_visibility_prober(lambda url: "private" if "diary" in url else "public")
    yield target, records
    set_remote_visibility_prober(None)


def _record(name: str, kind: str, path: Path, remote: str) -> RepoRecord:
    return RepoRecord(
        name=name,
        kind=kind,  # type: ignore[arg-type]
        project="Widgets",
        project_key=PROJECT_KEY,
        path=str(path),
        exists=True,
        auto_clone=False,
        description=None,
        source="test",
        env_name=None,
        remote_url=remote,
    )


def _use(
    monkeypatch: pytest.MonkeyPatch,
    targets: list[ProjectTarget],
    records: list[RepoRecord],
) -> None:
    monkeypatch.setattr(
        checks_published_captures,
        "resolve_sync_targets",
        lambda **_kwargs: TargetSelection(tuple(targets)),
    )
    monkeypatch.setattr(
        checks_published_captures,
        "collect_repo_inventory",
        lambda _root: RepoInventory(tuple(records), ()),
    )


def _context(tmp_path: Path) -> DoctorContext:
    return DoctorContext(cwd=tmp_path, project=None, sase_home=tmp_path / "state")


def _check(tmp_path: Path) -> DiagnosticCheck:
    return checks_published_captures._check_published_captures(_context(tmp_path))


def _report(tmp_path: Path) -> Path:
    return tmp_path / "state/private" / PRIVATE_AUDIT_DIRECTORY / f"{PROJECT_KEY}.json"


def test_the_check_is_registered_as_deep(tmp_path: Path) -> None:
    registry = build_doctor_registry(_context(tmp_path))

    deep = {spec.id for spec in registry.list_checks(include_deep=True)}
    default = {spec.id for spec in registry.list_checks()}
    assert "project.published_captures" in deep - default


def test_only_objects_unknown_to_public_repos_are_counted(
    tmp_path: Path, audited: object
) -> None:
    check = _check(tmp_path)

    assert check.status == "WARN"
    assert check.data["projects"][0]["unproven_objects"] == 3
    assert any("upper bound" in line for line in check.details)
    report = json.loads(_report(tmp_path).read_text())
    assert report["published_objects"] == 4
    assert report["unproven_objects"] == 3
    entries = {entry["sha256"]: entry for entry in report["objects"]}
    assert set(entries) == {sha256(NOTE), sha256(PHOTO), sha256(ENTRY)}
    assert entries[sha256(NOTE)] == {
        "sha256": sha256(NOTE),
        "path": object_relpath(NOTE),
        "size_bytes": len(NOTE),
        "content": "text",
        "prompts": ["prompts/202608/worker.md"],
        "source_paths": ["/home/user/vault/note.md"],
    }
    assert entries[sha256(PHOTO)]["content"] == "binary"
    assert entries[sha256(ENTRY)]["prompts"] == []


def test_details_stay_in_an_owner_only_report(tmp_path: Path, audited: object) -> None:
    check = _check(tmp_path)

    printed = json.dumps(check.to_dict(), default=str)
    for data in (OLD_README, NOTE, PHOTO, ENTRY):
        assert sha256(data) not in printed
    assert "note.md" not in printed
    assert "worker.md" not in printed
    assert "Widgets: 3 object(s)" in printed
    report = _report(tmp_path)
    assert str(report) in printed
    assert stat.S_IMODE(report.stat().st_mode) == 0o600
    assert stat.S_IMODE(report.parent.stat().st_mode) == 0o700


def test_the_audit_never_changes_the_sidecar(
    tmp_path: Path, audited: tuple[ProjectTarget, list[RepoRecord]]
) -> None:
    sidecar = audited[0].sidecar_path

    def snapshot() -> tuple[str, str, str]:
        return (
            git(sidecar, "for-each-ref").stdout,
            git(sidecar, "status", "--porcelain").stdout,
            git(sidecar, "rev-parse", "HEAD").stdout,
        )

    before = snapshot()
    _check(tmp_path)

    assert snapshot() == before


def test_a_partial_clone_vouches_for_blobs_it_never_downloaded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    audited: tuple[ProjectTarget, list[RepoRecord]],
) -> None:
    target, records = audited
    widgets = Path(records[0].path)
    git(widgets, "config", "uploadpack.allowFilter", "true")
    git(widgets, "checkout", "--detach")
    git(widgets, "branch", "--force", "main", "refs/remotes/origin/main")
    partial = tmp_path / "partial"
    git(
        tmp_path,
        "clone",
        "--filter=blob:none",
        "--no-checkout",
        f"file://{widgets}",
        str(partial),
    )
    git(partial, "remote", "set-url", "origin", PUBLIC_ORIGIN)
    _use(monkeypatch, [target], [replace(records[0], path=str(partial))])

    check = _check(tmp_path)

    assert check.data["projects"][0]["unproven_objects"] == 3
    assert check.data["projects"][0]["unscanned_repositories"] == ()


def test_repos_that_cannot_be_scanned_are_named(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    audited: tuple[ProjectTarget, list[RepoRecord]],
) -> None:
    target, records = audited
    gone = replace(records[0], name="uncloned", path=str(tmp_path / "missing"))
    _use(monkeypatch, [target], [records[2], gone])

    check = _check(tmp_path)

    assert check.data["projects"][0]["unproven_objects"] == 4
    assert "Widgets: could not scan uncloned" in check.details


def test_a_verified_private_sidecar_is_not_audited(
    tmp_path: Path, audited: object
) -> None:
    set_remote_visibility_prober(lambda _url: "private")

    check = _check(tmp_path)

    assert check.status == "OK"
    assert check.summary == "every agents sidecar is verified private"
    assert not _report(tmp_path).exists()


def test_an_unreadable_sidecar_is_not_reported_as_clean(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    audited: tuple[ProjectTarget, list[RepoRecord]],
) -> None:
    target, records = audited
    _use(monkeypatch, [replace(target, sidecar_path=tmp_path / "missing")], records)

    check = _check(tmp_path)

    assert check.status == "SKIP"
    assert "could not be audited" in check.summary
    assert check.details == (
        "Widgets: not audited: no local clone of the agents sidecar",
    )
