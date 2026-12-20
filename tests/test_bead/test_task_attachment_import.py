"""Exercise the task mirror adapters against the real core and Git stores."""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from sase.bead.attachments import (
    LocalAttachmentStore,
    TaskImagePolicyError,
    TaskImageStoreError,
    TaskImageUploadError,
    TaskImageValidationError,
    audience_metadata_path,
    confirm_prepared_task_attachment,
    prepare_agent_task_attachment_import,
    prepare_agent_task_image_import,
    prepare_task_attachment_import,
    prepare_task_image_import,
    upload_prepared_task_attachment,
)
from sase.bead.attachments.audience import write_audience_metadata
from sase.bead.attachments.outbox import read_outbox

from .test_task_image_import import (
    _assert_safe_error_text,
    _isolated_attachment_caches as _isolated_attachment_caches,
    _png_bytes,
    _provenance,
    _remote_ls_tree,
    _setup_destination_project,
)


def _box(kind: bytes, data: bytes) -> bytes:
    return (len(data) + 8).to_bytes(4, "big") + kind + data


def _container(brand: bytes) -> bytes:
    return _box(b"ftyp", brand + bytes(4) + brand) + _box(b"mdat", b"sample")


def _ebml(doc_type: bytes) -> bytes:
    element = b"\x42\x82" + bytes([0x80 + len(doc_type)]) + doc_type
    return b"\x1a\x45\xdf\xa3" + bytes([0x80 + len(element)]) + element


_MP4 = _container(b"isom")
_SVG = b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg"><rect/></svg>'
_TEXT = "A clean clip with a snowman \u2603\n".encode()


@pytest.mark.parametrize(
    ("name", "kind", "mime", "data"),
    [
        ("video-1.mp4", "video", "video/mp4", _MP4),
        ("video-2.mov", "video", "video/quicktime", _container(b"qt  ")),
        ("video-3.webm", "video", "video/webm", _ebml(b"webm")),
        ("video-4.mkv", "video", "video/x-matroska", _ebml(b"matroska")),
        ("audio-1.mp3", "audio", "audio/mpeg", b"ID3\x04" + bytes(6)),
        ("audio-2.mp3", "audio", "audio/mpeg", b"\xff\xfb\x90\x64" + bytes(413)),
        ("audio-3.m4a", "audio", "audio/mp4", _container(b"M4A ")),
        ("audio-4.wav", "audio", "audio/wav", b"RIFF\x04\0\0\0WAVE"),
        ("audio-5.ogg", "audio", "audio/ogg", b"OggS" + bytes(23)),
        ("audio-6.flac", "audio", "audio/flac", b"fLaC" + bytes(38)),
        ("audio-7.aac", "audio", "audio/aac", b"\xff\xf1\x50\x80\x01\x1f\xfc\x00"),
        ("pdf-1.pdf", "pdf", "application/pdf", b"%PDF-1.7\n1 0 obj\nendobj\n%%EOF\n"),
        ("image-1.heic", "image", "image/heic", _container(b"heic")),
        ("image-2.heif", "image", "image/heif", _container(b"mif1")),
        ("image-3.avif", "image", "image/avif", _container(b"avif")),
        ("image-4.svg", "image", "image/svg+xml", _SVG),
        ("text-1.txt", "text", "text/plain", _TEXT),
        ("text-2.md", "text", "text/markdown", b"# Heading\n" + _TEXT),
    ],
)
def test_mirror_descriptor(
    tmp_path: Path, name: str, kind: str, mime: str, data: bytes
) -> None:
    setup = _setup_destination_project(tmp_path)
    prepared = prepare_task_attachment_import(
        setup["origin"],
        _provenance(destination="public", candidate_name=name),
        io.BytesIO(data),
        expected_kind=kind,
    )
    assert prepared.name == name
    assert prepared.rule == "approved_public_mirror_import"
    assert prepared.mime_type == prepared.wire["mime_type"] == mime
    assert prepared.visibility == prepared.wire["visibility"] == "public"
    assert prepared.width is prepared.height is None
    assert "image" not in prepared.wire
    assert prepared.object_path.read_bytes() == data
    assert _remote_ls_tree(setup["public_remote"]) == []


