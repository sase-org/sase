"""Private prompt captures never reach a public agents sidecar, end to end."""

from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import stat

import pytest

from sase.agents_sync import git_sync
from sase.agents_sync.prompt_archive import capture_gate, protection
from sase.agents_sync.prompt_archive.capture_gate import PRIVATE_EVIDENCE_DIRECTORY
from sase.bead.attachments.remote_visibility import set_remote_visibility_prober
from sase.core.prompt_artifact_staging import stage_prompt_artifact
from tests.agents_sync._capture_privacy_helpers import (
    PRIVATE_ORIGIN,
    PROMPT_RELPATH,
    PUBLIC_ORIGIN_HTTPS,
    CaptureEnv,
    install_prober,
    make_capture_env,
    make_source_repo,
    object_relpath,
    sha256,
)
from tests.agents_sync.commit_publication_fixtures import git
from tests.agents_sync.test_deferred_prompt_archive._helpers import stub_full_sync

NOTE = b"dear diary, nothing a scanner would flag\n"
PHOTO = b"\x89PNG\r\n\x1a\n\x00private pixels\xff"
README = b"# Widgets\n\nAlready on GitHub.\n"
LOGO = b"\x89PNG\r\n\x1a\n\x00public logo\xff"


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CaptureEnv:
    install_prober(destination="public")
    return make_capture_env(tmp_path, monkeypatch)


def _vault(env: CaptureEnv, files: dict[str, bytes]) -> Path:
    vault = env.tmp_path / "vault"
    vault.mkdir()
    for name, data in files.items():
        (vault / name).write_bytes(data)
    return vault


def _published(env: CaptureEnv, name: str = "verify") -> tuple[set[str], str]:
    """Return the published object paths and prompt text from a fresh clone."""

    clone = env.fresh_clone(name)
    objects = {
        path.relative_to(clone).as_posix()
        for path in (clone / "files").rglob("*")
        if path.is_file()
    }
    return objects, (clone / PROMPT_RELPATH).read_text(encoding="utf-8")


def _drop_recorded_provenance(env: CaptureEnv) -> None:
    """Rewrite the manifest the way a sase without the field wrote it."""

    manifest = env.workspace / ".sase/artifacts/prompt-artifacts.jsonl"
    rows = [json.loads(line) for line in manifest.read_text().splitlines()]
    for row in rows:
        row.pop("source_provenance")
    manifest.write_text("".join(f"{json.dumps(row)}\n" for row in rows))


def test_untracked_captures_stay_out_of_a_public_sidecar(env: CaptureEnv) -> None:
    vault = _vault(env, {"note.md": NOTE, "photo.png": PHOTO})
    repo = make_source_repo(env.tmp_path / "widgets", {"README.md": README})

    expanded = env.launch(
        "Read @file:~/vault/note.md, @file:~/vault/photo.png, "
        "and @file:~/widgets/README.md.\n",
        roots={"vault": vault, "widgets": repo},
    )
    # The running agent still gets all three captured copies.
    assert expanded.count(".sase/artifacts/pool/") == 3

    outcome = env.publish()

    assert outcome.published and outcome.error is None
    objects, prompt = _published(env)
    assert objects == {object_relpath(README)}
    assert sha256(README) in prompt
    assert sha256(NOTE) not in prompt
    assert sha256(PHOTO) not in prompt
    assert "Read @file:~/vault/note.md, @file:~/vault/photo.png, and" in prompt
    assert "[@file:~/widgets/README.md]" in prompt
    # Withholding never touches the local copies.
    pool = env.workspace / ".sase/artifacts/pool"
    assert {path.read_bytes() for path in pool.iterdir()} == {NOTE, PHOTO, README}


