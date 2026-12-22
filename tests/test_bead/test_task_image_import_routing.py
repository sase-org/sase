"""Task-image imports reach the right store and read back from any directory."""

from __future__ import annotations

import argparse
import io
import json
from pathlib import Path

import pytest
from PIL import Image

from sase.bead.attachment_resolve import materialize_attachment_view
from sase.bead.attachments import (
    LocalAttachmentStore,
    confirm_prepared_task_image,
    import_task_image,
    resolve_destination_project,
)
from sase.bead.attachments.outbox import read_outbox
from sase.bead.model import IssueType
from tests.test_bead._task_image_import_helpers import (
    isolated_attachment_caches,  # noqa: F401 (registers the autouse fixture)
    png_bytes,
    provenance,
    remote_ls_tree,
    setup_destination_project,
)


def test_public_import_from_wrong_cwd_uploads_and_reads_fresh(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup = setup_destination_project(tmp_path)
    wrong_cwd = tmp_path / "scheduler-wrong-cwd"
    wrong_cwd.mkdir()
    monkeypatch.chdir(wrong_cwd)

    image_bytes = png_bytes(16, 10)
    dest_info = resolve_destination_project(setup["origin"])
    assert dest_info.project_key == "destproj"
    assert dest_info.primary_workspace == setup["project_root"]

    uploaded = import_task_image(
        setup["origin"],
        provenance(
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

    pub_files = remote_ls_tree(setup["public_remote"])
    assert (
        f"files/objects/sha256/{uploaded.sha256[:2]}/{uploaded.sha256}.png" in pub_files
    )
    assert remote_ls_tree(setup["private_remote"]) == []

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
    setup = setup_destination_project(tmp_path)
    wrong_cwd = tmp_path / "wrong-cwd"
    wrong_cwd.mkdir()
    monkeypatch.chdir(wrong_cwd)

    uploaded = import_task_image(
        setup["project_root"],
        provenance(destination="private", candidate_name="priv.png"),
        io.BytesIO(png_bytes(8, 8)),
    )

    assert uploaded.visibility == "private"
    assert uploaded.store_role == "attachments-private"
    assert uploaded.tier_name == "git"
    assert uploaded.wire["visibility"] == "private"
    assert remote_ls_tree(setup["public_remote"]) == []
    priv_files = remote_ls_tree(setup["private_remote"])
    assert f"files/objects/sha256/{uploaded.sha256[:2]}/{uploaded.sha256}" in priv_files


def test_wrong_extension_is_normalized_to_magic_mime(tmp_path: Path) -> None:
    setup = setup_destination_project(tmp_path)
    buf = io.BytesIO()
    Image.new("RGB", (10, 6), color=(200, 30, 30)).save(buf, format="JPEG")
    uploaded = import_task_image(
        setup["origin"],
        provenance(destination="public", candidate_name="photo.png"),
        io.BytesIO(buf.getvalue()),
    )
    assert uploaded.prepared.mime_type == "image/jpeg"
    assert uploaded.name == "photo.jpg"
    pub_files = remote_ls_tree(setup["public_remote"])
    assert (
        f"files/objects/sha256/{uploaded.sha256[:2]}/{uploaded.sha256}.jpg" in pub_files
    )
    confirm_prepared_task_image(uploaded.prepared)


def test_collisions_and_repeated_uploads(tmp_path: Path) -> None:
    setup = setup_destination_project(tmp_path)
    first_bytes = png_bytes(6, 6, color=(10, 20, 30))
    second_bytes = png_bytes(6, 6, color=(40, 50, 60))

    first = import_task_image(
        setup["origin"],
        provenance(destination="public", candidate_name="shot.png"),
        io.BytesIO(first_bytes),
    )
    assert first.name == "shot.png"

    # Different bytes with same candidate name deduplicate to shot-2.png.
    second = import_task_image(
        setup["origin"],
        provenance(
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
        provenance(
            destination="public",
            candidate_name="shot.png",
            existing_attachments=[first.wire, second.wire],
        ),
        io.BytesIO(first_bytes),
    )
    assert repeat.name == "shot.png"
    assert repeat.sha256 == first.sha256
    pub_files = remote_ls_tree(setup["public_remote"])
    assert f"files/objects/sha256/{first.sha256[:2]}/{first.sha256}.png" in pub_files
    assert f"files/objects/sha256/{second.sha256[:2]}/{second.sha256}.png" in pub_files
