"""The commit barriers gate archive objects known only by their digest."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from sase.agents_sync import git_sync
from sase.agents_sync.git import run_git
from sase.agents_sync.prompt_archive.archive_objects import ARCHIVE_OBJECT_ROOT
from sase.agents_sync.prompt_archive.capture_gate import (
    _CaptureEvidence,
    record_capture_evidence,
)
from sase.agents_sync.prompt_archive.git_ops import (
    commit_prompt_archive_if_dirty,
    publish_pending_archive_objects,
)
from sase.agents_sync.prompt_archive.protection import (
    PRIVATE_RECOVERY_DIRECTORY,
    protection_scope_for_target,
)
from tests.agents_sync._capture_privacy_helpers import (
    PUBLIC_ORIGIN_HTTPS,
    install_prober,
    object_relpath,
    sha256,
)
from tests.agents_sync.commit_publication_fixtures import git
from tests.agents_sync.git_sync_fixtures import (
    patch_payload_pass,
    setup_repo,
    target as make_target,
)

PHOTO = b"\x89PNG\r\n\x1a\n\x00left behind by an older sase\xff"
NOTE = b"clean text left behind by an older sase\n"

Barrier = Callable[[Path, object], bool | str]


def _pending_form(sidecar: Path, scope: object) -> bool | str:
    return publish_pending_archive_objects(
        sidecar,
        run_git,
        protection_scope=scope,  # type: ignore[arg-type]
    )


def _staged_form(sidecar: Path, scope: object) -> bool | str:
    return commit_prompt_archive_if_dirty(
        sidecar,
        "alice.athena.worker",
        run_git,
        protection_scope=scope,  # type: ignore[arg-type]
    )


BARRIERS = pytest.mark.parametrize(
    "barrier", [_pending_form, _staged_form], ids=["pending", "staged"]
)


@pytest.fixture
def repos(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path]:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "state"))
    install_prober(destination="public")
    return setup_repo(tmp_path)


def _write_object(repo: Path, data: bytes) -> Path:
    path = repo / object_relpath(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _tracked(repo: Path) -> list[str]:
    return git(repo, "ls-files", "--", ARCHIVE_OBJECT_ROOT).stdout.split()


@BARRIERS
@pytest.mark.parametrize("destination", ["public", "unknown"])
def test_unproven_pending_objects_are_preserved_but_never_committed(
    tmp_path: Path,
    repos: tuple[Path, Path, Path],
    barrier: Barrier,
    destination: str,
) -> None:
    install_prober(destination=destination)
    remote, _seed, sidecar = repos
    paths = {data: _write_object(sidecar, data) for data in (PHOTO, NOTE)}

    result = barrier(
        sidecar, protection_scope_for_target(make_target(tmp_path, remote, sidecar))
    )

    assert result is False
    assert _tracked(sidecar) == []
    recovery = tmp_path / "state/private" / PRIVATE_RECOVERY_DIRECTORY / "proj"
    for data, path in paths.items():
        assert path.read_bytes() == data
        digest = sha256(data)
        assert (recovery / digest[:2] / digest).read_bytes() == data


@BARRIERS
def test_a_private_destination_or_recorded_evidence_lets_objects_through(
    tmp_path: Path, repos: tuple[Path, Path, Path], barrier: Barrier
) -> None:
    remote, _seed, sidecar = repos
    scope = protection_scope_for_target(make_target(tmp_path, remote, sidecar))
    _write_object(sidecar, PHOTO)
    assert record_capture_evidence(
        "proj",
        sha256(PHOTO),
        _CaptureEvidence(
            "/work/widgets/photo.png", PUBLIC_ORIGIN_HTTPS, "photo.png", "c" * 40
        ),
    )

    assert barrier(sidecar, scope) is True
    assert _tracked(sidecar) == [object_relpath(PHOTO)]

    install_prober(destination="private")
    _write_object(sidecar, NOTE)
    assert barrier(sidecar, scope) is True
    assert set(_tracked(sidecar)) == {object_relpath(PHOTO), object_relpath(NOTE)}


@BARRIERS
def test_evidence_stops_counting_when_its_source_is_no_longer_public(
    tmp_path: Path, repos: tuple[Path, Path, Path], barrier: Barrier
) -> None:
    remote, _seed, sidecar = repos
    _write_object(sidecar, PHOTO)
    record_capture_evidence(
        "proj",
        sha256(PHOTO),
        _CaptureEvidence(
            "/work/widgets/photo.png", PUBLIC_ORIGIN_HTTPS, "photo.png", "c" * 40
        ),
    )
    install_prober(destination="public", sources={"example/widgets": "private"})

    result = barrier(
        sidecar, protection_scope_for_target(make_target(tmp_path, remote, sidecar))
    )

    assert result is False
    assert _tracked(sidecar) == []


@BARRIERS
def test_an_object_upstream_already_tracks_still_passes(
    tmp_path: Path, repos: tuple[Path, Path, Path], barrier: Barrier
) -> None:
    remote, seed, sidecar = repos
    _write_object(seed, PHOTO)
    git(seed, "add", "files")
    git(seed, "commit", "-m", "another machine published it")
    git(seed, "push")
    git(sidecar, "fetch", "origin")
    _write_object(sidecar, PHOTO)
    _write_object(sidecar, NOTE)

    result = barrier(
        sidecar, protection_scope_for_target(make_target(tmp_path, remote, sidecar))
    )

    assert result is True
    assert _tracked(sidecar) == [object_relpath(PHOTO)]
    # Refusing the tracked copy would have made this pull fail for good.
    git(sidecar, "pull", "--rebase")
    assert (sidecar / object_relpath(PHOTO)).read_bytes() == PHOTO


def test_a_full_sync_leaves_unproven_objects_out_of_the_push(
    tmp_path: Path,
    repos: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    remote, _seed, sidecar = repos
    photo = _write_object(sidecar, PHOTO)
    patch_payload_pass(monkeypatch)

    outcome = git_sync._sync_project(
        make_target(tmp_path, remote, sidecar), "athena", git_runner=run_git
    )

    assert outcome.error is None and outcome.pushed
    assert photo.read_bytes() == PHOTO
    clone = tmp_path / "verify"
    git(tmp_path, "clone", str(remote), str(clone))
    assert (clone / "README.md").is_file()
    assert not (clone / "files").exists()
