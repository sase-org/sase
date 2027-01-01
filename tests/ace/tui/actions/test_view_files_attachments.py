"""Opening a bead's attachments through the view-file hint flow."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

import sase.ace.tui.actions.hints._view_attachments as view_attachments
import sase.bead.attachment_presentation as presentation
import sase.bead.attachment_resolve as attachment_resolve
from sase.ace.tui.actions.hints._link_context_capture import CapturedLinkContext
from sase.ace.tui.graphics import ArtifactFileViewerResult, ArtifactFileViewSpec
from sase.ace.tui.models.agent_associated_plan import _plan_free_bead_summary
from sase.ace.tui.widgets.prompt_panel._agent_display_header import build_header_text
from sase.ace.tui.widgets.prompt_panel._agent_display_state import (
    DetailHeaderSummary,
    HeaderHintState,
)
from sase.bead.model import BeadNoteAttachment
from sase.bead.operation_context import BeadOperationRoutingError
from tests._bead_attachment_fixtures import attachment, store_locally
from tests.ace.tui._bead_section_fixtures import bob_issue, install_bob_task_type
from tests.ace.tui.widgets._agent_display_helpers import make_agent

from ._view_files_helpers import _make_app, _ViewApp

PNG = b"\x89PNG\r\n\x1a\n"
type Roster = dict[str, BeadNoteAttachment]


class _Beads:
    """Fake bead reads over real local objects."""

    def __init__(self) -> None:
        self.rosters: dict[str, Roster] = {}
        self.reads: list[tuple[str, str | None]] = []
        self.threads: list[int] = []
        self.errors: dict[str | None, Exception] = {}
        self.before_read: Callable[[], None] = lambda: None

    def add(self, name: str, data: bytes, mime_type: str | None = None) -> str:
        store_locally(data)
        record = attachment(name, data, mime_type=mime_type)
        self.rosters.setdefault("demo-1", {})[name] = record
        return f"attachment:demo-1/{name}"

    def read(
        self, bead_id: str, *, project_key: str | None = None
    ) -> tuple[None, Roster]:
        self.before_read()
        self.reads.append((bead_id, project_key))
        self.threads.append(threading.get_ident())
        if error := self.errors.get(project_key):
            raise error
        return None, self.rosters[bead_id]


@pytest.fixture
def beads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Beads:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "sase-home"))
    fake = _Beads()
    monkeypatch.setattr(attachment_resolve, "attachment_roster", fake.read)
    monkeypatch.setattr(
        presentation, "attachment_availability", lambda _sha, **_kwargs: "cached"
    )
    return fake


@pytest.fixture
def viewed(monkeypatch: pytest.MonkeyPatch) -> list[list[ArtifactFileViewSpec]]:
    calls: list[list[ArtifactFileViewSpec]] = []

    def view(specs: list[ArtifactFileViewSpec]) -> ArtifactFileViewerResult:
        calls.append(list(specs))
        return ArtifactFileViewerResult(True)

    monkeypatch.setattr("sase.ace.tui.graphics.view_artifact_files", view)
    return calls


def _app(*targets: str) -> _ViewApp:
    app = _make_app(*targets)
    app._view_files_with_pager_screen = MagicMock()  # type: ignore[method-assign]
    return app


def _sections(app: _ViewApp) -> list[str]:
    (document,) = app._view_files_with_pager_screen.call_args.args  # type: ignore[attr-defined]
    return [section.identity for section in document.sections]


def _shown(specs: list[ArtifactFileViewSpec]) -> list[tuple[str, str | None]]:
    return [(Path(spec.path).name, spec.kind) for spec in specs]


async def test_a_mixed_range_opens_in_order_with_one_bead_read(
    beads: _Beads, tmp_path: Path
) -> None:
    plain = tmp_path / "notes.txt"
    plain.write_text("plain", encoding="utf-8")
    log = beads.add("build-log", b"log text")
    archive = beads.add("trace.zip", b"PK\x00")
    app = _app(log, str(plain), archive)

    await app._process_view_input("1-3")

    assert _sections(app) == [log, f"file:{plain}", archive]
    assert beads.reads == [("demo-1", None)]
    assert beads.threads != [threading.get_ident()]
    app.notify.assert_not_called()


async def test_a_large_binary_never_reaches_the_plain_text_reader(
    beads: _Beads, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = beads.add("trace.zip", b"PK\x00")
    read: list[object] = []
    original = Path.read_text
    monkeypatch.setattr(
        Path, "read_text", lambda self, **kw: read.append(self) or original(self, **kw)
    )
    app = _app(archive)

    await app._process_view_input("1")

    assert _sections(app) == [archive]
    assert not [path for path in read if Path(str(path)).name == "trace.zip"]


async def test_one_bad_pick_does_not_stop_the_others(beads: _Beads) -> None:
    good = beads.add("a.txt", b"fine")
    app = _app("attachment:demo-1/gone.txt", good)

    await app._process_view_input("1 2")

    assert _sections(app) == [good]
    app.notify.assert_called_once_with(
        "attachment not found: gone.txt on demo-1", severity="warning"
    )
    # The bead was found, so its missing file is not looked for elsewhere.
    assert beads.reads == [("demo-1", None)]


async def test_binaries_are_left_out_beside_media(
    beads: _Beads, viewed: list[list[ArtifactFileViewSpec]]
) -> None:
    app = _app(
        beads.add("shot.png", PNG),
        beads.add("trace.zip", b"PK\x00"),
        beads.add("build-log", b"text"),
    )

    await app._process_view_input("1-3")

    assert [_shown(specs) for specs in viewed] == [
        [("shot.png", "image"), ("build-log", "file")]
    ]
    app.notify.assert_called_once_with(
        "Not shown alongside media: trace.zip", severity="warning"
    )


@pytest.mark.parametrize(
    ("name", "mime_type", "kind"),
    [
        ("report.pdf", None, "pdf"),
        ("clip.mp4", None, "video"),
        ("capture", "image/png", "image"),
        ("report", "application/pdf", "pdf"),
    ],
)
async def test_media_reaches_the_viewer_with_its_kind(
    name: str,
    mime_type: str | None,
    kind: str,
    beads: _Beads,
    viewed: list[list[ArtifactFileViewSpec]],
) -> None:
    app = _app(beads.add(name, b"media bytes", mime_type))

    await app._process_view_input("1")

    ((spec,),) = viewed
    assert (Path(spec.path).name, spec.kind) == (name, kind)
    # The link's target is named by digest, which is why the kind has to travel.
    assert Path(spec.path).resolve().suffix == ""


async def test_an_ordinary_pdf_hint_opens_in_the_viewer(
    tmp_path: Path, viewed: list[list[ArtifactFileViewSpec]]
) -> None:
    pdf = tmp_path / "report.pdf"
    pdf.write_bytes(b"%PDF-1.7")

    await _app(str(pdf))._process_view_input("1")

    assert viewed == [[ArtifactFileViewSpec(str(pdf), kind="pdf")]]


def _in_project(app: _ViewApp, key: str) -> None:
    captured = CapturedLinkContext(
        source="agent", project_file=f"/projects/{key}/{key}.sase"
    )
    app._capture_view_link_context = lambda: captured  # type: ignore[method-assign]


@pytest.mark.parametrize(
    "error",
    [BeadOperationRoutingError("unknown project"), KeyError("Issue not found")],
)
async def test_the_bead_is_looked_up_elsewhere_when_the_project_lacks_it(
    error: Exception, beads: _Beads
) -> None:
    ref = beads.add("a.txt", b"fine")
    beads.errors["acme"] = error
    app = _app(ref)
    _in_project(app, "acme")

    await app._process_view_input("1")

    assert beads.reads == [("demo-1", "acme"), ("demo-1", None)]
    assert _sections(app) == [ref]


async def test_the_agents_project_is_enough_when_it_has_the_bead(
    beads: _Beads,
) -> None:
    beads.add("a.txt", b"fine")
    app = _app("attachment:demo-1/gone.txt")
    _in_project(app, "acme")

    await app._process_view_input("1")

    assert beads.reads == [("demo-1", "acme")]


@pytest.mark.parametrize("suffix", ["@", "%"])
async def test_editor_and_copy_get_the_named_path_without_a_preview(
    suffix: str, beads: _Beads, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app(beads.add("trace.zip", b"PK\x00"))
    app._open_files_in_editor = MagicMock()  # type: ignore[method-assign]
    app._copy_files_to_clipboard = MagicMock()  # type: ignore[method-assign]
    monkeypatch.setattr(
        "sase.pager._attachment_document.attachment_document",
        lambda *_args, **_kwargs: pytest.fail("no preview is needed"),
    )

    await app._process_view_input(f"1{suffix}")

    if suffix == "@":
        (path,) = app._open_files_in_editor.call_args.args[0].files
    else:
        ((path,),) = app._copy_files_to_clipboard.call_args.args
    assert Path(path).name == "trace.zip"
    assert Path(path).read_bytes() == b"PK\x00"
    app.notify.assert_not_called()


@pytest.mark.parametrize("slow", [True, False])
async def test_only_a_slow_fetch_is_announced(
    slow: bool, beads: _Beads, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(view_attachments, "_SLOW_FETCH_SECONDS", 0.01 if slow else 30)
    announced = threading.Event()
    app = _app(beads.add("a.txt", b"fine"))
    app.notify.side_effect = lambda *_args, **_kwargs: announced.set()
    if slow:
        beads.before_read = lambda: announced.wait(timeout=10)
    timers: list[asyncio.TimerHandle] = []
    loop = asyncio.get_running_loop()
    call_later = loop.call_later

    def record(delay: float, *args: Any, **kwargs: Any) -> asyncio.TimerHandle:
        handle = call_later(delay, *args, **kwargs)
        if delay == view_attachments._SLOW_FETCH_SECONDS:
            timers.append(handle)
        return handle

    monkeypatch.setattr(loop, "call_later", record)

    await app._process_view_input("1")

    calls = [call.args for call in app.notify.call_args_list]
    assert calls == ([("Fetching attachment…",)] if slow else [])
    assert [timer.cancelled() for timer in timers] == [True]


async def test_the_number_beside_a_name_opens_only_that_file(
    beads: _Beads,
    viewed: list[list[ArtifactFileViewSpec]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_bob_task_type(monkeypatch)
    beads.add("other.png", PNG + b"other")
    beads.add("image-1.png", PNG)
    issue = bob_issue(fields={"bob_task": "Title\n\nNotes:\n- image-1.png"})
    beads.rosters[issue.id] = beads.rosters["demo-1"]
    summary = replace(
        _plan_free_bead_summary(issue),
        attachments=tuple(beads.rosters["demo-1"].values()),
    )
    state = HeaderHintState(
        hint_counter=1, hint_mappings={}, workspace_dir=None, tool_call_reports={}
    )
    header, _ = build_header_text(
        make_agent(agent_name="worker"),
        summary=DetailHeaderSummary(phase_bead=summary),
        hint_state=state,
    )
    assert "- [1] image-1.png" in header.plain
    assert "[1] 🔒 image-1.png" in header.plain
    app = _ViewApp(state.hint_mappings)

    await app._process_view_input("1")

    assert [_shown(specs) for specs in viewed] == [[("image-1.png", "image")]]