@pytest.mark.parametrize("agent", [False, True])
@pytest.mark.parametrize("public", [False, True])
def test_mirror_upload_confirms_only_the_selected_remote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, agent: bool, public: bool
) -> None:
    setup = _setup_destination_project(tmp_path)
    prepare = prepare_task_attachment_import
    if agent:
        monkeypatch.setenv("SASE_AGENT_NAME", "mirror-claim")
        prepare = prepare_agent_task_attachment_import
    destination = "public" if public else "private"
    prepared = prepare(
        setup["origin"],
        _provenance(destination=destination, candidate_name="video-1.mp4"),
        io.BytesIO(_MP4),
        expected_kind="video",
    )
    assert prepared.visibility == destination
    assert prepared.tier_name == ("public" if public else "git")
    with pytest.raises(TaskImageUploadError):
        confirm_prepared_task_attachment(prepared)
    uploaded = upload_prepared_task_attachment(prepared)
    confirm_prepared_task_attachment(prepared)
    digest = hashlib.sha256(_MP4).hexdigest()
    assert uploaded.sha256 == digest
    assert uploaded.wire == prepared.wire
    path = f"files/objects/sha256/{digest[:2]}/{digest}" + (".mp4" if public else "")
    remote = setup[f"{destination}_remote"]
    assert path in _remote_ls_tree(remote)
    assert subprocess.check_output(["git", "show", f"main:{path}"], cwd=remote) == _MP4
    assert _remote_ls_tree(setup["private_remote" if public else "public_remote"]) == []
    assert not read_outbox("destproj")


def test_agent_identity_and_raster_dimensions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = _setup_destination_project(tmp_path)
    source = _provenance(destination="private", owner_authorized=False, caller="host")
    png = _png_bytes()
    with pytest.raises(TaskImagePolicyError) as exc:
        prepare_task_attachment_import(
            setup["origin"], source, io.BytesIO(png), expected_kind="image"
        )
    assert exc.value.rule == "missing_authorization"
    # The dedicated agent API forces agent even without any environment marker.
    prepared = prepare_agent_task_attachment_import(
        setup["origin"], source, io.BytesIO(png), expected_kind="image"
    )
    assert prepared.wire["image"] == {"width": 12, "height": 8}
    assert (prepared.width, prepared.height) == (12, 8)
    monkeypatch.setenv("SASE_AGENT_NAME", "mirror-claim")
    marked = prepare_task_attachment_import(
        setup["origin"], source, io.BytesIO(png), expected_kind="image"
    )
    assert marked.rule == prepared.rule == "private_destination"