@pytest.mark.parametrize("destination", ["public", "private", "unknown"])
def test_every_source_kind_against_each_destination(
    env: CaptureEnv, destination: str
) -> None:
    install_prober(destination=destination)
    vault = _vault(env, {"note.md": NOTE, "photo.png": PHOTO})
    original = b"committed wording\n"
    staged = b"# Guide\n\nReferenced as a plain path.\n"
    repo = make_source_repo(
        env.tmp_path / "widgets",
        {
            "README.md": README,
            "logo.png": LOGO,
            "draft.md": original,
            "guide.md": staged,
        },
    )
    draft = b"edited since the last push\n"
    (repo / "draft.md").write_bytes(draft)
    entry = b"tracked, but only in a private repository\n"
    diary = make_source_repo(
        env.tmp_path / "diary", {"entry.md": entry}, origin=PRIVATE_ORIGIN
    )
    prompt = (
        "@file:~/vault/note.md @file:~/vault/photo.png @file:~/widgets/README.md "
        "@file:~/widgets/logo.png @file:~/widgets/draft.md @file:~/diary/entry.md "
        "@~/widgets/guide.md\n"
    )
    env.launch(prompt, roots={"vault": vault, "widgets": repo, "diary": diary})
    # The plain-path form goes through the other capture path.
    assert stage_prompt_artifact(
        raw_ref="@~/widgets/guide.md",
        expanded_ref="@~/widgets/guide.md",
        resolved_path=repo / "guide.md",
        ref_kind="file",
        label="guide.md",
    )

    outcome = env.publish()

    assert outcome.published and outcome.error is None
    public = {README, LOGO, staged}
    private = {NOTE, PHOTO, draft, entry}
    expected = public | private if destination == "private" else public
    objects, published_prompt = _published(env)
    assert objects == {object_relpath(data) for data in expected}
    for data in public | private:
        assert (sha256(data) in published_prompt) is (data in expected)


def test_rows_from_an_older_sase_must_prove_their_bytes(env: CaptureEnv) -> None:
    vault = _vault(env, {"note.md": NOTE})
    repo = make_source_repo(env.tmp_path / "widgets", {"README.md": README})
    env.launch(
        "@file:~/vault/note.md @file:~/widgets/README.md\n",
        roots={"vault": vault, "widgets": repo},
    )
    _drop_recorded_provenance(env)
    # The proof is about the pooled bytes, so a later local edit changes nothing.
    (repo / "README.md").write_bytes(b"edited after the launch\n")

    assert env.publish().published

    objects, _prompt = _published(env)
    assert objects == {object_relpath(README)}


def test_recorded_provenance_outlives_the_source_checkout(env: CaptureEnv) -> None:
    repo = make_source_repo(env.tmp_path / "widgets", {"README.md": README})
    env.launch("@file:~/widgets/README.md\n", roots={"widgets": repo})
    [row] = env.manifest_rows()
    assert row["source_provenance"]["origin_url"] == PUBLIC_ORIGIN_HTTPS
    repo.rename(env.tmp_path / "moved")

    assert env.publish().published

    objects, _prompt = _published(env)
    assert objects == {object_relpath(README)}


def test_a_sensitive_path_in_a_public_repo_is_withheld(env: CaptureEnv) -> None:
    sample = b"MODE=example\n"
    repo = make_source_repo(env.tmp_path / "widgets", {".env.sample": sample})
    env.launch("@file:~/widgets/.env.sample\n", roots={"widgets": repo})

    assert env.publish().published

    assert _published(env)[0] == set()


