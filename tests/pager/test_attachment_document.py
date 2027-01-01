"""Text or card: how the pager shows an attachment that is not media."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import sase.pager._attachment_document as attachment_document_module
from sase.pager._attachment_document import attachment_document
from sase.pager._resolve_artifact_refs import _resolve_attachment_artifact_link
from sase.pager.document import PagerDocument

REF = "attachment:demo-1/file"


def _from_hint(path: Path) -> PagerDocument:
    return attachment_document(REF, path, link_context=None)[0]


def _from_pager_link(path: Path) -> PagerDocument:
    result = SimpleNamespace(
        canonical_reference=REF,
        file=None,
        resolution=SimpleNamespace(resolved_path=path),
        parsed=SimpleNamespace(fragment=None),
    )
    target = _resolve_attachment_artifact_link(result, link_context=None).target  # type: ignore[arg-type]
    assert target is not None and target.document is not None
    assert target.edit_path == path
    return target.document


@pytest.fixture(params=[_from_hint, _from_pager_link])
def open_document(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "sase.artifact_cli.references.resolved_file_path",
        lambda result: result.resolution.resolved_path,
    )
    return request.param


def _body(document: PagerDocument) -> str:
    (section,) = document.sections
    return section._body_text.plain


def test_extensionless_text_opens_sanitized_and_uncut(
    tmp_path: Path, open_document
) -> None:
    path = tmp_path / "build-log"
    long_line = "x" * 500
    path.write_bytes(f"\x1b[31mred\x07\u202e\n{long_line}\n".encode())

    document = open_document(path)

    assert _body(document) == f"[31mred\n{long_line}\n"
    assert document.title == "demo-1/file"


def test_text_over_five_mebibytes_still_opens(tmp_path: Path, open_document) -> None:
    path = tmp_path / "big"
    line = "é" * 99 + "\n"
    count = 6 * 1024 * 1024 // len(line.encode())
    path.write_text(line * count, encoding="utf-8")

    assert _body(open_document(path)) == line * count


@pytest.mark.parametrize("data", [b"text\x00more", b"text \xff\xfe", b"cut \xc3"])
def test_binary_with_a_text_suffix_opens_a_card(
    data: bytes, tmp_path: Path, open_document
) -> None:
    path = tmp_path / "notes.txt"
    path.write_bytes(data)

    body = _body(open_document(path))

    assert "mime_type: text/plain" in body
    assert f"path: {path}" in body


def test_a_card_prefers_the_recorded_type(tmp_path: Path) -> None:
    path = tmp_path / "capture"
    path.write_bytes(b"\x00\x01")

    document, is_text = attachment_document(
        REF, path, link_context=None, mime_type="image/heic"
    )

    assert not is_text
    assert "mime_type: image/heic" in _body(document)


def test_a_binary_is_given_up_on_at_its_first_bad_chunk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(attachment_document_module, "_CHUNK_BYTES", 4)
    reads: list[int] = []

    class _Handle:
        def __enter__(self) -> _Handle:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def read(self, size: int) -> bytes:
            reads.append(size)
            return b"\x00" * size

    path = SimpleNamespace(open=lambda _mode: _Handle())

    assert attachment_document_module._attachment_text(path) is None  # type: ignore[arg-type]
    assert reads == [4]
