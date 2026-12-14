"""Prompt-stack submit choice modal."""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from pathlib import Path
from textwrap import wrap
from typing import TYPE_CHECKING, Literal

from rich.cells import cell_len
from rich.markup import escape
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Vertical
from textual.screen import ModalScreen
from textual.widgets import Label, Static

from sase.ace.tui.launch_count import (
    LaunchCount,
    cached_launch_count,
    count_launch,
    may_start_several,
)

if TYPE_CHECKING:
    from sase.ace.patch import Patch
    from sase.ace.tui.widgets.prompt_stack import MacroBinding


_SUBTITLE_INDENT = " " * 6
# What is left of the chooser's fixed width beside the indent.
_SUBTITLE_WIDTH = 50
_MAX_ERROR_LINES = 4

type PromptSubmitChoice = Literal["send", "all", "current", "write", "save_as"]


def _take_cells(value: str, width: int, *, from_right: bool = False) -> str:
    if width <= 0:
        return ""
    chars = reversed(value) if from_right else iter(value)
    used = 0
    taken: list[str] = []
    for char in chars:
        char_width = max(cell_len(char), 0)
        if used + char_width > width:
            break
        taken.append(char)
        used += char_width
    if from_right:
        taken.reverse()
    return "".join(taken)


def _middle_elide_cells(value: str, width: int) -> str:
    if width <= 0:
        return ""
    value = " ".join(value.splitlines())
    if cell_len(value) <= width:
        return value
    if width == 1:
        return "…"
    left_width = max(1, (width - 1) // 2)
    right_width = max(0, width - 1 - left_width)
    suffix = _take_cells(value, right_width, from_right=True)
    return f"{_take_cells(value, left_width)}…{suffix}"


@dataclass(frozen=True)
class _PromptSubmitChoiceRow:
    key: str
    title: str
    subtitle: str
    result: PromptSubmitChoice
    tone: str = ""
    summary: str | None = None


class PromptSubmitChoiceModal(ModalScreen[PromptSubmitChoice | None]):
    """Single-key chooser for prompt submit intent."""

    BINDINGS = [
        Binding("enter", "choose_primary", "Choose primary", show=False),
        Binding("s", "choose_send", "Send", show=False),
        Binding("a", "choose_all", "Submit all", show=False),
        Binding("ctrl+s", "ignore_ctrl_s", show=False),
        Binding("c", "choose_current", "Submit current", show=False),
        Binding("w", "choose_write", "Write macro", show=False),
        Binding("X", "choose_save_as", "Save as macro", show=False),
        Binding("escape", "cancel", "Cancel", show=False),
        Binding("q", "cancel", "Cancel", show=False),
    ]

    def __init__(
        self,
        *,
        prompt_count: int,
        pane_count: int | None = None,
        target: MacroBinding | None = None,
        is_dirty: bool = False,
        launch_prompt: str = "",
        current_prompt: str = "",
        patches: tuple[Patch, ...] = (),
    ) -> None:
        """Initialize the chooser.

        Args:
            prompt_count: Non-empty prompts in the stack.
            pane_count: Panes in the stack, empty ones included.
            target: The macro definition being edited, if any.
            is_dirty: Whether *target* has unsaved changes.
            launch_prompt: The text the primary row launches. Its row says how
                many agents that starts, once a worker has counted them.
            current_prompt: The text "Submit current" launches.
            patches: Marked Patches the prompt launches for.
        """
        super().__init__()
        self._prompt_count = max(0, prompt_count)
        self._pane_count = max(0, prompt_count if pane_count is None else pane_count)
        self._target = target
        self._is_dirty = is_dirty
        self._patches = patches
        self._prompts: dict[PromptSubmitChoice, str] = {}
        if launch_prompt:
            self._prompts["send" if self._pane_count <= 1 else "all"] = launch_prompt
        if current_prompt and self._pane_count > 1:
            self._prompts["current"] = current_prompt
        self._counts: dict[PromptSubmitChoice, LaunchCount] = {}
        self._uncounted: set[PromptSubmitChoice] = set()
        for result, prompt in self._prompts.items():
            if not (patches or may_start_several(prompt)):
                continue
            cached = cached_launch_count(prompt, patches)
            if cached is not None:
                self._counts[result] = cached
            else:
                self._uncounted.add(result)

    def compose(self) -> ComposeResult:
        rows = self._choice_rows()
        with Container(
            id="prompt-submit-choice-container",
            classes="duration-choice-container",
        ):
            with Vertical(
                id="prompt-submit-choice-body",
                classes="duration-choice-body",
            ):
                yield Label(
                    self._title(),
                    id="prompt-submit-choice-title",
                    classes="duration-choice-title",
                )
                for row in rows:
                    yield Static(
                        self._render_choice(row.key, row.title, row.subtitle),
                        id=self._row_id(row.result),
                        classes=self._row_classes(row),
                    )
                yield Static(
                    "",
                    classes="prompt-submit-choice-spacer duration-choice-spacer",
                )
                yield Static(
                    f"  [dim]{self._summary_line(rows)}[/]",
                    classes="prompt-submit-choice-row duration-choice-row",
                )

    def on_mount(self) -> None:
        """Count what each launch row starts, without holding up its keys."""
        for result in self._uncounted:
            self.run_worker(
                partial(self._count_row, result, self._prompts[result]),
                name=f"prompt-submit-count-{result}",
                thread=True,
            )

    def _count_row(self, result: PromptSubmitChoice, prompt: str) -> None:
        count = count_launch(prompt, self._patches)
        try:
            self.app.call_from_thread(self._show_count, result, count)
        except Exception:  # noqa: BLE001 - the app is closing.
            return

    def _show_count(self, result: PromptSubmitChoice, count: LaunchCount) -> None:
        self._counts[result] = count
        self._uncounted.discard(result)
        if not self.is_mounted:
            return
        row = next(row for row in self._choice_rows() if row.result == result)
        self.query_one(f"#{self._row_id(result)}", Static).update(
            self._render_choice(row.key, row.title, row.subtitle)
        )

    @staticmethod
    def _row_id(result: PromptSubmitChoice) -> str:
        return f"prompt-submit-choice-{result.replace('_', '-')}"

    def _counted_title(self, result: PromptSubmitChoice, title: str) -> str:
        """Add the total a row starts to its *title*."""
        count = self._counts.get(result)
        if result == "send":
            if result in self._uncounted or (count is not None and count.error):
                return "Launch"
            if count is not None and count.is_several:
                return f"Launch {count.total_label()}"
        elif count is not None and count.is_several:
            return f"{title} · {count.total_label()}"
        return title

    def _counted_subtitle(self, result: PromptSubmitChoice, subtitle: str) -> str:
        """Say where a row's agents go, or why it cannot launch."""
        if result in self._uncounted:
            return "Counting agents…"
        count = self._counts.get(result)
        if count is None:
            return subtitle
        if count.error is not None:
            color = self._theme_color(self._current_theme(), "error", "red")
            lines = wrap(
                count.error,
                _SUBTITLE_WIDTH,
                max_lines=_MAX_ERROR_LINES,
                placeholder="…",
            )
            message = f"\n{_SUBTITLE_INDENT}".join(escape(line) for line in lines)
            return f"[not dim {color}]{message}[/]"
        if not count.is_several:
            return subtitle
        names = count.workspaces()
        where = " ".join(
            f"[not dim {accent}]{escape(label)}[/]" if accent else escape(label)
            for label, accent in names
        )
        if result == "all":
            if len(names) > 1:
                subtitle = f"{self._prompt_count} prompts as one macro swarm"
                details = [where, subtitle]
            else:
                details = [subtitle]
        else:
            details = [where, count.axes_label()]
        if not count.exact:
            details.append("a $(command) may start more")
        return " · ".join(detail for detail in details if detail) or subtitle

    def _title(self) -> str:
        if self._pane_count <= 1:
            if self._target is None:
                return "Launch prompt?"
            return "Launch or save prompt?"
        return "Submit prompt stack"

    def _choice_rows(self) -> list[_PromptSubmitChoiceRow]:
        rows: list[_PromptSubmitChoiceRow] = []
        is_multi_pane = self._pane_count > 1
        if not is_multi_pane:
            rows.append(
                _PromptSubmitChoiceRow(
                    "enter/s",
                    self._counted_title("send", "Launch agent"),
                    self._counted_subtitle("send", "Start one agent with this prompt."),
                    "send",
                    tone="primary",
                    summary="enter/s launch",
                )
            )
        if is_multi_pane:
            all_title, current_title = (
                ("Submit all", "Submit current")
                if self._target is None
                else (f"Launch all {self._prompt_count}", "Launch current")
            )
            rows.extend(
                [
                    _PromptSubmitChoiceRow(
                        "enter/a",
                        self._counted_title("all", all_title),
                        self._counted_subtitle("all", self._all_subtitle()),
                        "all",
                        tone="primary",
                        summary="enter/a all",
                    ),
                    _PromptSubmitChoiceRow(
                        "c",
                        self._counted_title("current", current_title),
                        self._counted_subtitle(
                            "current",
                            "Launch only the selected prompt as a single agent.",
                        ),
                        "current",
                        summary="c current",
                    ),
                ]
            )
        if self._target is not None:
            rows.extend(
                [
                    _PromptSubmitChoiceRow(
                        "w",
                        f"Save to {self._target_chip()}",
                        self._write_subtitle(),
                        "write",
                        tone="accent",
                        summary="w save",
                    ),
                    _PromptSubmitChoiceRow(
                        "X",
                        "Save as a new macro…",
                        "Fork this definition to a new location.",
                        "save_as",
                        summary="X save as",
                    ),
                ]
            )
        return rows

    def _all_subtitle(self) -> str:
        noun = "prompt" if self._prompt_count == 1 else "prompts"
        return f"Launch all {self._prompt_count} {noun} as one macro swarm."

    def _target_chip(self) -> str:
        if self._target is None:
            return ""
        theme = self._current_theme()
        foreground = self._theme_color(theme, "background", "black")
        background = self._theme_color(theme, "secondary", "cyan")
        return (
            f"[bold {foreground} on {background}] ✎ "
            f"{escape(self._target.reference)} [/]"
        )

    def _write_subtitle(self) -> str:
        if self._target is None:
            return ""
        if not self._is_dirty:
            return "No unsaved changes since the last save."
        return (
            f"Overwrite {escape(self._display_path(self._target.write_path))} "
            "with your edits."
        )

    @staticmethod
    def _display_path(path: str) -> str:
        home = str(Path.home())
        if path.startswith(home + "/"):
            path = "~" + path[len(home) :]
        return _middle_elide_cells(path, 20)

    @staticmethod
    def _render_choice(key: str, title: str, subtitle: str) -> str:
        return (
            f"  [bold]{key}[/]   [bold]{title}[/]\n{_SUBTITLE_INDENT}[dim]{subtitle}[/]"
        )

    def _current_theme(self) -> object | None:
        try:
            return self.app.current_theme
        except Exception:
            return None

    @staticmethod
    def _theme_color(theme: object | None, attr: str, fallback: str) -> str:
        if theme is not None:
            color = getattr(theme, attr, None)
            if color:
                return str(color)
        return fallback

    @staticmethod
    def _row_classes(row: _PromptSubmitChoiceRow) -> str:
        classes = "prompt-submit-choice-row duration-choice-row"
        if row.tone:
            classes = f"{classes} duration-choice-tone-{row.tone}"
        return classes

    @staticmethod
    def _summary_line(rows: list[_PromptSubmitChoiceRow]) -> str:
        rendered = [row.summary or f"{row.key} {row.result}" for row in rows]
        rendered.append("esc/q cancel")
        return " · ".join(rendered)

    def action_choose_primary(self) -> None:
        """Choose the context's primary submit action."""
        if self._pane_count > 1:
            self.dismiss("all")
        else:
            self.dismiss("send")

    def action_ignore_ctrl_s(self) -> None:
        """Consume Ctrl+S so app-level bindings cannot fire behind the modal."""

    def action_choose_send(self) -> None:
        """Submit the single pane."""
        if self._pane_count <= 1:
            self.dismiss("send")

    def action_choose_all(self) -> None:
        """Submit every non-empty pane."""
        if self._pane_count > 1:
            self.dismiss("all")

    def action_choose_current(self) -> None:
        """Submit only the selected pane."""
        if self._pane_count > 1:
            self.dismiss("current")

    def action_choose_write(self) -> None:
        """Write the targeted macro definition."""
        if self._target is not None:
            self.dismiss("write")

    def action_choose_save_as(self) -> None:
        """Fork the targeted definition to a new macro."""
        if self._target is not None:
            self.dismiss("save_as")

    def action_cancel(self) -> None:
        """Close without submitting."""
        self.dismiss(None)


__all__ = ["PromptSubmitChoice", "PromptSubmitChoiceModal"]
