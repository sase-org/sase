"""Provenance recorded for captured prompt bytes."""

from __future__ import annotations

import hashlib
from pathlib import Path
import subprocess

import pytest
import sase_core_rs

from sase._interruptions import PublicationDrainTimedOut
from sase.bead.attachments import provenance
from sase.core.prompt_artifact_staging import (
    capture_prompt_file_ref,
    stage_prompt_artifact,
)
from sase.core.prompt_capture_provenance import capture_source_provenance

README = b"# Widgets\n"


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def _repo(
    tmp_path: Path, *, origin: str = "git@github.com:example/widgets.git"
) -> Path:
    """Return a checkout whose remote-tracking ``main`` holds README.md."""

    bare = tmp_path / "origin.git"
    _git(tmp_path, "init", "--bare", "-b", "main", str(bare))
    repo = tmp_path / "widgets"
    _git(tmp_path, "init", "-b", "main", str(repo))
    (repo / "README.md").write_bytes(README)
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "seed")
    _git(repo, "remote", "add", "origin", str(bare))
    _git(repo, "push", "-u", "origin", "main")
    _git(repo, "remote", "set-url", "origin", origin)
    return repo


def _provenance(source: Path, captured: Path | None = None) -> dict[str, str] | None:
    captured = captured or source
    digest = hashlib.sha256(captured.read_bytes()).hexdigest()
    found = capture_source_provenance(source, captured, digest)
    return None if found is None else dict(found)


def test_unmodified_tracked_bytes_record_their_public_location(tmp_path: Path) -> None:
    repo = _repo(tmp_path)

    assert _provenance(repo / "README.md") == {
        "origin_url": "https://github.com/example/widgets",
        "relpath": "README.md",
        "revision": _git(repo, "rev-parse", "origin/main"),
    }


def test_the_captured_bytes_decide_and_not_the_current_file(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    captured = tmp_path / "captured"
    captured.write_bytes(README)
    (repo / "README.md").write_bytes(b"edited after the capture\n")

    assert _provenance(repo / "README.md", captured) is not None
    assert _provenance(repo / "README.md") is None


def test_bytes_that_miss_their_recorded_digest_prove_nothing(tmp_path: Path) -> None:
    source = _repo(tmp_path) / "README.md"

    assert capture_source_provenance(source, source, "0" * 64) is None


@pytest.mark.parametrize("state", ["untracked", "ignored", "unpushed", "outside"])
def test_bytes_the_remote_does_not_have_prove_nothing(
    tmp_path: Path, state: str
) -> None:
    repo = _repo(tmp_path)
    source = (tmp_path if state == "outside" else repo) / "new.md"
    source.write_bytes(b"new\n")
    if state == "ignored":
        (repo / ".gitignore").write_text("new.md\n")
    if state == "unpushed":
        _git(repo, "add", "new.md")
        _git(repo, "commit", "-m", "local only")

    assert _provenance(source) is None


@pytest.mark.parametrize(
    "origin",
    [
        "https://user:s3cret@github.com/example/widgets.git",
        "https://s3cret@github.com/example/widgets?token=s3cret#s3cret",
        "ssh://git:s3cret@github.com/example/widgets.git",
        "s3cret@github.com:example/widgets.git",
    ],
)
def test_a_credentialed_origin_is_stored_without_its_credentials(
    tmp_path: Path, origin: str
) -> None:
    found = _provenance(_repo(tmp_path, origin=origin) / "README.md")

    assert found is not None
    assert found["origin_url"] == "https://github.com/example/widgets"
    assert "s3cret" not in str(found)


@pytest.mark.parametrize(
    "origin",
    [
        "/srv/git/widgets.git",
        "file:///srv/git/widgets.git",
        "https://github.com/../widgets",
        "ext::sh -c s3cret",
        "git@github.com:widgets with s3cret",
    ],
)
def test_an_origin_that_is_not_a_plain_hosted_repo_proves_nothing(
    tmp_path: Path, origin: str
) -> None:
    assert _provenance(_repo(tmp_path, origin=origin) / "README.md") is None


def test_a_clean_filter_cannot_make_plaintext_look_public(tmp_path: Path) -> None:
    """git-crypt commits ciphertext, so the plaintext on disk is not public."""

    repo = _repo(tmp_path)
    _git(repo, "config", "filter.crypt.clean", "tr a-z n-za-m")
    _git(repo, "config", "filter.crypt.smudge", "tr a-z n-za-m")
    (repo / ".gitattributes").write_text("secret.txt filter=crypt\n")
    secret = repo / "secret.txt"
    secret.write_bytes(b"plaintext\n")
    _git(repo, "add", ".gitattributes", "secret.txt")
    _git(repo, "commit", "-m", "encrypted")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    assert _git(repo, "status", "--porcelain") == ""
    assert _git(repo, "show", "origin/main:secret.txt") == "cynvagrkg"

    facts = provenance.checkout_facts(secret)

    assert facts is not None
    assert facts["tracked_identical_to_remote"] is False
    assert _provenance(secret) is None


def test_a_drain_deadline_is_not_mistaken_for_missing_provenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _repo(tmp_path) / "README.md"

    def expire(*_args: object, **_kwargs: object) -> None:
        raise PublicationDrainTimedOut

    monkeypatch.setattr(provenance.subprocess, "run", expire)

    with pytest.raises(PublicationDrainTimedOut):
        _provenance(source)


def test_both_capture_paths_record_provenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _repo(tmp_path) / "README.md"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.chdir(workspace)
    artifacts_dir = tmp_path / "run"
    captured = capture_prompt_file_ref(
        source=source,
        logical_path="widgets:README.md",
        root_name="widgets",
        authored_path=str(source),
        raw_ref="@file:README.md",
        expanded_ref="@file:README.md",
        agent_artifacts_dir=artifacts_dir,
    )
    staged = stage_prompt_artifact(
        raw_ref="@README.md",
        expanded_ref="@README.md",
        resolved_path=source,
        ref_kind="file",
        label="README.md",
        agent_artifacts_dir=artifacts_dir,
    )

    assert captured is not None and staged is not None
    rows = sase_core_rs.prompt_artifact_manifest_parse(
        (workspace / ".sase/artifacts/prompt-artifacts.jsonl").read_bytes()
    )
    expected = _provenance(source)
    assert expected is not None
    assert [row["source_provenance"] for row in rows] == [expected, expected]
    # These fields would claim the row has no pooled bytes.
    assert [row["vcs_repo"] for row in rows] == [None, None]
