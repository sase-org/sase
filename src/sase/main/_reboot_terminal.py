"""Terminal UI for driving :func:`sase.reboot.operation.run_reboot`."""

from __future__ import annotations

import copy
import math
import os
import select
import signal
import sys
import termios
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from enum import Enum
from typing import Any, TextIO

from rich.console import Console

from sase.reboot.operation_models import (
    Choice,
    Outcome,
    Question,
    RebootResult,
    Stage,
    Step,
    Topic,
)
from sase.reboot.preview import preview_lines
from sase.reboot.preview_models import PreviewRow, RebootPreview
from sase.reboot.status import diagnostic

_EXIT_OK = 0
_EXIT_FAILED = 1
_EXIT_PARTIAL_RECOVERY = 3
_EXIT_CANCELED = 130

_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_PROMPT_POLL_SECONDS = 0.05
_ESCAPE_SEQ_TIMEOUT = 0.05
_ESCAPE_DRAIN_TIMEOUT = 0.01
_WAIT_REPEAT_SECONDS = 30.0

_GROUP_LABELS = {
    "pause": "working",
    "finish_first": "finishing",
    "keep_place": "waiting",
    "hand_over": "command handover",
    "approval": "approval",
    "unchanged": "unchanged",
    "stay_stopped": "stays stopped",
    "needs_user": "needs you afterwards",
    "unsaved": "not saved",
}


class _PromptAbort(Enum):
    EOF = "eof"
    CANCELED = "canceled"
    ENDED = "ended"


def exit_code_for_result(result: RebootResult) -> int:
    """Return a distinct exit code for success, failure, cancel, and partial recovery."""
    if result.outcome is Outcome.RESTARTED:
        return _EXIT_OK
    if not result.settled:
        return _EXIT_PARTIAL_RECOVERY
    if result.outcome in {Outcome.DECLINED, Outcome.CANCELED}:
        return _EXIT_CANCELED
    return _EXIT_FAILED


def render_preview(preview: RebootPreview, console: Console | None = None) -> None:
    """Render a read-only restart preview with plain reasons and clear counts."""
    out = console or Console(markup=False, highlight=False, soft_wrap=True)
    in_problems = False
    for index, line in enumerate(preview_lines(preview)):
        if index == 0:
            out.print(line, style="bold")
            continue
        if line == "Cannot restart":
            in_problems = True
            out.print(line, style="bold red")
            continue
        if in_problems:
            out.print(line, style="red")
            continue
        if line.startswith("Needs you afterwards"):
            out.print(line, style="bold yellow")
        elif line.startswith(("Stays stopped", "Unchanged")):
            out.print(line, style="bold")
        elif line.startswith(
            (
                "Automatic recovery is off",
                "The list of local work is incomplete.",
            )
        ):
            out.print(line, style="yellow")
        else:
            out.print(line)


