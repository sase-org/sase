"""What the custom-gate loader hands the copy panel, including bad previews."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest

from sase.ace.tui.actions.agents import _notification_custom_gate as loader
from sase.ace.tui.modals.custom_gate_modal import CustomGateModal
from sase.core.question_copy_facade import QuestionCopyItem
from sase.notification_gates.durability import request_sha256
from sase.notification_gates.service import create_gate
from sase.notifications.models import Notification
from sase.notifications.store import load_notifications

from ._gate_copy_helpers import MAC_GATE_COMMAND, MAC_GATE_NOTES
from ._notification_custom_gate_helpers import _spec, gate_home_fixture


def _notification(
    notes: tuple[str, ...] = MAC_GATE_NOTES, **presentation_fields: object
) -> Notification:
    spec = _spec()
    presentation = cast(dict[str, object], spec["presentation"])
    spec["presentation"] = {
        **presentation,
        "notes": list(notes),
        **presentation_fields,
    }
    create_gate(spec)
    return load_notifications()[0]


def _break_detector(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_args: object) -> object:
        raise RuntimeError("detector failed")

    monkeypatch.setattr(
        "sase.core.question_copy_facade.detect_question_copy_candidates", broken
    )


def test_loader_finds_values_in_notes_and_allows_a_whole_preview(
    gate_home: Path,
) -> None:
    del gate_home
    data = loader._load_custom_gate_modal_data(_notification())

    assert data.notes == MAC_GATE_NOTES
    assert [item.text for item in data.copy_candidates][2] == MAC_GATE_COMMAND
    assert len(data.copy_candidates) == 5
    assert data.preview_text == "# Guarded work\n\nReview before proceeding.\n"
    assert data.preview_copy_blocked is None


def test_loader_lists_declared_snippets_once_and_finds_the_rest(
    gate_home: Path,
) -> None:
    del gate_home
    data = loader._load_custom_gate_modal_data(
        _notification(
            copy=[
                {"label": "Start the agent", "text": MAC_GATE_COMMAND},
                "not in the notes",
            ]
        )
    )

    assert data.copy_snippets == (
        QuestionCopyItem(MAC_GATE_COMMAND, "Start the agent"),
        QuestionCopyItem("not in the notes"),
    )
    assert data.copy_unavailable == 0
    assert [item.text for item in data.copy_candidates] == [
        "claude auth status",
        "claude auth login",
        "sase tui",
        "sase agent list -a",
    ]
    assert data.password_warning is False


@pytest.mark.parametrize(
    ("stored", "snippets", "unavailable"),
    [
        ([{"text": "good"}, {"text": 7}, {"label": "x"}], ("good",), 2),
        ("not a list", (), 1),
        ({"text": "x"}, (), 1),
    ],
)
def test_malformed_stored_snippets_never_stop_the_gate_from_loading(
    gate_home: Path, stored: object, snippets: tuple[str, ...], unavailable: int
) -> None:
    del gate_home
    notification = _notification(copy=["good"])
    request = Path(notification.action_data["request_path"])
    envelope = json.loads(request.read_text(encoding="utf-8"))
    envelope["presentation"]["copy"] = stored
    envelope["hashes"]["request"] = request_sha256(envelope)
    request.write_text(json.dumps(envelope), encoding="utf-8")

    data = loader._load_custom_gate_modal_data(notification)

    assert tuple(item.text for item in data.copy_snippets) == snippets
    assert data.copy_unavailable == unavailable
    assert len(data.copy_candidates) == 5


def test_snippet_reader_failure_still_loads_the_gate(
    gate_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del gate_home
    notification = _notification(copy=["good"])

    def broken(_envelope: object) -> object:
        raise RuntimeError("reader failed")

    monkeypatch.setattr("sase.notification_gates.gate_copy.declared_gate_copy", broken)
    data = loader._load_custom_gate_modal_data(notification)

    assert data.copy_snippets == ()
    assert data.copy_unavailable == 0
    assert len(data.copy_candidates) == 5


@pytest.mark.parametrize(
    "item",
    [
        {"text": "Enter your sudo password here"},
        {"text": "hunter2", "label": "Paste the root password"},
    ],
    ids=["text", "label"],
)
def test_password_warning_reads_snippet_text_and_labels(
    gate_home: Path, item: dict[str, str]
) -> None:
    del gate_home
    data = loader._load_custom_gate_modal_data(_notification(copy=[item]))
    assert data.password_warning is True


async def test_detector_failure_still_opens_the_gate(
    gate_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del gate_home
    notification = _notification()
    _break_detector(monkeypatch)
    pushed: list[CustomGateModal] = []
    notices: list[object] = []

    class _App:
        _custom_gate_open_tasks: Any

        def push_screen(self, screen: CustomGateModal, _callback: Any) -> None:
            pushed.append(screen)

        def notify(self, *args: object, **_kwargs: object) -> None:
            notices.append(args)

    app = _App()
    assert loader.handle_custom_gate(app, notification) is True
    [task] = app._custom_gate_open_tasks
    await task

    assert notices == []
    [modal] = pushed
    assert modal._data.copy_candidates == ()
    assert modal._data.notes == MAC_GATE_NOTES
    # Check marks follow this gate's bundle, not the modal instance.
    assert modal._copy_bundle_key == notification.action_data["bundle_path"]


def _whole(path: Path) -> None:
    # Exactly the limit is still the whole file, multi-byte text included.
    path.write_bytes(b"a" * (loader._MAX_PREVIEW_BYTES - 2) + "é".encode())


def _cut(path: Path) -> None:
    path.write_bytes(b"a" * (loader._MAX_PREVIEW_BYTES + 1))


def _invalid(path: Path) -> None:
    path.write_bytes(b"good \xff bad\n")


def _unreadable(path: Path) -> None:
    path.mkdir()


@pytest.mark.parametrize(
    ("write", "blocked", "shown"),
    [
        (_whole, None, "aé"),
        (_cut, loader._PREVIEW_CUT, "[Preview truncated]"),
        (_invalid, loader._PREVIEW_NOT_UTF8, "good \ufffd bad"),
        (_unreadable, loader._PREVIEW_UNREADABLE, "[Preview unavailable:"),
    ],
)
def test_preview_reader_reports_whether_the_text_is_the_whole_file(
    tmp_path: Path,
    write: Callable[[Path], None],
    blocked: str | None,
    shown: str,
) -> None:
    path = tmp_path / "preview.md"
    write(path)

    preview = loader._read_text_preview(path)

    assert preview is not None
    assert preview.copy_blocked == blocked
    assert shown in preview.text


def test_preview_reader_keeps_line_endings_exact(tmp_path: Path) -> None:
    path = tmp_path / "preview.txt"
    path.write_bytes(b"one\r\ntwo\n\n")
    preview = loader._read_text_preview(path)
    assert preview is not None
    assert preview.text == "one\r\ntwo\n\n"
    assert loader._read_text_preview(tmp_path / "image.png") is None