def test_a_missing_core_binding_withholds_even_public_files(
    env: CaptureEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sase.core.rust as rust

    repo = make_source_repo(env.tmp_path / "widgets", {"README.md": README})
    env.launch("@file:~/widgets/README.md\n", roots={"widgets": repo})
    real_require = rust.require_rust_binding

    def older_core(name: str) -> object:
        if name == "prompt_capture_audience_decision":
            raise RuntimeError(f"missing binding {name}")
        return real_require(name)

    monkeypatch.setattr(rust, "require_rust_binding", older_core)

    for index, destination in enumerate(("public", "private")):
        install_prober(destination=destination)
        env.publish()
        assert _published(env, f"verify-{index}")[0] == set()


def test_a_failed_evidence_write_withholds_the_file(
    env: CaptureEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_source_repo(env.tmp_path / "widgets", {"README.md": README})
    env.launch("@file:~/widgets/README.md\n", roots={"widgets": repo})

    def disk_full(*_args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(capture_gate, "write_private_json", disk_full)

    assert env.publish().published

    objects, prompt = _published(env)
    assert objects == set()
    assert sha256(README) not in prompt


def test_evidence_is_owner_only_and_never_follows_a_symlink(env: CaptureEnv) -> None:
    repo = make_source_repo(env.tmp_path / "widgets", {"README.md": README})
    env.launch("@file:~/widgets/README.md\n", roots={"widgets": repo})
    store = env.state / "private" / PRIVATE_EVIDENCE_DIRECTORY
    elsewhere = env.tmp_path / "elsewhere"
    elsewhere.mkdir()
    store.parent.mkdir(parents=True)
    store.symlink_to(elsewhere, target_is_directory=True)

    env.publish()
    assert _published(env, "verify-symlink")[0] == set()
    assert list(elsewhere.iterdir()) == []

    store.unlink()
    env.publish()
    assert _published(env, "verify-real")[0] == {object_relpath(README)}
    record = store / "proj" / f"{sha256(README)}.json"
    assert stat.S_IMODE(record.stat().st_mode) == 0o600
    for directory in (record.parent, store, store.parent):
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert json.loads(record.read_text())["source_path"] == str(repo / "README.md")


def test_an_offline_probe_is_asked_once_per_repository(env: CaptureEnv) -> None:
    names = [f"note-{index}.md" for index in range(5)]
    vault = _vault(env, {name: name.encode() for name in names})
    env.launch(
        " ".join(f"@file:~/vault/{name}" for name in names) + "\n",
        roots={"vault": vault},
    )
    asked: list[str] = []

    def offline(url: str) -> str:
        asked.append(url)
        raise TimeoutError

    set_remote_visibility_prober(offline)
    records = tuple(env.manifest_rows())
    accepted, copied = protection.filter_publishable_pool_records(
        records,  # type: ignore[arg-type]
        source_for=lambda record: (
            env.workspace / ".sase/artifacts" / str(record["pool_relpath"])
        ),
        repo=env.target.sidecar_path,
        scope=protection.protection_scope_for_target(env.target),
    )

    assert (accepted, copied) == ((), ())
    assert asked == [env.target.remote_url]


def test_a_deferred_prompt_is_gated_by_the_full_sync(
    env: CaptureEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(env, {"note.md": NOTE, "photo.png": PHOTO})
    repo = make_source_repo(env.tmp_path / "widgets", {"README.md": README})
    env.launch(
        "@file:~/vault/note.md @file:~/vault/photo.png @file:~/widgets/README.md\n",
        roots={"vault": vault, "widgets": repo},
    )
    real_lock = git_sync.bounded_agents_lock

    @contextmanager
    def busy(_path: Path, _timeout_seconds: float):
        yield False

    monkeypatch.setattr(git_sync, "bounded_agents_lock", busy)
    deferred = env.publish()
    assert deferred.queued and not deferred.published
    monkeypatch.setattr(git_sync, "bounded_agents_lock", real_lock)
    stub_full_sync(monkeypatch, env.target, env.artifacts_dir)

    [outcome] = git_sync.sync_agents(("proj",))

    assert outcome.error is None and outcome.pushed
    objects, prompt = _published(env)
    assert objects == {object_relpath(README)}
    assert sha256(NOTE) not in prompt
    assert sha256(PHOTO) not in prompt


def test_withheld_bytes_never_enter_the_sidecar_clone(env: CaptureEnv) -> None:
    vault = _vault(env, {"note.md": NOTE, "photo.png": PHOTO})
    env.launch(
        "@file:~/vault/note.md @file:~/vault/photo.png\n", roots={"vault": vault}
    )

    env.publish()

    sidecar = env.target.sidecar_path
    assert git(sidecar, "status", "--porcelain", "--ignored").stdout == ""
    assert not (sidecar / "files").exists()
