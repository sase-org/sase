"""Opening one attachment record: which local copies count, and what errors say."""

from __future__ import annotations

from pathlib import Path

import pytest

import sase.bead.attachment_presentation as presentation
from sase.bead.attachment_resolve import open_attachment
from sase.bead.attachments.fetch import _current, _FetchContext
from sase.bead.attachments.outbox import OutboxEntry
from sase.bead.model import BeadNoteAttachment
from tests._bead_attachment_fixtures import attachment, store_locally

DATA = b"attachment bytes"


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "sase-home"))


def _in_state(monkeypatch: pytest.MonkeyPatch, state: str) -> list[dict[str, object]]:
    calls: list[dict[str, object]] = []

    def availability(_sha256: str, **kwargs: object) -> str:
        calls.append(kwargs)
        return state

    monkeypatch.setattr(presentation, "attachment_availability", availability)
    return calls


def _open(record: BeadNoteAttachment) -> Path:
    return open_attachment("demo-1", record.name, {record.name: record})


@pytest.mark.parametrize(
    "state", ["cached", "pending_upload", "local_only", "origin_only", "blocked"]
)
def test_verified_local_bytes_open_in_every_local_state(
    state: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _in_state(monkeypatch, state)
    store_locally(DATA)

    view = _open(attachment("trace.zip", DATA))

    assert view.name == "trace.zip"
    assert view.read_bytes() == DATA


@pytest.mark.parametrize(
    ("state", "badge"),
    [
        ("pending_upload", "⇡ pending upload"),
        ("blocked", "⛔ blocked by secret scanning"),
    ],
)
def test_a_queued_upload_without_its_bytes_is_refused(
    state: str, badge: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _in_state(monkeypatch, state)

    with pytest.raises(FileNotFoundError, match=badge):
        _open(attachment("trace.zip", DATA))


@pytest.mark.parametrize(
    ("state", "badge"),
    [
        ("purged", "(purged)"),
        ("corrupt", "‼ digest mismatch"),
        ("unavailable", "✕ unavailable offline"),
    ],
)
def test_unusable_bytes_are_refused_even_when_present(
    state: str, badge: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _in_state(monkeypatch, state)
    store_locally(DATA)

    with pytest.raises(FileNotFoundError) as error:
        _open(attachment("trace.zip", DATA))

    assert str(error.value) == f"attachment trace.zip is {badge} on demo-1"


def test_visibility_reaches_the_availability_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _in_state(monkeypatch, "cached")
    store_locally(DATA)

    _open(attachment("trace.zip", DATA, visibility="public"))

    assert [call["visibility"] for call in calls] == ["public"]


def test_an_unknown_name_is_a_key_error() -> None:
    with pytest.raises(KeyError, match="attachment not found: other.zip on demo-1"):
        open_attachment("demo-1", "other.zip", {})


class _DenyingStore:
    name = "git"

    def has(self, _sha256: str) -> bool:
        return True

    def has_tombstone(self, _sha256: str) -> bool:
        return False

    def describe(self) -> str:
        return "acme/demo--attachments"

    def get(self, *_args: object, **_kwargs: object) -> None:
        raise RuntimeError("HTTP 403")


def test_a_denied_fetch_names_the_store() -> None:
    token = _current.set(_FetchContext(mode="force", store=_DenyingStore()))
    try:
        with pytest.raises(FileNotFoundError, match="acme/demo--attachments"):
            _open(attachment("trace.zip", DATA))
    finally:
        _current.reset(token)


def test_a_pending_upload_names_the_machine_that_has_it() -> None:
    record = attachment("trace.zip", DATA)
    entry = OutboxEntry(
        digest=record.sha256, size_bytes=record.size_bytes, origin="laptop"
    )
    token = _current.set(_FetchContext(mode="force", outbox={record.sha256: entry}))
    try:
        with pytest.raises(FileNotFoundError, match=r"pending upload \(laptop\)"):
            _open(record)
    finally:
        _current.reset(token)
