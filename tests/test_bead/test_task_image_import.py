"""Tests for trusted-host noninteractive task-image import and cross-cwd reads."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from sase.bead.attachment_resolve import materialize_attachment_view
from sase.bead.attachments import (
    LocalAttachmentStore,
    TaskImagePolicyError,
    TaskImageSourceProvenance,
    TaskImageStoreError,
    TaskImageUploadError,
    TaskImageValidationError,
    confirm_prepared_task_image,
    import_task_image,
    prepare_agent_task_image_import,
    prepare_task_image_import,
    resolve_destination_project,
    set_remote_visibility_prober,
    upload_prepared_task_image,
)
from sase.bead.attachments.audience import audience_metadata_path
from sase.bead.attachments.outbox import read_outbox
from sase.bead.cross_project import BeadStoreOrigin
from sase.bead.model import IssueType
from sase.bead.project import BeadProject
from sase.core.paths import sase_projects_dir
from sase.sdd._sidecar_bare import (
    ensure_attachments_bare_clone,
    ensure_attachments_private_bare_clone,
)

_GIT_TIMEOUT = 60.0


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT,
    )


def _png_bytes(
    width: int = 12, height: int = 8, color: tuple[int, int, int] = (20, 120, 220)
) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color=color).save(buf, format="PNG")
    return buf.getvalue()


def _init_bare_remote(parent: Path, name: str) -> Path:
    remote = parent / name
    _git(parent, "init", "--bare", "-b", "main", name)
    _git(remote, "config", "uploadpack.allowFilter", "true")
    _git(remote, "config", "uploadpack.allowAnySHA1InWant", "true")
    return remote


def _remote_ls_tree(remote: Path, branch: str = "main") -> list[str]:
    res = subprocess.run(
        ["git", "ls-tree", "-r", "--name-only", branch],
        cwd=remote,
        check=False,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT,
    )
    if res.returncode != 0:
        return []
    return [line.strip() for line in res.stdout.splitlines() if line.strip()]


@pytest.fixture(autouse=True)
def _isolated_attachment_caches(monkeypatch: pytest.MonkeyPatch) -> Any:
    from sase.bead.attachments.git_store import reads as reads_mod
    from sase.bead.attachments.git_store import writes as writes_mod
    from sase.bead.attachments.upload import discovery as disc_mod

    monkeypatch.setattr(reads_mod, "_FETCHED_REPOS", set())
    monkeypatch.setattr(writes_mod, "_VERIFIED_PRIVATE_CLONES", {})
    monkeypatch.setattr(disc_mod, "_PUBLIC_MATERIALIZATION_ATTEMPTED", set())
    set_remote_visibility_prober(None)
    yield
    set_remote_visibility_prober(None)


def _setup_destination_project(
    tmp_path: Path,
    *,
    project_name: str = "destproj",
    configure_public: bool = True,
    configure_private: bool = True,
    public_disabled: bool = False,
    private_disabled: bool = False,
    public_max_bytes: int | None = None,
    sensitive_patterns: tuple[str, ...] = (),
) -> dict[str, Any]:
    project_root = tmp_path / project_name
    project_root.mkdir(parents=True, exist_ok=True)
    _git(project_root, "init", "-b", "main")
    _git(project_root, "config", "user.name", "Tests")
    _git(project_root, "config", "user.email", "tests@example.test")

    remotes_root = tmp_path / "remotes"
    remotes_root.mkdir(parents=True, exist_ok=True)
    public_remote = (
        _init_bare_remote(remotes_root, f"{project_name}-attachments.git")
        if configure_public
        else None
    )
    private_remote = (
        _init_bare_remote(remotes_root, f"{project_name}-attachments-private.git")
        if configure_private
        else None
    )
    plans_remote = _init_bare_remote(remotes_root, f"{project_name}-plans.git")
    beads_remote = _init_bare_remote(remotes_root, f"{project_name}-beads.git")

    sase_yml_lines: list[str] = ["vcs_provider: bare_git"]
    if public_max_bytes is not None or sensitive_patterns:
        sase_yml_lines.append("bead:")
        sase_yml_lines.append("  attachments:")
        if public_max_bytes is not None:
            sase_yml_lines.append(f"    public_max_bytes: {public_max_bytes}")
        if sensitive_patterns:
            sase_yml_lines.append("    sensitive_patterns:")
            for pat in sensitive_patterns:
                sase_yml_lines.append(f"      - {json.dumps(pat)}")
    sase_yml_lines.append("repos:")
    sase_yml_lines.append("  sidecar:")
    sase_yml_lines.append("    builtin:")
    sase_yml_lines.append("      plans:")
    sase_yml_lines.append(f"        remote_url: file://{plans_remote}")
    sase_yml_lines.append("      beads:")
    sase_yml_lines.append(f"        remote_url: file://{beads_remote}")
    if public_remote is not None or private_remote is not None:
        sase_yml_lines.append("    custom:")
    if public_remote is not None:
        sase_yml_lines.append("      attachments:")
        sase_yml_lines.append(f"        remote_url: file://{public_remote}")
        if public_disabled:
            sase_yml_lines.append("        disabled: true")
    if private_remote is not None:
        sase_yml_lines.append("      attachments-private:")
        sase_yml_lines.append(f"        remote_url: file://{private_remote}")
        if private_disabled:
            sase_yml_lines.append("        disabled: true")

    (project_root / "sase").mkdir(parents=True, exist_ok=True)
    (project_root / "sase" / "sase.yml").write_text(
        "\n".join(sase_yml_lines) + "\n", encoding="utf-8"
    )

    beads_proj = BeadProject.init(project_root, beads_dirname="sase/repos/beads")

    proj_dir = sase_projects_dir() / project_name
    proj_dir.mkdir(parents=True, exist_ok=True)
    spec_file = proj_dir / f"{project_name}.sase"
    spec_file.write_text(
        f"WORKSPACE_DIR: {project_root}/\n",
        encoding="utf-8",
    )

    sdd_sidecars: dict[str, Any] = {
        "plans": {
            "repo": f"{project_name}-plans",
            "remote_url": f"file://{plans_remote}",
        },
        "beads": {
            "repo": f"{project_name}-beads",
            "remote_url": f"file://{beads_remote}",
        },
    }
    if public_remote is not None:
        sdd_sidecars["attachments"] = {
            "repo": f"{project_name}-attachments",
            "remote_url": f"file://{public_remote}",
        }
        pub_clone = proj_dir / "repos" / "attachments"
        ensure_attachments_bare_clone(
            pub_clone, f"file://{public_remote}", role="attachments"
        )
    if private_remote is not None:
        sdd_sidecars["attachments-private"] = {
            "repo": f"{project_name}-attachments-private",
            "remote_url": f"file://{private_remote}",
        }
        priv_clone = proj_dir / "repos" / "attachments-private"
        ensure_attachments_private_bare_clone(priv_clone, f"file://{private_remote}")

    (project_root / ".sase").mkdir(parents=True, exist_ok=True)
    (project_root / ".sase" / "sdd-store.json").write_text(
        json.dumps(
            {
                "schema_version": 3,
                "storage": "sidecar_repos",
                "sidecars": sdd_sidecars,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    set_remote_visibility_prober(
        lambda url: (
            "public"
            if url and "attachments.git" in url and "private" not in url
            else ("private" if url and "private" in url else "unknown")
        )
    )

    origin = BeadStoreOrigin(
        project_key=project_name,
        project_label=project_name,
        primary_workspace=project_root,
        beads_dir=beads_proj.beads_dir,
    )
    return {
        "project_root": project_root,
        "beads_project": beads_proj,
        "beads_dir": beads_proj.beads_dir,
        "public_remote": public_remote,
        "private_remote": private_remote,
        "beads_remote": beads_remote,
        "proj_dir": proj_dir,
        "origin": origin,
    }


def _provenance(**overrides: Any) -> TaskImageSourceProvenance:
    defaults: dict[str, Any] = {
        "caller": "host",
        "writer": "bob-dispatch",
        "owner_authorized": True,
        "candidate_name": "shot.png",
        "source_path": None,
        "destination": None,
        "existing_attachments": (),
    }
    defaults.update(overrides)
    return TaskImageSourceProvenance(**defaults)


def test_public_import_from_wrong_cwd_uploads_and_reads_fresh(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup = _setup_destination_project(tmp_path)
    wrong_cwd = tmp_path / "scheduler-wrong-cwd"
    wrong_cwd.mkdir()
    monkeypatch.chdir(wrong_cwd)

    image_bytes = _png_bytes(16, 10)
    dest_info = resolve_destination_project(setup["origin"])
    assert dest_info.project_key == "destproj"
    assert dest_info.primary_workspace == setup["project_root"]

    uploaded = import_task_image(
        setup["origin"],
        _provenance(
            destination="public",
            source_path=tmp_path / "inbox" / "capture.png",
            candidate_name="capture",
        ),
        io.BytesIO(image_bytes),
    )

    assert uploaded.visibility == "public"
    assert uploaded.store_role == "attachments"
    assert uploaded.tier_name == "public"
    assert uploaded.name == "capture.png"
    assert uploaded.wire["visibility"] == "public"
    assert uploaded.wire["mime_type"] == "image/png"
    assert uploaded.wire["image"] == {"width": 16, "height": 10}
    assert read_outbox("destproj") == []

    pub_files = _remote_ls_tree(setup["public_remote"])
    assert (
        f"files/objects/sha256/{uploaded.sha256[:2]}/{uploaded.sha256}.png" in pub_files
    )
    assert _remote_ls_tree(setup["private_remote"]) == []

    issue = setup["beads_project"].create(
        title="Imported screenshot task",
        issue_type=IssueType.TASK,
        size="small",
        task_type="feature",
        notes=f"Attached screenshot @attachment:{uploaded.name}",
        initial_attachments=[uploaded.wire],
    )

    # Simulate a fresh reader host with empty local CAS and clean fetch memos,
    # still running from an unrelated wrong working directory.
    assert LocalAttachmentStore().remove(uploaded.sha256)
    from sase.bead.attachments.git_store import reads as reads_mod

    reads_mod._FETCHED_REPOS.clear()
    view_path = materialize_attachment_view(issue.id, uploaded.name)
    assert view_path.is_file()
    assert view_path.suffix == ".png"
    assert view_path.read_bytes() == image_bytes

    # Also test `sase bead attachment path` CLI from wrong cwd after clearing CAS again.
    assert LocalAttachmentStore().remove(uploaded.sha256)
    reads_mod._FETCHED_REPOS.clear()
    from sase.bead.cli_attachment import (
        _handle_bead_attachment_list,
        _handle_bead_attachment_path,
    )

    capsys.readouterr()
    _handle_bead_attachment_path(argparse.Namespace(id=issue.id, name=uploaded.name))
    out = capsys.readouterr().out.strip()
    assert Path(out).read_bytes() == image_bytes

    capsys.readouterr()
    _handle_bead_attachment_list(argparse.Namespace(id=issue.id, json=True))
    listed = json.loads(capsys.readouterr().out)
    assert listed["attachments"][0]["availability"] == "cached"

    # Also verify cross-project batch show resolves attachment availability
    # from wrong_cwd when CAS is empty.
    assert LocalAttachmentStore().remove(uploaded.sha256)
    reads_mod._FETCHED_REPOS.clear()
    from sase.bead.attachments.fetch import fetch_context
    from sase.bead.cli_show_batch import resolve_show_batch
    from sase.bead.cli_show_batch_render import render_show_batch
    from sase.bead.cli_detail_style import DetailStyle

    batch = resolve_show_batch(
        None, [issue.id], format_name="json", include_links=False
    )
    with fetch_context(mode="auto"):
        shown_json = json.loads(
            render_show_batch(
                batch,
                format_name="json",
                include_links=False,
                style=DetailStyle.PLAIN,
                wrap=None,
            )
        )
    att_json = shown_json["issue"]["notes"][0]["attachments"][0]
    assert att_json["name"] == uploaded.name
    assert att_json["availability"] == "cached"
    assert Path(att_json["local_path"]).read_bytes() == image_bytes


def test_private_import_never_routes_to_public_store(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    setup = _setup_destination_project(tmp_path)
    wrong_cwd = tmp_path / "wrong-cwd"
    wrong_cwd.mkdir()
    monkeypatch.chdir(wrong_cwd)

    uploaded = import_task_image(
        setup["project_root"],
        _provenance(destination="private", candidate_name="priv.png"),
        io.BytesIO(_png_bytes(8, 8)),
    )

    assert uploaded.visibility == "private"
    assert uploaded.store_role == "attachments-private"
    assert uploaded.tier_name == "git"
    assert uploaded.wire["visibility"] == "private"
    assert _remote_ls_tree(setup["public_remote"]) == []
    priv_files = _remote_ls_tree(setup["private_remote"])
    assert f"files/objects/sha256/{uploaded.sha256[:2]}/{uploaded.sha256}" in priv_files


def test_policy_refusals_never_widen_or_leak_paths_or_bytes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    setup = _setup_destination_project(
        tmp_path,
        public_max_bytes=200,
        sensitive_patterns=("secret-*.png",),
    )
    large_buf = io.BytesIO()
    raw_pixels = os.urandom(64 * 64 * 3)
    Image.frombytes("RGB", (64, 64), raw_pixels).save(large_buf, format="PNG")
    large_png = large_buf.getvalue()
    assert len(large_png) > 200
    small_png = _png_bytes(2, 2)
    assert len(small_png) < 200

    # Agent caller is refused even with owner authorization.
    with pytest.raises(TaskImagePolicyError) as exc_info:
        prepare_task_image_import(
            setup["origin"],
            _provenance(caller="agent", destination="public"),
            io.BytesIO(small_png),
        )
    assert exc_info.value.rule == "agent_caller"

    # Ambient agent marker also refuses host spoofing.
    monkeypatch.setenv("SASE_AGENT", "1")
    with pytest.raises(TaskImagePolicyError) as exc_info:
        prepare_task_image_import(
            setup["origin"],
            _provenance(caller="host", destination="public"),
            io.BytesIO(small_png),
        )
    assert exc_info.value.rule == "agent_caller"
    monkeypatch.delenv("SASE_AGENT", raising=False)

    # Missing writer or authorization fails.
    with pytest.raises(TaskImagePolicyError) as exc_info:
        prepare_task_image_import(
            setup["origin"],
            _provenance(writer="  ", destination="public"),
            io.BytesIO(small_png),
        )
    assert exc_info.value.rule == "missing_writer"

    with pytest.raises(TaskImagePolicyError) as exc_info:
        prepare_task_image_import(
            setup["origin"],
            _provenance(owner_authorized=False, destination="private"),
            io.BytesIO(small_png),
        )
    assert exc_info.value.rule == "missing_authorization"

    # Sensitive path refuses without echoing the secret path or filename.
    secret_path = "/tmp/bob-vault/secret-api-token-filename.png"
    with pytest.raises(TaskImagePolicyError) as exc_info:
        prepare_task_image_import(
            setup["origin"],
            _provenance(
                destination="public",
                source_path=secret_path,
                candidate_name="secret-api-token-filename.png",
            ),
            io.BytesIO(small_png),
        )
    assert exc_info.value.rule == "sensitive_path"
    assert "secret-api-token-filename" not in str(exc_info.value)
    assert "/tmp/bob-vault" not in str(exc_info.value)

    # Over-cap public image refuses and never falls back to private store.
    with pytest.raises(TaskImagePolicyError) as exc_info:
        import_task_image(
            setup["origin"],
            _provenance(destination="public", candidate_name="huge.png"),
            io.BytesIO(large_png),
        )
    assert exc_info.value.rule == "over_cap"
    assert _remote_ls_tree(setup["public_remote"]) == []
    assert _remote_ls_tree(setup["private_remote"]) == []

    # Secret scanner hit refuses without echoing bytes.
    monkeypatch.setattr(
        "sase.bead.attachments.task_import.scan_cas_object",
        lambda *_a, **_kw: {
            "outcome": "hit",
            "bytes_scanned": 16,
            "rules_version": 2,
            "rule": "private_key",
        },
    )
    with pytest.raises(TaskImagePolicyError) as exc_info:
        prepare_task_image_import(
            setup["origin"],
            _provenance(destination="public"),
            io.BytesIO(small_png),
        )
    assert exc_info.value.rule == "scan_hit"


@pytest.mark.parametrize(
    ("candidate_name", "payload"),
    [
        ("disguised.png", b"not actually a png image at all"),
        ("vector.svg", b'<svg xmlns="http://www.w3.org/2000/svg"><rect/></svg>'),
        ("corrupt.png", b"\x89PNG\r\n\x1a\n" + b"truncated-garbage"),
        ("empty.png", b""),
    ],
)
def test_validation_rejects_non_image_or_corrupt_streams_cleanly(
    tmp_path: Path,
    candidate_name: str,
    payload: bytes,
) -> None:
    setup = _setup_destination_project(tmp_path)
    with pytest.raises(TaskImageValidationError) as exc_info:
        prepare_task_image_import(
            setup["origin"],
            _provenance(destination="public", candidate_name=candidate_name),
            io.BytesIO(payload),
        )
    assert candidate_name not in str(exc_info.value)
    assert "truncated-garbage" not in str(exc_info.value)
    assert _remote_ls_tree(setup["public_remote"]) == []


def test_store_misconfigurations_fail_loud_without_fallback(tmp_path: Path) -> None:
    # 1. Disabled public role refuses explicit public request (no private fallback).
    disabled_setup = _setup_destination_project(
        tmp_path / "disabled", project_name="disabledproj", public_disabled=True
    )
    with pytest.raises(TaskImageStoreError):
        prepare_task_image_import(
            disabled_setup["origin"],
            _provenance(destination="public"),
            io.BytesIO(_png_bytes(4, 4)),
        )

    # 2. Public clone remote misconfigured to beads remote refuses.
    wrong_remote_setup = _setup_destination_project(
        tmp_path / "wrong_remote", project_name="wrongremoteproj"
    )
    pub_clone = wrong_remote_setup["proj_dir"] / "repos" / "attachments"
    _git(
        pub_clone,
        "remote",
        "set-url",
        "origin",
        f"file://{wrong_remote_setup['beads_remote']}",
    )
    with pytest.raises(TaskImageStoreError):
        prepare_task_image_import(
            wrong_remote_setup["origin"],
            _provenance(destination="public"),
            io.BytesIO(_png_bytes(4, 4)),
        )

    # 3. Public clone remote returning private visibility refuses.
    vis_setup = _setup_destination_project(tmp_path / "vis", project_name="visproj")
    set_remote_visibility_prober(lambda _url: "private")
    with pytest.raises(TaskImageStoreError):
        prepare_task_image_import(
            vis_setup["origin"],
            _provenance(destination="public"),
            io.BytesIO(_png_bytes(4, 4)),
        )

    # 4. Private clone remote returning public visibility refuses.
    set_remote_visibility_prober(lambda _url: "public")
    with pytest.raises(TaskImageStoreError):
        prepare_task_image_import(
            vis_setup["origin"],
            _provenance(destination="private"),
            io.BytesIO(_png_bytes(4, 4)),
        )

    # 5. Non-bare or replaced clone directory refuses.
    non_bare_setup = _setup_destination_project(
        tmp_path / "non_bare", project_name="nonbareproj"
    )
    bad_clone = non_bare_setup["proj_dir"] / "repos" / "attachments"
    shutil.rmtree(bad_clone)
    bad_clone.mkdir(parents=True)
    with pytest.raises(TaskImageStoreError):
        prepare_task_image_import(
            non_bare_setup["origin"],
            _provenance(destination="public"),
            io.BytesIO(_png_bytes(4, 4)),
        )


def test_upload_requires_remote_confirmation_and_rejects_local_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    setup = _setup_destination_project(tmp_path)
    prepared = prepare_task_image_import(
        setup["origin"],
        _provenance(destination="public", candidate_name="confirm.png"),
        io.BytesIO(_png_bytes(6, 6)),
    )
    # Prepare did not upload yet.
    assert _remote_ls_tree(setup["public_remote"]) == []

    # Simulate a broken upload that reports elapsed time without actually pushing.
    pub_store = prepared.stores["public"]
    monkeypatch.setattr(pub_store, "put", lambda *a, **kw: None)
    with pytest.raises(TaskImageUploadError):
        upload_prepared_task_image(prepared)

    # Even if an object is committed only to the local bare clone without
    # pushing to the upstream remote, remote confirmation must fail loudly.
    def _local_commit_only(
        sha256: str,
        src: Path,
        size_bytes: int,
        progress: Any = None,
        *,
        mime_type: str | None = None,
    ) -> None:
        del size_bytes, progress
        from sase.bead.attachments.git_store.plumbing import (
            build_tree,
            commit_tree,
            update_ref,
            write_object,
        )
        from sase.core.rust import require_rust_binding

        rel = require_rust_binding("attachment_public_object_relpath")(
            sha256, mime_type or "image/png"
        )
        blob = write_object(pub_store._repo, src, 10.0)
        base = pub_store._cached_tip(pub_store._branch())
        tree = build_tree(pub_store._repo, base, blob, rel)
        commit = commit_tree(
            pub_store._repo, tree, [] if base is None else ["-p", base], "local only"
        )
        update_ref(pub_store._repo, f"refs/heads/{pub_store._branch()}", commit)

    monkeypatch.setattr(pub_store, "put", _local_commit_only)
    with pytest.raises(TaskImageUploadError):
        upload_prepared_task_image(prepared)


def test_wrong_extension_is_normalized_to_magic_mime(tmp_path: Path) -> None:
    setup = _setup_destination_project(tmp_path)
    buf = io.BytesIO()
    Image.new("RGB", (10, 6), color=(200, 30, 30)).save(buf, format="JPEG")
    uploaded = import_task_image(
        setup["origin"],
        _provenance(destination="public", candidate_name="photo.png"),
        io.BytesIO(buf.getvalue()),
    )
    assert uploaded.prepared.mime_type == "image/jpeg"
    assert uploaded.name == "photo.jpg"
    pub_files = _remote_ls_tree(setup["public_remote"])
    assert (
        f"files/objects/sha256/{uploaded.sha256[:2]}/{uploaded.sha256}.jpg" in pub_files
    )
    confirm_prepared_task_image(uploaded.prepared)


def test_confirm_prepared_task_image_checks_store_and_tier(tmp_path: Path) -> None:
    setup = _setup_destination_project(tmp_path)
    prepared = prepare_task_image_import(
        setup["origin"],
        _provenance(destination="public", candidate_name="shot.png"),
        io.BytesIO(_png_bytes(8, 6)),
    )
    with pytest.raises(TaskImageUploadError):
        confirm_prepared_task_image(prepared)
    uploaded = upload_prepared_task_image(prepared)
    confirm_prepared_task_image(uploaded.prepared)

    mismatched = replace(uploaded.prepared, tier_name="git")
    with pytest.raises(TaskImageStoreError, match="fallback to non-public"):
        confirm_prepared_task_image(mismatched)


def test_collisions_and_repeated_uploads(tmp_path: Path) -> None:
    setup = _setup_destination_project(tmp_path)
    first_bytes = _png_bytes(6, 6, color=(10, 20, 30))
    second_bytes = _png_bytes(6, 6, color=(40, 50, 60))

    first = import_task_image(
        setup["origin"],
        _provenance(destination="public", candidate_name="shot.png"),
        io.BytesIO(first_bytes),
    )
    assert first.name == "shot.png"

    # Different bytes with same candidate name deduplicate to shot-2.png.
    second = import_task_image(
        setup["origin"],
        _provenance(
            destination="public",
            candidate_name="shot.png",
            existing_attachments=[first.wire],
        ),
        io.BytesIO(second_bytes),
    )
    assert second.name == "shot-2.png"

    # Identical bytes with same existing roster reuse shot.png cleanly.
    repeat = import_task_image(
        setup["origin"],
        _provenance(
            destination="public",
            candidate_name="shot.png",
            existing_attachments=[first.wire, second.wire],
        ),
        io.BytesIO(first_bytes),
    )
    assert repeat.name == "shot.png"
    assert repeat.sha256 == first.sha256
    pub_files = _remote_ls_tree(setup["public_remote"])
    assert f"files/objects/sha256/{first.sha256[:2]}/{first.sha256}.png" in pub_files
    assert f"files/objects/sha256/{second.sha256[:2]}/{second.sha256}.png" in pub_files


def _assert_safe_error_text(message: str, *forbidden: str) -> None:
    lowered = message.lower()
    for token in forbidden:
        if token:
            assert token.lower() not in lowered


def test_agent_private_import_succeeds_under_agent_marker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    setup = _setup_destination_project(tmp_path)
    monkeypatch.setenv("SASE_AGENT_NAME", "bob-cli-117.1.1")
    monkeypatch.setattr(
        "sase.bead.attachments.provenance.bead_store_visibility",
        lambda: "public",
    )
    png = _png_bytes(8, 8)
    prepared = prepare_agent_task_image_import(
        setup["origin"],
        _provenance(destination="private", candidate_name="agent.png"),
        io.BytesIO(png),
    )
    assert prepared.visibility == "private"
    assert prepared.store_role == "attachments-private"
    assert prepared.tier_name == "git"
    assert prepared.wire["visibility"] == "private"
    assert "reason" not in prepared.wire
    assert prepared.rule == "fail_private"
    assert prepared.reason == "no public evidence"
    meta = json.loads(
        audience_metadata_path(prepared.sha256).read_text(encoding="utf-8")
    )
    assert meta["rule"] == "fail_private"
    assert meta["reason"] == "no public evidence"
    assert meta["explicit"] is False
    assert "widenable" not in meta

    uploaded = upload_prepared_task_image(prepared)
    confirm_prepared_task_image(uploaded.prepared)
    assert _remote_ls_tree(setup["public_remote"]) == []
    priv_files = _remote_ls_tree(setup["private_remote"])
    assert f"files/objects/sha256/{uploaded.sha256[:2]}/{uploaded.sha256}" in priv_files

    with pytest.raises(TaskImagePolicyError) as exc_info:
        prepare_task_image_import(
            setup["origin"],
            _provenance(caller="host", destination="private"),
            io.BytesIO(png),
        )
    assert exc_info.value.rule == "agent_caller"


@pytest.mark.parametrize("destination", ["public", "unknown", None])
def test_agent_import_refuses_non_private_destination(
    tmp_path: Path,
    destination: str | None,
) -> None:
    setup = _setup_destination_project(tmp_path)
    png = _png_bytes(4, 4)
    digest = hashlib.sha256(png).hexdigest()
    local = LocalAttachmentStore()
    assert not local.has(digest)
    with pytest.raises(TaskImagePolicyError) as exc_info:
        prepare_agent_task_image_import(
            setup["origin"],
            _provenance(destination=destination, candidate_name="nope.png"),
            io.BytesIO(png),
        )
    assert exc_info.value.rule == "agent_private_only"
    _assert_safe_error_text(
        str(exc_info.value), "nope.png", str(tmp_path), png[:8].hex()
    )
    assert not local.has(digest)


def test_agent_import_missing_or_disabled_private_store_fails(
    tmp_path: Path,
) -> None:
    missing = _setup_destination_project(
        tmp_path / "missing",
        project_name="missingpriv",
        configure_private=False,
    )
    with pytest.raises(TaskImageStoreError):
        prepare_agent_task_image_import(
            missing["origin"],
            _provenance(destination="private"),
            io.BytesIO(_png_bytes(4, 4)),
        )

    disabled = _setup_destination_project(
        tmp_path / "disabled",
        project_name="disabledpriv",
        private_disabled=True,
    )
    with pytest.raises(TaskImageStoreError):
        prepare_agent_task_image_import(
            disabled["origin"],
            _provenance(destination="private"),
            io.BytesIO(_png_bytes(4, 4)),
        )

    vis = _setup_destination_project(tmp_path / "vis", project_name="agentvis")
    set_remote_visibility_prober(lambda _url: "public")
    with pytest.raises(TaskImageStoreError):
        prepare_agent_task_image_import(
            vis["origin"],
            _provenance(destination="private"),
            io.BytesIO(_png_bytes(4, 4)),
        )


def test_agent_upload_rejects_local_only_without_remote_confirmation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    setup = _setup_destination_project(tmp_path)
    monkeypatch.setattr(
        "sase.bead.attachments.provenance.bead_store_visibility",
        lambda: "public",
    )
    prepared = prepare_agent_task_image_import(
        setup["origin"],
        _provenance(destination="private", candidate_name="confirm.png"),
        io.BytesIO(_png_bytes(6, 6)),
    )
    assert _remote_ls_tree(setup["private_remote"]) == []
    git_store = prepared.stores["git"]

    def _local_commit_only(
        sha256: str,
        src: Path,
        size_bytes: int,
        progress: Any = None,
        *,
        mime_type: str | None = None,
    ) -> None:
        del size_bytes, progress, mime_type
        from sase.bead.attachments.git_store.plumbing import (
            build_tree,
            commit_tree,
            update_ref,
            write_object,
        )
        from sase.core.rust import require_rust_binding

        rel = require_rust_binding("artifact_object_relpath")(sha256)
        blob = write_object(git_store._repo, src, 10.0)
        base = git_store._cached_tip(git_store._branch())
        tree = build_tree(git_store._repo, base, blob, rel)
        commit = commit_tree(
            git_store._repo, tree, [] if base is None else ["-p", base], "local only"
        )
        update_ref(git_store._repo, f"refs/heads/{git_store._branch()}", commit)

    monkeypatch.setattr(git_store, "put", _local_commit_only)
    with pytest.raises(TaskImageUploadError):
        upload_prepared_task_image(prepared)
    assert _remote_ls_tree(setup["private_remote"]) == []
    assert _remote_ls_tree(setup["public_remote"]) == []


@pytest.mark.parametrize(
    ("candidate_name", "payload"),
    [
        ("disguised.png", b"not actually a png image at all"),
        ("vector.svg", b'<svg xmlns="http://www.w3.org/2000/svg"><rect/></svg>'),
        ("corrupt.png", b"\x89PNG\r\n\x1a\n" + b"truncated-garbage"),
        ("empty.png", b""),
    ],
)
def test_agent_validation_rejects_non_image_or_corrupt_streams(
    tmp_path: Path,
    candidate_name: str,
    payload: bytes,
) -> None:
    setup = _setup_destination_project(tmp_path)
    with pytest.raises(TaskImageValidationError) as exc_info:
        prepare_agent_task_image_import(
            setup["origin"],
            _provenance(destination="private", candidate_name=candidate_name),
            io.BytesIO(payload),
        )
    _assert_safe_error_text(str(exc_info.value), candidate_name, "truncated-garbage")


def test_agent_import_refuses_non_private_audience_before_cas(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    setup = _setup_destination_project(tmp_path)
    png = _png_bytes(4, 4)
    digest = hashlib.sha256(png).hexdigest()
    monkeypatch.setattr(
        "sase.bead.attachments.task_import.decide_audience",
        lambda _facts: {
            "outcome": "public",
            "rule": "forced_public",
            "reason": "forced public",
        },
    )
    with pytest.raises(TaskImagePolicyError) as exc_info:
        prepare_agent_task_image_import(
            setup["origin"],
            _provenance(
                destination="private",
                caller="host",
                owner_authorized=True,
                candidate_name="forced.png",
            ),
            io.BytesIO(png),
        )
    assert exc_info.value.outcome == "public"
    assert exc_info.value.rule == "forced_public"
    _assert_safe_error_text(str(exc_info.value), "forced.png")
    assert not LocalAttachmentStore().has(digest)


def test_agent_reimport_preserves_publish_refusal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.bead.attachments.audience import (
        audience_metadata_path,
        write_audience_metadata,
    )
    from sase.bead.cli_attachment_publish import _metadata_refuses_publish

    setup = _setup_destination_project(tmp_path)
    monkeypatch.setattr(
        "sase.bead.attachments.provenance.bead_store_visibility",
        lambda: "public",
    )
    png = _png_bytes(5, 5)
    digest = hashlib.sha256(png).hexdigest()
    write_audience_metadata(
        sha256=digest,
        rule="sensitive_path",
        reason="blocked path",
        explicit=True,
    )
    prepared = prepare_agent_task_image_import(
        setup["origin"],
        _provenance(destination="private", candidate_name="blocked.png"),
        io.BytesIO(png),
    )
    assert prepared.sha256 == digest
    meta = json.loads(audience_metadata_path(digest).read_text(encoding="utf-8"))
    assert _metadata_refuses_publish(meta)
    assert meta["rule"] == "sensitive_path"
    assert meta["reason"] == "blocked path"
