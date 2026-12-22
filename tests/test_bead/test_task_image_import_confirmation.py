"""Task-image uploads count only once the remote store confirms them."""

from __future__ import annotations

import io
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from sase.bead.attachments import (
    TaskImageStoreError,
    TaskImageUploadError,
    confirm_prepared_task_image,
    prepare_task_image_import,
    upload_prepared_task_image,
)
from tests.test_bead._task_image_import_helpers import (
    isolated_attachment_caches,  # noqa: F401 (registers the autouse fixture)
    png_bytes,
    provenance,
    remote_ls_tree,
    setup_destination_project,
)


def test_upload_requires_remote_confirmation_and_rejects_local_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    setup = setup_destination_project(tmp_path)
    prepared = prepare_task_image_import(
        setup["origin"],
        provenance(destination="public", candidate_name="confirm.png"),
        io.BytesIO(png_bytes(6, 6)),
    )
    # Prepare did not upload yet.
    assert remote_ls_tree(setup["public_remote"]) == []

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


def test_confirm_prepared_task_image_checks_store_and_tier(tmp_path: Path) -> None:
    setup = setup_destination_project(tmp_path)
    prepared = prepare_task_image_import(
        setup["origin"],
        provenance(destination="public", candidate_name="shot.png"),
        io.BytesIO(png_bytes(8, 6)),
    )
    with pytest.raises(TaskImageUploadError):
        confirm_prepared_task_image(prepared)
    uploaded = upload_prepared_task_image(prepared)
    confirm_prepared_task_image(uploaded.prepared)

    mismatched = replace(uploaded.prepared, tier_name="git")
    with pytest.raises(TaskImageStoreError, match="fallback to non-public"):
        confirm_prepared_task_image(mismatched)
