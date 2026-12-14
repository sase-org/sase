"""How many agents the draft will start, for the composer's bottom border."""

from __future__ import annotations

from typing import TYPE_CHECKING

from rich.text import Text

from sase.ace.tui.launch_count import (
    LaunchCount,
    cached_launch_count,
    count_launch,
    may_start_several,
)
from sase.ace.tui.util.debounce import DetailPanelDebouncer

if TYPE_CHECKING:
    from textual.widgets import Static as _MixinBase

    from sase.ace.patch import Patch
    from sase.ace.tui.widgets.prompt_stack import PromptStackState
else:
    _MixinBase = object

# Long enough that ordinary typing never plans a half-written prompt.
_IDLE_SECONDS = 0.4


class PromptInputBarLaunchCountMixin(_MixinBase):
    """Recount the draft in a worker whenever typing pauses."""

    if TYPE_CHECKING:
        _launch_count: LaunchCount | None
        _launch_count_debouncer: DetailPanelDebouncer | None
        _launch_count_prompt: str | None
        _mode: str
        _stack: PromptStackState

        def _refresh_cursor_subtitle(self, *, width: int | None = None) -> None: ...

    def launching_patches(self) -> tuple[Patch, ...]:
        """Return the marked Patches this draft launches for, if any."""
        return tuple(getattr(self.app, "_bulk_patches", None) or ())

    def _schedule_launch_count(self) -> None:
        """Restart the idle timer. Cheap enough for every keystroke."""
        if self._mode != "prompt":
            return
        if self._launch_count_debouncer is None:
            self._launch_count_debouncer = DetailPanelDebouncer(
                self.app, delay_s=_IDLE_SECONDS
            )
        self._launch_count_debouncer.schedule(self._request_launch_count)

    def _cancel_launch_count(self) -> None:
        if self._launch_count_debouncer is not None:
            self._launch_count_debouncer.cancel()

    def _request_launch_count(self) -> None:
        """Count the current draft, off the UI thread unless already known."""
        if not self.is_mounted:
            return
        prompt = self._stack.join()
        patches = self.launching_patches()
        self._launch_count_prompt = prompt
        if not prompt or not (patches or may_start_several(prompt)):
            self._show_launch_count(prompt, None)
            return
        cached = cached_launch_count(prompt, patches)
        if cached is not None:
            self._show_launch_count(prompt, cached)
            return

        def _count() -> None:
            count = count_launch(prompt, patches)
            try:
                self.app.call_from_thread(self._show_launch_count, prompt, count)
            except Exception:  # noqa: BLE001 - the app is closing.
                return

        self.run_worker(
            _count,
            name="prompt-launch-count",
            group="prompt-launch-count",
            thread=True,
            exclusive=True,
        )

    def _show_launch_count(self, prompt: str, count: LaunchCount | None) -> None:
        """Show *count* unless the draft has changed since it was asked for."""
        if not self.is_mounted or prompt != self._launch_count_prompt:
            return
        if count == self._launch_count:
            return
        self._launch_count = count
        self._refresh_cursor_subtitle()

    def _launch_count_texts(self) -> tuple[Text, ...]:
        """Return the border's count, longest first; empty for a single agent.

        An error is left to the submit chooser: a half-typed tag is not worth
        interrupting for.
        """
        count = self._launch_count
        if count is None or not count.is_several:
            return ()
        total = Text(count.total_label(), style="dim")
        names = count.workspaces()
        if len(names) > 1:
            detail = Text(" ").join(
                Text(label, style=accent or "dim") for label, accent in names
            )
        else:
            detail = Text(count.axes_label(), style="dim")
        if not detail.plain:
            return (total,)
        return Text.assemble(total, (" · ", "dim"), detail), total


__all__ = ["PromptInputBarLaunchCountMixin"]