class TerminalRebootUI:
    """Drive :func:`sase.reboot.operation.run_reboot` from the controlling terminal.

    Reads confirmations, questions, and ``Esc``/``Ctrl-C`` cancellations solely
    from the controlling terminal (never piped ``stdin``), yields exclusive
    terminal ownership to ``sudo`` during :meth:`authentication`, and restores
    terminal attributes and signal handlers on every exit path.
    """

    def __init__(
        self,
        *,
        tty_path: str = "/dev/tty",
        console: Console | None = None,
        err_console: Console | None = None,
        prompt_stream: TextIO | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._tty_path = tty_path
        self._console = console or Console(
            markup=False, highlight=False, soft_wrap=True
        )
        self._err_console = err_console or Console(
            stderr=True, markup=False, highlight=False, soft_wrap=True
        )
        self._prompt_stream = prompt_stream
        self._monotonic = monotonic

        self._tty_fd: int | None = None
        self._tty_writable = False
        self._saved_termios: list[Any] | None = None
        self._in_cbreak = False
        self._in_authentication = False
        self._in_question = False
        self._canceled = False
        self._ordered = False
        self._canceling = False
        self._saved_signals: dict[int, Any] = {}
        self._shown_problems: tuple[str, ...] = ()
        self._last_wait_key: tuple[tuple[str, str], ...] | None = None
        self._last_wait_at: float | None = None
        self._wait_hint_shown = False

    def __enter__(self) -> TerminalRebootUI:
        self._open_tty()
        self._install_signals()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        try:
            self._restore_termios()
        finally:
            try:
                self._close_tty()
            finally:
                self._restore_signals()

    @property
    def interactive(self) -> bool:
        """True only when a controlling terminal is open and usable."""
        return self._tty_fd is not None and self._saved_termios is not None

    def show(self, preview: RebootPreview) -> None:
        self._shown_problems = preview.problems
        render_preview(preview, self._console)

    def confirm(self, preview: RebootPreview) -> bool:
        if not self.interactive:
            return False
        if self._canceled:
            raise KeyboardInterrupt
        self._set_cbreak()
        try:
            answer = self._read_line_prompt(
                f"Restart {preview.host}? [y/N] ",
                cancel_raises=True,
            )
        finally:
            self._restore_termios()
        if not isinstance(answer, str):
            return False
        return answer.strip().lower() == "y"

    @contextmanager
    def authentication(self) -> Iterator[None]:
        self._restore_termios()
        self._in_authentication = True
        succeeded = False
        try:
            yield
            succeeded = True
        finally:
            self._in_authentication = False
            # Restore even if sudo was interrupted or timed out with ECHO off.
            self._restore_termios()
        if succeeded and not self._canceled and not self._ordered:
            self._set_cbreak()

    def progress(self, step: Step) -> None:
        if step.stage is Stage.REBOOTING:
            self._ordered = True
            self._restore_termios()
        elif step.stage is Stage.CANCELING:
            self._ordered = False
            self._canceling = True
            self._restore_termios()

        with suppress(OSError):
            self._render_step(step)

    def choose(self, question: Question, ended: Callable[[], bool]) -> Choice:
        if not self.interactive or self._tty_fd is None:
            return Choice.CANCEL
        if self.canceled() or ended():
            return Choice.CANCEL

        self._write_prompt(_format_question_body(question))
        prompt = _question_prompt(question)
        valid = _question_choice_map(question)
        was_cbreak = self._in_cbreak
        if not was_cbreak:
            self._set_cbreak()
        self._in_question = True
        try:
            while True:
                answer = self._read_line_prompt(prompt, ended=ended)
                if not isinstance(answer, str):
                    return Choice.CANCEL
                key = answer.strip().lower()
                if not key:
                    return Choice.CANCEL
                choice = valid.get(key)
                if choice is not None and choice in question.choices:
                    return choice
                self._write_prompt(_invalid_choice_hint(question) + "\n")
        finally:
            self._in_question = False
            if not was_cbreak:
                self._restore_termios()

    def canceled(self) -> bool:
        if self._ordered:
            return False
        if self._canceled:
            return True
        if self._in_authentication or not self._in_cbreak or self._tty_fd is None:
            return False
        if self._in_question:
            # The prompt reads the keys, Esc included. Looking for one here, as
            # `ended` does all the time, would swallow parts of the answer.
            return False
        self._poll_cancel_keys()
        return self._canceled

    def render_result(self, result: RebootResult) -> None:
        """Render the final outcome, distinguishing cancellation and partial recovery."""
        with suppress(OSError):
            self._render_result_lines(result)

    # --- Rendering ----------------------------------------------------------

    def _render_step(self, step: Step) -> None:
        if step.stage is not Stage.WAITING:
            self._last_wait_key = None
            self._last_wait_at = None

        match step.stage:
            case Stage.AUTHENTICATING:
                self._console.print(
                    "Authenticating with sudo for reboot...", style="cyan"
                )
            case Stage.WAITING:
                self._render_waiting(step)
            case Stage.CHANGED:
                self._console.print("Local work changed since preview:", style="yellow")
                for row in step.rows:
                    label = _GROUP_LABELS.get(row.group, row.group)
                    self._console.print(f"  {row.name} ({label}) — {row.text}")
            case Stage.PAUSING:
                names = _format_names(step.rows)
                noun = "working agent" if step.total == 1 else "working agents"
                detail = f" ({names})" if names else ""
                hint = " (Esc or Ctrl-C to cancel)" if self.interactive else ""
                self._console.print(
                    f"Pausing {step.total} {noun}{detail}...{hint}", style="cyan"
                )
            case Stage.SAVED:
                for row in step.rows:
                    self._console.print(
                        f"Saved {step.done}/{step.total}: {row.name}", style="green"
                    )
            case Stage.NOT_SAVED:
                for row in step.rows:
                    self._console.print(
                        f"Not saved ({step.done}/{step.total} saved): "
                        f"{row.name} — {row.text}",
                        style="yellow",
                    )
            case Stage.REBOOTING:
                self._console.print(
                    "Reboot ordered. Waiting for the machine to restart "
                    "(cannot be canceled now)...",
                    style="bold cyan",
                )
            case Stage.CANCELING:
                self._console.print(
                    "Calling off the restart and continuing paused agents...",
                    style="yellow",
                )

    def _render_waiting(self, step: Step) -> None:
        key = tuple((row.name, row.group) for row in step.rows)
        now = self._monotonic()
        if (
            key == self._last_wait_key
            and self._last_wait_at is not None
            and (now - self._last_wait_at) < _WAIT_REPEAT_SECONDS
        ):
            return
        self._last_wait_key = key
        self._last_wait_at = now

        finishing = [row for row in step.rows if row.group == "finish_first"]
        working = [row for row in step.rows if row.group == "pause"]
        parts: list[str] = []
        if finishing:
            noun = "finishing agent" if len(finishing) == 1 else "finishing agents"
            parts.append(
                f"{len(finishing)} {noun} (committing: {_format_names(finishing)})"
            )
        if working:
            noun = "working agent" if len(working) == 1 else "working agents"
            parts.append(f"{len(working)} {noun} ({_format_names(working)})")
        if not parts:
            parts.append("active local work")

        remaining = _format_remaining(step.seconds)
        suffix = ""
        if self.interactive and not self._wait_hint_shown:
            self._wait_hint_shown = True
            suffix = " (Esc or Ctrl-C to cancel)"
        self._console.print(
            f"Waiting for {' and '.join(parts)} — up to {remaining}{suffix}",
            style="cyan",
        )

    def _render_result_lines(self, result: RebootResult) -> None:
        if result.outcome is Outcome.RESTARTED:
            self._console.print(
                result.reason or "The machine restarted.", style="green"
            )
            return

        if result.outcome is Outcome.REFUSED:
            if result.problems and result.problems != self._shown_problems:
                self._err_console.print(
                    result.reason or "This machine cannot restart now.",
                    style="bold red",
                )
                for problem in result.problems:
                    self._err_console.print(f"  {problem}", style="red")
            elif not self._shown_problems:
                self._err_console.print(
                    result.reason or "This machine cannot restart now.",
                    style="bold red",
                )
            return

        if result.outcome is Outcome.DECLINED:
            if not self.interactive:
                self._err_console.print(
                    "No controlling terminal available to confirm the restart. "
                    "Pass -y/--yes only to skip the initial confirmation.",
                    style="yellow",
                )
            else:
                self._err_console.print(
                    result.reason or "Restart not confirmed.", style="yellow"
                )
            return

        if result.outcome is Outcome.CANCELED:
            heading = f"Reboot canceled: {result.reason or 'You called it off.'}"
            self._err_console.print(heading, style="bold yellow")
        else:
            heading = (
                f"Reboot failed: {result.reason or 'The reboot did not complete.'}"
            )
            self._err_console.print(heading, style="bold red")
            if result.problems and result.problems != self._shown_problems:
                for problem in result.problems:
                    self._err_console.print(f"  {problem}", style="red")

        if result.started:
            self._render_rollback_summary(result)

    def _render_rollback_summary(self, result: RebootResult) -> None:
        rollback = result.rollback
        if rollback is None:
            self._err_console.print(
                "Could not confirm rollback of paused agents. "
                "The background recovery job will keep working; "
                "check sase reboot status.",
                style="bold yellow",
            )
            return

        counts = Counter(item.outcome for item in rollback.results)
        summary_parts: list[str] = []
        if counts["back"]:
            summary_parts.append(f"{counts['back']} continued")
        if counts["starting"]:
            summary_parts.append(f"{counts['starting']} queued")
        deferred = counts["deferred"] + counts["not_started"]
        if deferred:
            summary_parts.append(f"{deferred} deferred")
        if counts["left"]:
            summary_parts.append(f"{counts['left']} needs review")
        if summary_parts:
            self._err_console.print(f"Paused agents: {', '.join(summary_parts)}.")

        if rollback.waiting:
            reasons = Counter(
                diagnostic(reason) or "waiting for recovery"
                for reason in rollback.waiting.values()
            )
            for reason, count in reasons.items():
                noun = "agent" if count == 1 else "agents"
                self._err_console.print(
                    f"  {count} {noun} still waiting: {reason}", style="yellow"
                )

        if rollback.warnings:
            self._err_console.print(
                "  Some paused agents could not be continued immediately; "
                "check sase reboot status.",
                style="yellow",
            )

        if result.settled:
            self._err_console.print(
                "Restart called off; all paused work is accounted for.",
                style="green",
            )
        else:
            self._err_console.print(
                "Recovery is incomplete; the background recovery job will keep "
                "working. Check sase reboot status.",
                style="bold yellow",
            )

    # --- Terminal & Signals -------------------------------------------------

    def _open_tty(self) -> None:
        fd: int | None = None
        writable = False
        try:
            fd = os.open(self._tty_path, os.O_RDWR | _O_CLOEXEC)
            writable = True
        except OSError:
            try:
                fd = os.open(self._tty_path, os.O_RDONLY | _O_CLOEXEC)
                writable = False
            except OSError:
                return

        try:
            if not os.isatty(fd):
                os.close(fd)
                return
            saved = termios.tcgetattr(fd)
        except (OSError, termios.error):
            with suppress(OSError):
                os.close(fd)
            return

        self._tty_fd = fd
        self._tty_writable = writable
        self._saved_termios = saved

    def _close_tty(self) -> None:
        if self._tty_fd is not None:
            fd = self._tty_fd
            self._tty_fd = None
            with suppress(OSError):
                os.close(fd)

    def _set_cbreak(self) -> None:
        if self._tty_fd is None or self._saved_termios is None:
            return
        attrs = copy.deepcopy(self._saved_termios)
        # Non-canonical, no echo, no kernel ISIG while reading keypresses so
        # Ctrl-C arrives cleanly as 0x03 and Ctrl-Z cannot suspend while locks
        # are held. Original termios (with ISIG) is restored for sudo, rollback,
        # rebooting, and exit; external SIGINT/SIGTERM/SIGHUP handlers stay active.
        attrs[3] &= ~(termios.ICANON | termios.ECHO | termios.ISIG)
        attrs[6][termios.VMIN] = 1
        attrs[6][termios.VTIME] = 0
        with suppress(OSError, termios.error):
            termios.tcsetattr(self._tty_fd, termios.TCSANOW, attrs)
            self._in_cbreak = True

    def _restore_termios(self) -> None:
        if self._tty_fd is None or self._saved_termios is None:
            self._in_cbreak = False
            return
        with suppress(OSError, termios.error):
            termios.tcsetattr(self._tty_fd, termios.TCSANOW, self._saved_termios)
        self._in_cbreak = False

    def _install_signals(self) -> None:
        if threading.current_thread() is not threading.main_thread():
            return
        handlers: list[tuple[int, Callable[[int, Any], None]]] = [
            (signal.SIGINT, self._on_sigint),
            (signal.SIGTERM, self._on_sigterm),
        ]
        if hasattr(signal, "SIGHUP"):
            handlers.append((signal.SIGHUP, self._on_sighup))
        for signum, handler in handlers:
            try:
                previous = signal.signal(signum, handler)
                self._saved_signals[signum] = previous
            except (OSError, ValueError):
                continue

    def _restore_signals(self) -> None:
        for signum, previous in list(self._saved_signals.items()):
            with suppress(OSError, ValueError):
                signal.signal(signum, previous)
        self._saved_signals.clear()

    def _on_sigint(self, _signum: int, _frame: Any) -> None:
        if self._ordered:
            return
        if self._canceling:
            raise KeyboardInterrupt
        self._canceled = True

    def _on_sigterm(self, signum: int, _frame: Any) -> None:
        raise SystemExit(128 + signum)

    def _on_sighup(self, signum: int, _frame: Any) -> None:
        if self._ordered or self._canceling:
            return
        raise SystemExit(128 + signum)

    def _poll_cancel_keys(self) -> None:
        assert self._tty_fd is not None
        while True:
            try:
                ready, _, _ = select.select([self._tty_fd], [], [], 0.0)
            except InterruptedError:
                if self._canceled:
                    return
                continue
            except (OSError, ValueError):
                self._canceled = True
                return
            if not ready:
                return
            try:
                chunk = os.read(self._tty_fd, 1)
            except InterruptedError:
                if self._canceled:
                    return
                continue
            except OSError:
                self._canceled = True
                return
            if not chunk or chunk == b"\x03":
                self._canceled = True
                return
            if chunk == b"\x1b" and _is_standalone_escape(self._tty_fd):
                self._canceled = True
                return

    def _write_prompt(self, text: str) -> None:
        if self._prompt_stream is not None:
            with suppress(OSError):
                self._prompt_stream.write(text)
                self._prompt_stream.flush()
            return
        if self._console.is_terminal:
            with suppress(OSError):
                self._console.file.write(text)
                self._console.file.flush()
            return
        if sys.stderr.isatty():
            with suppress(OSError):
                sys.stderr.write(text)
                sys.stderr.flush()
            return
        if self._tty_fd is not None and self._tty_writable:
            with suppress(OSError):
                os.write(self._tty_fd, text.encode("utf-8", errors="replace"))
            return
        with suppress(OSError):
            self._err_console.file.write(text)
            self._err_console.file.flush()

    def _read_line_prompt(
        self,
        prompt: str,
        *,
        ended: Callable[[], bool] | None = None,
        cancel_raises: bool = False,
    ) -> str | _PromptAbort:
        assert self._tty_fd is not None
        self._write_prompt(prompt)
        buf: list[str] = []
        while True:
            if self._canceled:
                self._write_prompt("\n")
                if cancel_raises:
                    raise KeyboardInterrupt
                return _PromptAbort.CANCELED
            if ended is not None and ended():
                self._write_prompt("\n")
                return _PromptAbort.ENDED
            try:
                ready, _, _ = select.select(
                    [self._tty_fd], [], [], _PROMPT_POLL_SECONDS
                )
            except InterruptedError:
                continue
            except (OSError, ValueError):
                self._write_prompt("\n")
                return _PromptAbort.EOF
            if not ready:
                continue
            try:
                raw = os.read(self._tty_fd, 1)
            except InterruptedError:
                continue
            except OSError:
                self._write_prompt("\n")
                return _PromptAbort.EOF
            if not raw or raw == b"\x04":
                self._write_prompt("\n")
                return _PromptAbort.EOF
            if raw == b"\x03":
                self._canceled = True
                self._write_prompt("\n")
                if cancel_raises:
                    raise KeyboardInterrupt
                return _PromptAbort.CANCELED
            if raw == b"\x1b":
                if _is_standalone_escape(self._tty_fd):
                    self._canceled = True
                    self._write_prompt("\n")
                    if cancel_raises:
                        raise KeyboardInterrupt
                    return _PromptAbort.CANCELED
                continue
            if raw in {b"\r", b"\n"}:
                self._write_prompt("\n")
                return "".join(buf)
            if raw in {b"\x7f", b"\x08"}:
                if buf:
                    buf.pop()
                    self._write_prompt("\b \b")
                continue
            byte = raw[0]
            if 32 <= byte < 127:
                char = chr(byte)
                buf.append(char)
                self._write_prompt(char)


def _is_standalone_escape(fd: int) -> bool:
    """Return True if ``ESC`` is standalone; drain and reject escape sequences."""
    try:
        ready, _, _ = select.select([fd], [], [], _ESCAPE_SEQ_TIMEOUT)
    except (OSError, ValueError):
        return True
    if not ready:
        return True
    # Drain the rest of the terminal escape sequence (arrow keys, etc.).
    for _ in range(32):
        try:
            os.read(fd, 1)
            more, _, _ = select.select([fd], [], [], _ESCAPE_DRAIN_TIMEOUT)
        except (OSError, ValueError):
            break
        if not more:
            break
    return False


def _format_names(rows: tuple[PreviewRow, ...] | list[PreviewRow]) -> str:
    return ", ".join(row.name for row in rows)


def _format_remaining(seconds: float | None) -> str:
    if seconds is None or not math.isfinite(seconds) or seconds <= 0:
        return "0s"
    whole = math.ceil(seconds)
    hours, rem = divmod(whole, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}h {minutes}m" if minutes else f"{hours}h"
    if minutes:
        return f"{minutes}m {secs}s" if secs else f"{minutes}m"
    return f"{secs}s"


def _format_question_body(question: Question) -> str:
    count = len(question.rows)
    headers = {
        Topic.FINISHERS: f"Still finishing ({count}):",
        Topic.RISKS: f"New work that needs you afterwards ({count}):",
        Topic.FAILURES: f"Stopped, but work could not be saved ({count}):",
        Topic.CHURN: f"Working agents still active after pausing ({count}):",
    }
    lines = [headers[question.topic]]
    lines.extend(f"  {row.name} — {row.text}" for row in question.rows)
    return "\n".join(lines) + "\n"


def _question_prompt(question: Question) -> str:
    labels: dict[tuple[Topic, Choice], str] = {
        (Topic.FINISHERS, Choice.RETRY): "[r] wait longer",
        (Topic.FINISHERS, Choice.PROCEED): "[p] proceed and review afterwards",
        (Topic.FINISHERS, Choice.CANCEL): "[C] cancel",
        (Topic.RISKS, Choice.PROCEED): "[p] proceed anyway",
        (Topic.RISKS, Choice.CANCEL): "[C] cancel",
        (Topic.FAILURES, Choice.RETRY): "[r] retry save",
        (
            Topic.FAILURES,
            Choice.PROCEED,
        ): "[p] proceed and review held workspaces afterwards",
        (Topic.FAILURES, Choice.CANCEL): "[C] cancel",
        (Topic.CHURN, Choice.RETRY): "[r] try again",
        (Topic.CHURN, Choice.CANCEL): "[C] cancel",
    }
    parts = [labels[(question.topic, choice)] for choice in question.choices]
    return "Choice (" + " / ".join(parts) + "): "


def _question_choice_map(question: Question) -> dict[str, Choice]:
    mapping: dict[str, Choice] = {}
    if Choice.RETRY in question.choices:
        mapping["r"] = Choice.RETRY
        mapping["retry"] = Choice.RETRY
        if question.topic is Topic.FINISHERS:
            mapping["w"] = Choice.RETRY
            mapping["wait"] = Choice.RETRY
    if Choice.PROCEED in question.choices:
        mapping["p"] = Choice.PROCEED
        mapping["proceed"] = Choice.PROCEED
    if Choice.CANCEL in question.choices:
        mapping["c"] = Choice.CANCEL
        mapping["cancel"] = Choice.CANCEL
    return mapping


def _invalid_choice_hint(question: Question) -> str:
    keys = []
    if Choice.RETRY in question.choices:
        keys.append("r")
    if Choice.PROCEED in question.choices:
        keys.append("p")
    if Choice.CANCEL in question.choices:
        keys.append("c")
    return f"Please enter {', '.join(keys)} (default: cancel)."


__all__ = [
    "TerminalRebootUI",
    "exit_code_for_result",
    "render_preview",
]
