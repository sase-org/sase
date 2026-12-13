"""Attachment stores resolve from managed workspaces (sase-1j7).

Managed checkouts record the raw ``owner/repo`` workspace key in their
marker, while stores and the upload outbox live under the registered project
key. Every test here starts from a realistic marker of that shape. Remotes
are local bare repositories; no network and no GitHub.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest

from sase.bead.attachments import upload
from sase.bead.attachments.git_store import GitAttachmentStore
from sase.bead.attachments.outbox import OutboxEntry, enqueue_outbox, read_outbox
from sase.bead.attachments.store import LocalAttachmentStore
from sase.bead.attachments.upload.errors import AttachmentProjectKeyError
from sase.bead.project import BeadProject
from sase.workspace_provider.marker import CheckoutMarker, MARKER_DIR, MARKER_FILENAME
from tests.test_bead._attachment_fetch_helpers import (
    create_plan,
    note_with_file,
    run_cli,
    run_git,
)

RAW_KEY = "acme/widget"
CANONICAL_KEY = "gh_acme__widget"


@dataclass(frozen=True)
class _Stores:
    """One project's public and private remotes plus their hidden clones."""

    public_remote: Path
    private_remote: Path


def _bare_remote(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    run_git(path.parent, "init", "--bare", "-b", "main", path.name)
    run_git(path, "config", "uploadpack.allowFilter", "true")
    run_git(path, "config", "uploadpack.allowAnySHA1InWant", "true")
    return path


def _projects_dir() -> Path:
    from sase.core.paths import sase_projects_dir

    return sase_projects_dir()


def _register(key: str, primary: Path, *, name: str | None = None) -> None:
    """Write a project spec the way project registration does."""
    primary.mkdir(parents=True, exist_ok=True)
    project_dir = _projects_dir() / key
    project_dir.mkdir(parents=True, exist_ok=True)
    lines = [f"WORKSPACE_DIR: {primary}/"]
    if name is not None:
        lines.append(f"PROJECT_NAME: {name}")
    (project_dir / f"{key}.sase").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _plant_clone(key: str, role: str, remote: Path) -> Path:
    clone = _projects_dir() / key / "repos" / role
    clone.parent.mkdir(parents=True, exist_ok=True)
    run_git(
        clone.parent,
        "clone",
        "--bare",
        "--filter=blob:none",
        f"file://{remote}",
        str(clone),
    )
    return clone


def _plant_stores(tmp_path: Path, key: str) -> _Stores:
    stores = _Stores(
        public_remote=_bare_remote(tmp_path / "remotes" / key / "public-remote.git"),
        private_remote=_bare_remote(tmp_path / "remotes" / key / "private-remote.git"),
    )
    _plant_clone(key, "attachments", stores.public_remote)
    _plant_clone(key, "attachments-private", stores.private_remote)
    return stores


def _write_marker(
    checkout: Path, primary: Path, *, project_key: str, project_name: str | None = None
) -> None:
    """Write the marker ``sase workspace`` leaves in a managed checkout."""
    marker = CheckoutMarker(
        project_name=project_name or primary.name,
        project_key=project_key,
        workspace_num=11,
        primary_workspace_dir=str(primary),
        registry_path=str(checkout.parent / "registry.json"),
    )
    path = checkout / MARKER_DIR / MARKER_FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(marker.to_dict()), encoding="utf-8")


def _github_checkout(owner: str, repo: str) -> Path:
    return Path.home() / "projects" / "github" / owner / repo


