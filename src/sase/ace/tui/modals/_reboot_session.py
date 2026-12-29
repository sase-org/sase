"""Thread boundary between the reboot engine and the Textual screen."""

from __future__ import annotations

import logging
import signal
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from queue import Empty, SimpleQueue
from threading import Event, Thread
from typing import TYPE_CHECKING

from sase.reboot.helper import RebootHelperError
from sase.reboot.operation import run_reboot
from sase.reboot.operation_models import (
    Choice,
    Outcome,
    Question,
    RebootResult,
    Stage,
    Step,
)
from sase.reboot.preview_models import RebootPreview

from ..util.external_tool import suspend_for_external_tool

if TYPE_CHECKING:
    from textual.app import App

_log = logging.getLogger(__name__)


@dataclass
class PendingQuestion:
    question: Question
    answers: SimpleQueue[Choice] = field(default_factory=SimpleQueue)


@dataclass
class TerminalHandoff:
    """Only the UI thread can suspend Textual and install a signal handler."""

    ready: Event = field(default_factory=Event)
    released: Event = field(default_factory=Event)
    restored: Event = field(default_factory=Event)
    failed: bool = False

    def suspend(self, app: App[object], cancel: Callable[[], None]) -> None:
        try:
            previous = signal.signal(signal.SIGINT, lambda *_: cancel())
            try:
                with suspend_for_external_tool(
                    app,
                    action="reboot",
                    tool_kind="sudo",
                    status_message="Authenticating for reboot… Ctrl-C cancels.",
                ):
                    self.ready.set()
                    # Stay suspended until sudo has stopped reading. A Python
                    # interrupt must not unwind Textual's suspend context.
                    while not self.released.is_set():
                        try:
                            self.released.wait()
                        except KeyboardInterrupt:
                            cancel()
            finally:
                signal.signal(signal.SIGINT, previous)
        except KeyboardInterrupt:
            cancel()
        except Exception:
            _log.warning("Cannot hand the terminal to sudo", exc_info=True)
            self.failed = True
        finally:
            self.ready.set()
            self.restored.set()


type Update = Step | PendingQuestion | None | TerminalHandoff | RebootResult


class RebootSession:
    """RebootUI for one confirmed preview. Only questions and sudo need a reply."""

    interactive = True

    def __init__(self, post: Callable[[Update], bool]) -> None:
        self._post = post
        self._cancel = Event()
        self._ordered = Event()
        self.thread: Thread | None = None

    def start(self, preview: RebootPreview, wait_seconds: float) -> None:
        self.thread = Thread(
            target=self._run,
            args=(preview, wait_seconds),
            name="tui-reboot",
            daemon=True,
        )
        self.thread.start()

    def _run(self, preview: RebootPreview, wait_seconds: float) -> None:
        try:
            result = run_reboot(self, agreed_preview=preview, wait_seconds=wait_seconds)
        except Exception:
            _log.exception("Cannot run the reboot operation")
            result = RebootResult(
                Outcome.FAILED, "Cannot run the reboot. Check sase reboot status."
            )
        self._post(result)

    def show(self, preview: RebootPreview) -> None:
        raise RuntimeError("The preview was already shown")

    def confirm(self, preview: RebootPreview) -> bool:
        return False

    def cancel(self) -> None:
        if not self._ordered.is_set():
            self._cancel.set()

    def canceled(self) -> bool:
        return self._cancel.is_set()

    def progress(self, step: Step) -> None:
        if step.stage is Stage.REBOOTING:
            self._ordered.set()
        if not self._post(step):
            self.cancel()

    def choose(self, question: Question, ended: Callable[[], bool]) -> Choice:
        pending = PendingQuestion(question)
        if not self._post(pending):
            return Choice.CANCEL
        try:
            while not self.canceled() and not ended():
                try:
                    return pending.answers.get(timeout=0.1)
                except Empty:
                    pass
            return Choice.CANCEL
        finally:
            self._post(None)

    @contextmanager
    def authentication(self) -> Iterator[None]:
        handoff = TerminalHandoff()
        error = "Cannot give sudo control of this terminal."
        if not self._post(handoff):
            raise RebootHelperError(error)
        try:
            while not handoff.ready.wait(0.1):
                if self.canceled():
                    raise RebootHelperError(error)
            if handoff.failed or self.canceled():
                raise RebootHelperError(error)
            yield
        finally:
            # No UI calls while the main thread waits inside suspend().
            handoff.released.set()
        handoff.restored.wait()
        if handoff.failed:
            raise RebootHelperError(error)