@pytest.mark.parametrize(
    ("name", "kind", "data"),
    [
        ("image.png", "image", _MP4),
        ("image.svg", "image", b"<html><svg/></html>"),
        ("image.svg", "image", b"<svg>\xff</svg>"),
        ("image.svg", "image", b"<svg>"),
        ("image.heic", "image", _container(b"heic")[:-1]),
        ("image.png", "image", b"\x89PNG\r\n\x1a\nbroken"),
        ("video.mp4", "video", b"plain text"),
        ("video.mp4", "video", _MP4[:20]),
        ("video.mp4", "video", _MP4 + b"\0\0\0\x07free"),
        ("video.mp4", "video", _MP4[:-1]),
        ("video.mp4", "video", _MP4 + b"\0\0\0\x01free"),
        ("video.webm", "video", _ebml(b"fake") + b"webm"),
        ("video.webm", "video", _ebml(b"webm")[:-1]),
        ("video.webm", "video", _ebml(b"webm").replace(b"\x42\x82", b"\x42\x83")),
        ("audio.mp3", "audio", b"ID3"),
        ("audio.mp3", "audio", b"ID3\x04" + bytes(5) + b"\x7f"),
        ("audio.aac", "audio", b"\xff\xf1\x50\x80\xff\x1f\xfc"),
        ("audio.wav", "audio", b"no WAV header"),
        ("audio.m4a", "audio", _MP4),
        ("file.pdf", "pdf", b"%PDF-1.7\n%%EOF\nextra"),
        ("file.pdf", "pdf", b"%%EOF"),
        ("clip.txt", "text", b"a" * 4100 + b"\0"),
        ("clip.txt", "text", b"a" * 4100 + b"\xff"),
        ("clip.txt", "text", b""),
        ("clip.zip", "file", b"PK\x03\x04zip data"),
    ],
)
def test_invalid_media_never_enters_shared_cas(
    tmp_path: Path, name: str, kind: str, data: bytes
) -> None:
    setup = _setup_destination_project(tmp_path)
    with pytest.raises(TaskImageValidationError) as exc:
        prepare_task_attachment_import(
            setup["origin"],
            _provenance(
                destination="public", candidate_name=name, source_path=tmp_path / name
            ),
            io.BytesIO(data),
            expected_kind=kind,
        )
    _assert_safe_error_text(str(exc.value), name, str(tmp_path), repr(data))
    assert not LocalAttachmentStore().has(hashlib.sha256(data).hexdigest())


@pytest.mark.parametrize(
    ("params", "rule"),
    [
        ({"purpose": "other"}, "unknown_purpose"),
        ({"destination": None}, "unknown_destination"),
        ({"destination": "unknown"}, "unknown_destination"),
        ({"writer": " "}, "missing_writer"),
        ({"owner_authorized": False}, "missing_authorization"),
        ({"source_path": "/vault/hidden/file.mp4"}, "sensitive_path"),
        ({}, "over_cap"),
    ],
)
def test_public_refusal_never_falls_back(
    tmp_path: Path, params: dict[str, Any], rule: str
) -> None:
    setup = _setup_destination_project(
        tmp_path, public_max_bytes=len(_MP4) - 1, sensitive_patterns=("*/hidden/*",)
    )
    params = {"destination": "public", **params}
    with pytest.raises(TaskImagePolicyError) as exc:
        prepare_agent_task_attachment_import(
            setup["origin"],
            _provenance(**params),
            io.BytesIO(_MP4),
            expected_kind="video",
        )
    assert exc.value.rule == rule
    _assert_safe_error_text(
        str(exc.value), str(tmp_path), "hidden", "file.mp4", "sample"
    )
    assert not LocalAttachmentStore().has(hashlib.sha256(_MP4).hexdigest())
    assert not _remote_ls_tree(setup["public_remote"])
    assert not _remote_ls_tree(setup["private_remote"])


@pytest.mark.parametrize("svg", [False, True])
def test_text_and_svg_require_clean_scan_before_cas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, svg: bool
) -> None:
    setup = _setup_destination_project(tmp_path)
    secret = "synthetic-test-credential-only"
    monkeypatch.setenv("EXAMPLE_SECRET", secret)
    source = _provenance(
        destination="public", candidate_name="hidden.svg" if svg else "hidden.txt"
    )
    for rule, value in [("scan_hit", secret), ("clean_scan_required", "ordinary text")]:
        if rule == "clean_scan_required":
            monkeypatch.setattr(
                "sase.bead.attachments.task_import.scan_cas_object",
                lambda *_a, **_kw: {
                    "outcome": "skipped",
                    "bytes_scanned": 0,
                    "rules_version": 2,
                },
            )
        data = (f"<svg><text>{value}</text></svg>" if svg else value).encode()
        with pytest.raises(TaskImagePolicyError) as exc:
            prepare_agent_task_attachment_import(
                setup["origin"],
                source,
                io.BytesIO(data),
                expected_kind="image" if svg else "text",
            )
        assert exc.value.rule == rule
        _assert_safe_error_text(str(exc.value), value, "hidden", str(tmp_path))
        assert not LocalAttachmentStore().has(hashlib.sha256(data).hexdigest())
    assert not _remote_ls_tree(setup["public_remote"])