@pytest.fixture(autouse=True)
def _fresh_memos(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    from sase.bead.attachments.git_store import reads
    from sase.bead.attachments.remote_visibility import set_remote_visibility_prober
    from sase.bead.attachments.upload import discovery

    monkeypatch.setattr(reads, "_FETCHED_REPOS", set())
    monkeypatch.setattr(discovery, "_PUBLIC_MATERIALIZATION_ATTEMPTED", set())
    set_remote_visibility_prober(
        lambda url: "public" if url and "public-remote" in url else "unknown"
    )
    yield
    set_remote_visibility_prober(None)


@pytest.fixture(name="home")
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolate HOME and SASE_HOME so no host project can leak in."""
    user_home = tmp_path / "user-home"
    user_home.mkdir()
    monkeypatch.setenv("HOME", str(user_home))
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "sase-home"))
    return user_home


@pytest.fixture(name="managed")
def _managed(project_dir: Path, home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return a managed checkout of the registered ``acme/widget`` project."""
    primary = _github_checkout("acme", "widget")
    _register(CANONICAL_KEY, primary, name="widget")
    _write_marker(project_dir, primary, project_key=RAW_KEY)
    monkeypatch.chdir(project_dir)
    return project_dir


@pytest.fixture(name="unregistered")
def _unregistered(
    project_dir: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """Return a managed checkout whose project is not registered here."""
    primary = _github_checkout("acme", "gone")
    primary.mkdir(parents=True)
    _write_marker(project_dir, primary, project_key="acme/gone")
    monkeypatch.chdir(project_dir)
    return project_dir


def _ctx(project_key: str | None) -> SimpleNamespace:
    return SimpleNamespace(project_key=project_key)


def _seed(clone: Path, data: bytes, tmp_path: Path, *, public: bool) -> str:
    """Upload *data* through *clone* as another machine would have."""
    digest = hashlib.sha256(data).hexdigest()
    src = tmp_path / f"seed-{digest[:8]}"
    src.write_bytes(data)
    if public:
        store = GitAttachmentStore(clone, "seed", name="public", layout="public")
        store.put(digest, src, len(data), mime_type="text/plain")
    else:
        GitAttachmentStore(clone, "seed").put(digest, src, len(data))
    return digest


def _set_visibility(project_dir: Path, issue_id: str, visibility: str) -> None:
    """Record *visibility* on the first note's only attachment."""
    from sase.bead.note_codec import attachment_to_dict

    with BeadProject(project_dir) as project:
        note = project.show(issue_id).notes[0]
        wire = {**attachment_to_dict(note.attachments[0]), "visibility": visibility}
        project.edit_note(issue_id, 1, note.text, attachments=[wire])


def _tree(remote: Path) -> str:
    """Return every path the remote's main branch holds."""
    return run_git(remote, "ls-tree", "-r", "--name-only", "main").stdout


# --- project key -----------------------------------------------------------


def test_managed_checkout_resolves_registered_project(
    managed: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _plant_stores(tmp_path, CANONICAL_KEY)

    assert upload.resolve_project_key(None) == CANONICAL_KEY
    store = upload.discover_shared_store(None)
    assert store is not None
    assert Path(store._repo) == (
        _projects_dir() / CANONICAL_KEY / "repos" / "attachments-private"
    )
    assert set(upload.discover_stores(None)) == {"public", "git"}

    nested = managed / "src" / "pkg"
    nested.mkdir(parents=True)
    monkeypatch.chdir(nested)
    assert upload.resolve_project_key(None) == CANONICAL_KEY


@pytest.mark.parametrize("key", [CANONICAL_KEY, "widget", RAW_KEY])
def test_explicit_key_forms_share_one_store(
    managed: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    _plant_stores(tmp_path, CANONICAL_KEY)
    outside = tmp_path / "outside"
    outside.mkdir()
    for cwd in (managed, outside):
        monkeypatch.chdir(cwd)
        assert upload.resolve_project_key(_ctx(key)) == CANONICAL_KEY
        assert upload.discover_shared_store(_ctx(key)) is not None


def test_canonical_key_without_registration_is_kept(home: Path) -> None:
    """A key that already names one projects child is usable as it stands."""
    assert upload.resolve_project_key(_ctx("test-project")) == "test-project"


@pytest.mark.parametrize("key", ["acme/gone", "../escape", ".hidden", "a/b/c"])
def test_unusable_explicit_key_is_its_own_error(home: Path, key: str) -> None:
    with pytest.raises(AttachmentProjectKeyError) as caught:
        upload.resolve_project_key(_ctx(key))
    assert repr(key) in str(caught.value)
    with pytest.raises(AttachmentProjectKeyError):
        upload.discover_shared_store(_ctx(key))


def test_unknown_project_marker_is_its_own_error(unregistered: Path) -> None:
    with pytest.raises(AttachmentProjectKeyError, match="acme/gone"):
        upload.resolve_project_key(None)
    with pytest.raises(AttachmentProjectKeyError, match="acme/gone"):
        upload.discover_shared_store(None)
    # Best-effort discovery still degrades instead of failing a command.
    assert upload.discover_stores(None) == {}


def test_invalid_key_is_not_reported_as_a_missing_clone(home: Path) -> None:
    with pytest.raises(AttachmentProjectKeyError, match=RAW_KEY):
        upload.hidden_clone_path(RAW_KEY)
    assert upload.hidden_clone_path(CANONICAL_KEY) is not None


def test_no_project_at_all_stays_none(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.chdir(outside)
    assert upload.resolve_project_key(None) is None
    assert upload.discover_shared_store(None) is None


# --- one project never uses another project's stores -----------------------


def test_shared_basename_follows_the_marker_primary(
    managed: Path, tmp_path: Path
) -> None:
    """A fork's checkout must not resolve to the upstream's private store."""
    _plant_stores(tmp_path, CANONICAL_KEY)
    fork_primary = _github_checkout("someone", "widget")
    _write_marker(managed, fork_primary, project_key="someone/widget")

    # Unregistered: the basename alone must not select acme's project.
    with pytest.raises(AttachmentProjectKeyError, match="someone/widget"):
        upload.resolve_project_key(None)
    with pytest.raises(AttachmentProjectKeyError, match="someone/widget"):
        upload.resolve_project_key(_ctx("someone/widget"))

    _register("gh_someone__widget", fork_primary, name="widget_1")
    assert upload.resolve_project_key(None) == "gh_someone__widget"
    assert upload.resolve_project_key(_ctx("someone/widget")) == "gh_someone__widget"
    assert upload.discover_shared_store(None) is None


def test_outbox_drains_use_the_queued_project(managed: Path, tmp_path: Path) -> None:
    """Another project's queued private bytes never reach this checkout's store."""
    from sase.bead.attachments import background
    from sase.bead.attachments.ingest import ingest_path

    widget = _plant_stores(tmp_path, CANONICAL_KEY)
    _register("gh_acme__other", _github_checkout("acme", "other"), name="other")
    src = tmp_path / "other.bin"
    src.write_bytes(b"private bytes of the other project")
    blob = ingest_path(src, store=LocalAttachmentStore())
    enqueue_outbox(
        "gh_acme__other",
        [OutboxEntry(digest=blob.sha256, size_bytes=blob.size_bytes)],
    )

    assert background.drain_project_outbox("gh_acme__other") == (0, 1)
    assert run_git(widget.private_remote, "branch", "--list").stdout == ""

    other = _plant_stores(tmp_path, "gh_acme__other")
    assert background.drain_project_outbox("gh_acme__other") == (1, 0)
    assert blob.sha256 in _tree(other.private_remote)
    assert run_git(widget.private_remote, "branch", "--list").stdout == ""


def test_bead_sync_drain_uses_the_synced_project(managed: Path, tmp_path: Path) -> None:
    from sase.bead._sync_worker_run import _drain_attachment_outbox_best_effort
    from sase.bead.attachments.ingest import ingest_path

    widget = _plant_stores(tmp_path, CANONICAL_KEY)
    other_primary = _github_checkout("acme", "other")
    _register("gh_acme__other", other_primary, name="other")
    other = _plant_stores(tmp_path, "gh_acme__other")
    other_checkout = tmp_path / "other-checkout"
    _write_marker(other_checkout, other_primary, project_key="acme/other")
    src = tmp_path / "other.bin"
    src.write_bytes(b"private bytes synced for the other project")
    blob = ingest_path(src, store=LocalAttachmentStore())
    enqueue_outbox(
        "gh_acme__other",
        [OutboxEntry(digest=blob.sha256, size_bytes=blob.size_bytes)],
    )

    _drain_attachment_outbox_best_effort(other_checkout)

    assert read_outbox("gh_acme__other") == []
    assert blob.sha256 in _tree(other.private_remote)
    assert run_git(widget.private_remote, "branch", "--list").stdout == ""


def test_public_clone_is_never_created_for_another_project(
    managed: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The checkout's configured remote only fills the checkout's own slot."""
    remote = _bare_remote(tmp_path / "remotes" / "public-remote.git")
    monkeypatch.setattr(
        "sase.bead.attachments.upload.discovery._configured_remote_for_role",
        lambda _role: f"file://{remote}",
    )
    _register("gh_acme__other", _github_checkout("acme", "other"), name="other")

    assert upload.discover_public_store(_ctx("gh_acme__other")) is None
    assert not (_projects_dir() / "gh_acme__other" / "repos").exists()
    assert upload.discover_public_store(None) is not None
    assert (_projects_dir() / CANONICAL_KEY / "repos" / "attachments").is_dir()


def test_queued_and_rejected_uploads_use_their_own_project(
    managed: Path, tmp_path: Path
) -> None:
    from sase.bead.attachments.ingest import ingest_path
    from sase.bead.attachments.upload.secret_scan import _copy_to_private_store
    from sase.bead.attachments.upload.transfer import _store_for_pending_item

    widget = _plant_stores(tmp_path, CANONICAL_KEY)
    _register("gh_acme__other", _github_checkout("acme", "other"), name="other")
    other = _plant_stores(tmp_path, "gh_acme__other")

    store = _store_for_pending_item(
        {"store_name": "public", "store_repo": "", "project_key": "gh_acme__other"}
    )
    assert store is not None
    assert Path(store._repo).parents[1].name == "gh_acme__other"

    src = tmp_path / "rejected.txt"
    src.write_bytes(b"public bytes the host refused")
    blob = ingest_path(src, store=LocalAttachmentStore())
    entry = OutboxEntry(digest=blob.sha256, size_bytes=blob.size_bytes, store="public")
    _copy_to_private_store("gh_acme__other", entry, store)
    assert blob.sha256 in _tree(other.private_remote)
    assert run_git(widget.private_remote, "branch", "--list").stdout == ""


def test_hosted_links_use_the_rendered_project(managed: Path, tmp_path: Path) -> None:
    from typing import Any, cast

    from sase.sdd.hosted_links import HostedLinkResolver

    other_primary = _github_checkout("acme", "other")
    _register("gh_acme__other", other_primary, name="other")
    other_checkout = tmp_path / "other-checkout"
    _write_marker(other_checkout, other_primary, project_key="acme/other")
    for key, repo in ((CANONICAL_KEY, "widget"), ("gh_acme__other", "other")):
        _plant_stores(tmp_path, key)
        run_git(
            _projects_dir() / key / "repos" / "attachments",
            "remote",
            "set-url",
            "origin",
            f"https://github.com/acme/{repo}--attachments.git",
        )

    def url(project: str | None, root: Path) -> str:
        resolver = HostedLinkResolver(
            cast(Any, SimpleNamespace()), project=project, primary_root=root
        )
        return resolver.attachment_url("ab" * 32, "text/plain") or ""

    assert "acme/widget--attachments" in url(None, managed)
    assert "acme/other--attachments" in url("other", managed)
    assert "acme/other--attachments" in url(None, other_checkout)


# --- cold-cache reads and uploads ------------------------------------------


@pytest.mark.parametrize("audience", ["public", "private"])
def test_cold_cache_read_from_managed_checkout(
    managed: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    audience: str,
) -> None:
    """Another machine's bytes fetch into an empty cache for both audiences."""
    data = f"{audience} bytes from another machine\n".encode()
    (managed / "log.txt").write_bytes(data)
    issue_id = create_plan(managed)
    _out, err, code = run_cli(["note", issue_id, "-L", "-K", "see @./log.txt"])
    assert code == 0, err
    _set_visibility(managed, issue_id, audience)
    digest = hashlib.sha256(data).hexdigest()

    monkeypatch.setenv("SASE_HOME", str(tmp_path / "cold-home"))
    _register(CANONICAL_KEY, _github_checkout("acme", "widget"), name="widget")
    _plant_stores(tmp_path / "cold", CANONICAL_KEY)
    role = "attachments" if audience == "public" else "attachments-private"
    clone = _projects_dir() / CANONICAL_KEY / "repos" / role
    assert _seed(clone, data, tmp_path, public=audience == "public") == digest
    assert not LocalAttachmentStore().has(digest)

    out, err, code = run_cli(["attachment", "path", issue_id, "log.txt"])

    assert code == 0, err
    assert Path(out.strip()).read_bytes() == data


def test_private_upload_reaches_only_the_private_store(
    managed: Path, tmp_path: Path
) -> None:
    stores = _plant_stores(tmp_path, CANONICAL_KEY)
    issue_id = create_plan(managed)
    data = b"private upload bytes"

    digest = note_with_file(managed, managed, issue_id, "secret.txt", data)

    with BeadProject(managed) as project:
        attachment = project.show(issue_id).notes[-1].attachments[-1]
    assert attachment.effective_visibility() == "private"
    assert digest in _tree(stores.private_remote)
    assert run_git(stores.public_remote, "branch", "--list").stdout == ""
    assert read_outbox(CANONICAL_KEY) == []


def test_private_upload_never_falls_back_to_the_public_store(
    managed: Path, tmp_path: Path
) -> None:
    """With only a public store the private bytes stay on this machine."""
    public_remote = _bare_remote(tmp_path / "remotes" / "public-remote.git")
    _plant_clone(CANONICAL_KEY, "attachments", public_remote)
    issue_id = create_plan(managed)

    digest = note_with_file(managed, managed, issue_id, "secret.txt", b"stay here")

    assert LocalAttachmentStore().has(digest)
    assert run_git(public_remote, "branch", "--list").stdout == ""
    assert read_outbox(CANONICAL_KEY) == []


# --- reporting -------------------------------------------------------------


def test_push_tells_an_invalid_key_from_a_missing_store(
    managed: Path, home: Path
) -> None:
    _out, missing, code = run_cli(["attachment", "push"])
    assert code == 1
    assert "no attachment shared store" in missing

    _write_marker(managed, _github_checkout("acme", "gone"), project_key="acme/gone")
    _out, invalid, code = run_cli(["attachment", "push"])
    assert code == 1
    assert "'acme/gone' does not name a registered project" in invalid
    assert "no attachment shared store" not in invalid


@pytest.mark.parametrize(
    "argv",
    [
        ["attachment", "path", "{id}", "log.txt"],
        ["attachment", "open", "{id}", "log.txt"],
        ["attachment", "publish", "{id}", "log.txt", "-y"],
        ["attachment", "unpublish", "{id}", "log.txt", "-y"],
        ["attachment", "purge", "{id}", "log.txt", "-y", "-r", "leak"],
        ["attachment", "prune"],
    ],
    ids=lambda argv: argv[1],
)
def test_commands_report_the_invalid_key(
    unregistered: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
) -> None:
    monkeypatch.setattr(
        "sase.bead.cli_attachment_publish.current_actor", lambda: "human"
    )
    (unregistered / "log.txt").write_bytes(b"log bytes")
    issue_id = create_plan(unregistered)
    _out, err, code = run_cli(["note", issue_id, "-L", "-K", "see @./log.txt"])
    assert code == 0, err
    if argv[1] in ("path", "open"):
        monkeypatch.setenv("SASE_HOME", str(tmp_path / "cold-home"))

    _out, err, code = run_cli([part.format(id=issue_id) for part in argv])

    assert code == 1
    assert "'acme/gone' does not name a registered project" in err
    with BeadProject(unregistered) as project:
        (attachment,) = project.show(issue_id).notes[-1].attachments
    assert attachment.effective_visibility() == "private"
    if argv[1] not in ("path", "open"):
        assert LocalAttachmentStore().has(attachment.sha256)


def test_note_keeps_bytes_local_and_names_the_invalid_key(unregistered: Path) -> None:
    (unregistered / "log.txt").write_bytes(b"log bytes")
    issue_id = create_plan(unregistered)

    _out, err, code = run_cli(["note", issue_id, "-K", "see @./log.txt"])

    assert code == 0, err
    assert "stayed local on this machine" in err
    assert "'acme/gone' does not name a registered project" in err
    with BeadProject(unregistered) as project:
        assert project.show(issue_id).notes[-1].attachments


def test_required_upload_refuses_an_invalid_key_before_writing(
    unregistered: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sase.bead.config.get_attachment_require_upload", lambda: True)
    (unregistered / "log.txt").write_bytes(b"log bytes")
    issue_id = create_plan(unregistered)

    _out, err, code = run_cli(["note", issue_id, "-K", "see @./log.txt"])

    assert code == 1
    assert "'acme/gone' does not name a registered project" in err
    assert "no attachments-private shared store" not in err
    with BeadProject(unregistered) as project:
        assert list(project.show(issue_id).notes) == []


def test_bead_doctor_reports_the_invalid_key_not_dangling_bytes(
    unregistered: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.bead.attachment_doctor import (
        inspect_attachment_health,
        render_attachment_health_messages,
        repair_attachment_health,
    )

    assert render_attachment_health_messages(inspect_attachment_health()) == []

    (unregistered / "log.txt").write_bytes(b"log bytes")
    issue_id = create_plan(unregistered)
    _out, err, code = run_cli(["note", issue_id, "-L", "-K", "see @./log.txt"])
    assert code == 0, err
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "cold-home"))

    report = inspect_attachment_health()

    assert report.healthy is False
    assert report.dangling == []
    rendered = "\n".join(render_attachment_health_messages(report))
    assert "'acme/gone' does not name a registered project" in rendered
    report.pending_upload = 1
    assert "acme/gone" in "\n".join(repair_attachment_health(report))


def _doctor_check(cwd: Path, project: str | None = None):
    import os

    from sase.doctor.checks_attachment_store import _check_attachment_store
    from sase.doctor.runner import DoctorContext

    return _check_attachment_store(
        DoctorContext(
            cwd=cwd,
            project=project,
            sase_home=Path(os.environ["SASE_HOME"]),
            verbose=False,
            env={},
        )
    )


def test_doctor_check_tells_an_invalid_key_from_a_missing_store(
    managed: Path, tmp_path: Path
) -> None:
    missing = _doctor_check(managed)
    assert missing.status == "SKIP"
    assert "no attachments-private shared store" in missing.summary
    assert _doctor_check(managed, RAW_KEY).summary == missing.summary

    other = tmp_path / "gone-checkout"
    _write_marker(other, _github_checkout("acme", "gone"), project_key="acme/gone")
    for check in (_doctor_check(other), _doctor_check(managed, "acme/gone")):
        assert check.status == "WARN"
        assert "'acme/gone' does not name a registered project" in check.summary
