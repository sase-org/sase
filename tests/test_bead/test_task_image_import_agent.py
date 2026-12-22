"""Agent-initiated task-image imports are private-only and never leak."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
from typing import Any

import pytest

from sase.bead.attachments import (
    LocalAttachmentStore,
    TaskImagePolicyError,
    TaskImageStoreError,
    TaskImageUploadError,
    TaskImageValidationError,
    confirm_prepared_task_image,
    prepare_agent_task_image_import,
    prepare_task_image_import,
    set_remote_visibility_prober,
    upload_prepared_task_image,
)
from sase.bead.attachments.audience import audience_metadata_path
from tests.test_bead._task_image_import_helpers import (
    assert_safe_error_text,
    isolated_attachment_caches,  # noqa: F401 (registers the autouse fixture)
    png_bytes,
    provenance,
    remote_ls_tree,
    setup_destination_project,
)


def test_agent_private_import_succeeds_under_agent_marker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    setup = setup_destination_project(tmp_path)
    monkeypatch.setenv("SASE_AGENT_NAME", "bob-cli-117.1.1")
    monkeypatch.setattr(
        "sase.bead.attachments.provenance.bead_store_visibility",
        lambda: "public",
    )
    png = png_bytes(8, 8)
    prepared = prepare_agent_task_image_import(
        setup["origin"],
        provenance(destination="private", candidate_name="agent.png"),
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
    assert remote_ls_tree(setup["public_remote"]) == []
    priv_files = remote_ls_tree(setup["private_remote"])
    assert f"files/objects/sha256/{uploaded.sha256[:2]}/{uploaded.sha256}" in priv_files

    with pytest.raises(TaskImagePolicyError) as exc_info:
        prepare_task_image_import(
            setup["origin"],
            provenance(caller="host", destination="private"),
            io.BytesIO(png),
        )
    assert exc_info.value.rule == "agent_caller"


@pytest.mark.parametrize("destination", ["public", "unknown", None])
def test_agent_import_refuses_non_private_destination(
    tmp_path: Path,
    destination: str | None,
) -> None:
    setup = setup_destination_project(tmp_path)
    png = png_bytes(4, 4)
    digest = hashlib.sha256(png).hexdigest()
    local = LocalAttachmentStore()
    assert not local.has(digest)
    with pytest.raises(TaskImagePolicyError) as exc_info:
        prepare_agent_task_image_import(
            setup["origin"],
            provenance(destination=destination, candidate_name="nope.png"),
            io.BytesIO(png),
        )
    assert exc_info.value.rule == "agent_private_only"
    assert_safe_error_text(
        str(exc_info.value), "nope.png", str(tmp_path), png[:8].hex()
    )
    assert not local.has(digest)


def test_agent_import_missing_or_disabled_private_store_fails(
    tmp_path: Path,
) -> None:
    missing = setup_destination_project(
        tmp_path / "missing",
        project_name="missingpriv",
        configure_private=False,
    )
    with pytest.raises(TaskImageStoreError):
        prepare_agent_task_image_import(
            missing["origin"],
            provenance(destination="private"),
            io.BytesIO(png_bytes(4, 4)),
        )

    disabled = setup_destination_project(
        tmp_path / "disabled",
        project_name="disabledpriv",
        private_disabled=True,
    )
    with pytest.raises(TaskImageStoreError):
        prepare_agent_task_image_import(
            disabled["origin"],
            provenance(destination="private"),
            io.BytesIO(png_bytes(4, 4)),
        )

    vis = setup_destination_project(tmp_path / "vis", project_name="agentvis")
    set_remote_visibility_prober(lambda _url: "public")
    with pytest.raises(TaskImageStoreError):
        prepare_agent_task_image_import(
            vis["origin"],
            provenance(destination="private"),
            io.BytesIO(png_bytes(4, 4)),
        )


def test_agent_upload_rejects_local_only_without_remote_confirmation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    setup = setup_destination_project(tmp_path)
    monkeypatch.setattr(
        "sase.bead.attachments.provenance.bead_store_visibility",
        lambda: "public",
    )
    prepared = prepare_agent_task_image_import(
        setup["origin"],
        provenance(destination="private", candidate_name="confirm.png"),
        io.BytesIO(png_bytes(6, 6)),
    )
    assert remote_ls_tree(setup["private_remote"]) == []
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
    assert remote_ls_tree(setup["private_remote"]) == []
    assert remote_ls_tree(setup["public_remote"]) == []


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
    setup = setup_destination_project(tmp_path)
    with pytest.raises(TaskImageValidationError) as exc_info:
        prepare_agent_task_image_import(
            setup["origin"],
            provenance(destination="private", candidate_name=candidate_name),
            io.BytesIO(payload),
        )
    assert_safe_error_text(str(exc_info.value), candidate_name, "truncated-garbage")


def test_agent_import_refuses_non_private_audience_before_cas(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    setup = setup_destination_project(tmp_path)
    png = png_bytes(4, 4)
    digest = hashlib.sha256(png).hexdigest()
    monkeypatch.setattr(
        "sase.bead.attachments._task_import_image.decide_audience",
        lambda _facts: {
            "outcome": "public",
            "rule": "forced_public",
            "reason": "forced public",
        },
    )
    with pytest.raises(TaskImagePolicyError) as exc_info:
        prepare_agent_task_image_import(
            setup["origin"],
            provenance(
                destination="private",
                caller="host",
                owner_authorized=True,
                candidate_name="forced.png",
            ),
            io.BytesIO(png),
        )
    assert exc_info.value.outcome == "public"
    assert exc_info.value.rule == "forced_public"
    assert_safe_error_text(str(exc_info.value), "forced.png")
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

    setup = setup_destination_project(tmp_path)
    monkeypatch.setattr(
        "sase.bead.attachments.provenance.bead_store_visibility",
        lambda: "public",
    )
    png = png_bytes(5, 5)
    digest = hashlib.sha256(png).hexdigest()
    write_audience_metadata(
        sha256=digest,
        rule="sensitive_path",
        reason="blocked path",
        explicit=True,
    )
    prepared = prepare_agent_task_image_import(
        setup["origin"],
        provenance(destination="private", candidate_name="blocked.png"),
        io.BytesIO(png),
    )
    assert prepared.sha256 == digest
    meta = json.loads(audience_metadata_path(digest).read_text(encoding="utf-8"))
    assert _metadata_refuses_publish(meta)
    assert meta["rule"] == "sensitive_path"
    assert meta["reason"] == "blocked path"