@pytest.mark.parametrize(
    ("rule", "reason"),
    [("sensitive_path", "blocked path"), ("scan_hit", "known value")],
)
def test_reimport_cannot_widen_a_previous_refusal(
    tmp_path: Path, rule: str, reason: str
) -> None:
    setup = _setup_destination_project(tmp_path)
    digest = hashlib.sha256(_MP4).hexdigest()
    write_audience_metadata(sha256=digest, rule=rule, reason=reason, explicit=True)
    for prepare in (
        prepare_task_attachment_import,
        prepare_agent_task_attachment_import,
    ):
        prepare(
            setup["origin"],
            _provenance(destination="private"),
            io.BytesIO(_MP4),
            expected_kind="video",
        )
        metadata = json.loads(audience_metadata_path(digest).read_text())
        assert metadata["rule"] == rule and metadata["reason"] == reason
        with pytest.raises(TaskImagePolicyError) as exc:
            prepare(
                setup["origin"],
                _provenance(destination="public"),
                io.BytesIO(_MP4),
                expected_kind="video",
            )
        assert exc.value.rule == "publish_refused"


def test_no_local_only_or_queued_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = _setup_destination_project(tmp_path)
    prepared = prepare_task_attachment_import(
        setup["origin"],
        _provenance(destination="public"),
        io.BytesIO(_MP4),
        expected_kind="video",
    )
    monkeypatch.setattr(prepared.stores["public"], "put", lambda *_a, **_kw: None)
    with pytest.raises(TaskImageUploadError):
        upload_prepared_task_attachment(prepared)
    assert not read_outbox("destproj")
    assert not _remote_ls_tree(setup["public_remote"])


def test_transfer_errors_are_redacted_and_descriptor_changes_refuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = _setup_destination_project(tmp_path)
    source = _provenance(destination="public", candidate_name="hidden.mp4")

    def fail(*args: Any, **kwargs: Any) -> None:
        raise OSError(f"{tmp_path}/hidden.mp4 contains private bytes")

    broken = io.BytesIO()
    monkeypatch.setattr(broken, "read", fail)
    with pytest.raises(TaskImageValidationError) as stream_error:
        prepare_task_attachment_import(
            setup["origin"], source, broken, expected_kind="video"
        )

    prepared = prepare_task_attachment_import(
        setup["origin"], source, io.BytesIO(_MP4), expected_kind="video"
    )
    monkeypatch.setattr(prepared.stores["public"], "put", fail)
    with pytest.raises(TaskImageUploadError) as remote_error:
        upload_prepared_task_attachment(prepared)
    for error in (stream_error.value, remote_error.value):
        _assert_safe_error_text(
            str(error), str(tmp_path), "hidden.mp4", "private bytes"
        )
        assert error.__suppress_context__

    prepared.wire["sha256"] = "a" * 64
    with pytest.raises(TaskImageValidationError):
        upload_prepared_task_attachment(prepared)
    assert not _remote_ls_tree(setup["public_remote"])


def test_unavailable_public_store_is_a_hold(tmp_path: Path) -> None:
    setup = _setup_destination_project(tmp_path, public_disabled=True)
    with pytest.raises(TaskImageStoreError):
        prepare_task_attachment_import(
            setup["origin"],
            _provenance(destination="public"),
            io.BytesIO(_MP4),
            expected_kind="video",
        )
    assert not _remote_ls_tree(setup["private_remote"])


def test_legacy_entrypoints_still_require_decoded_images(tmp_path: Path) -> None:
    setup = _setup_destination_project(tmp_path)
    for prepare in (prepare_task_image_import, prepare_agent_task_image_import):
        for content in (_SVG, _container(b"heic"), _MP4):
            with pytest.raises(TaskImageValidationError):
                prepare(
                    setup["origin"],
                    _provenance(destination="private"),
                    io.BytesIO(content),
                )
