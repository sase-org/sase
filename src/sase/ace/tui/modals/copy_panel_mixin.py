"""Copy progress and clipboard delivery shared by every form with a copy panel.

The question form and the notification gates open different panels, but they
agree on what happens around one: which values already carry a check mark, when
a copy key must stand aside, and how a chosen value reaches the clipboard in
the order it was picked. Copying never answers, cancels, or changes the form.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from ..actions.clipboard import schedule_copy_delivery
from ..actions.clipboard._delivery import CopyDeliveryOutcome
from .copy_as_modal import CopyAsModal
from .copy_as_types import CopyAsRow

if TYPE_CHECKING:
    from textual.screen import ModalScreen as _MixinBase
else:
    _MixinBase = object


class CopyPanelMixin(_MixinBase):
    """Track copied texts and deliver copy-panel rows for one modal."""

    COPY_TASK_NAME = "sase-copy-panel"

    if TYPE_CHECKING:
        _copy_bundle_key: str | None
        _local_copied_texts: set[str]

    def _copied_texts(self) -> set[str]:
        """Return the live copied-text set for this form's bundle.

        Progress lives on the app, so check marks survive reopening the same
        bundle. A form without a bundle key keeps its own instance-local set.
        """
        key = getattr(self, "_copy_bundle_key", None)
        if key is None:
            local = getattr(self, "_local_copied_texts", None)
            if local is None:
                local = set()
                self._local_copied_texts = local
            return local
        try:
            app = self.app
        except Exception:
            return set()
        progress = getattr(app, "_question_copy_progress", None)
        if progress is None:
            progress = {}
            try:
                app._question_copy_progress = progress  # type: ignore[attr-defined]
            except Exception:
                return set()
        texts = progress.get(key)
        if texts is None:
            texts = set()
            progress[key] = texts
        return texts

    def _copy_blocked(self) -> bool:
        """Return True while the app's ``%`` copy mode owns the next key."""
        try:
            return bool(getattr(self.app, "_copy_mode_active", False))
        except Exception:
            return False

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """Let the panel's key through to whatever currently owns it.

        A gate binds the key with priority, so refusing the action is what lets
        ``%`` ``y`` reach the app and a typed ``y`` reach a text box.
        """
        if action == "open_copy_panel" and self._copy_blocked():
            return False
        return super().check_action(action, parameters)

    def _mark_copied(self, texts: set[str], *, flash: bool = False) -> None:
        """Record copied texts for this bundle and refresh the form's cues."""
        if not texts:
            return
        self._copied_texts().update(texts)
        self._copied_texts_changed(texts, flash=flash)

    def _copied_texts_changed(self, texts: set[str], *, flash: bool) -> None:
        """Hook: repaint whatever the form shows about copied texts."""

    def _push_copy_panel(
        self, panel: CopyAsModal, dispatch: Callable[[CopyAsRow], None]
    ) -> None:
        """Open *panel* and hand its chosen, enabled row to *dispatch*."""

        def on_dismiss(row: CopyAsRow | None) -> None:
            if row is None:
                return
            if row.disabled_reason is not None:
                self.notify(row.disabled_reason, severity="warning")
                return
            dispatch(row)

        try:
            self.app.push_screen(panel, callback=on_dismiss)
        except Exception:
            return

    def _copy_document(self, text: str | None, label: str, *, missing: str) -> None:
        """Copy one complete document, or warn with *missing* and copy nothing."""
        if self._copy_blocked():
            return
        if not text:
            self.notify(missing, severity="warning")
            return
        self._deliver_copy(text, label, set())

    def _deliver_copy(self, value: str, label: str, marked: set[str]) -> None:
        """Schedule ordered delivery and mark *marked* once it succeeds."""
        task = schedule_copy_delivery(
            self,
            value,
            copied_label=label,
            task_name=self.COPY_TASK_NAME,
            ordered=True,
        )
        if task is None:
            return

        def _mark_outcome(completed: Any) -> None:
            try:
                outcome = completed.result()
            except Exception:
                return
            if outcome is not CopyDeliveryOutcome.VERIFIED and (
                outcome is not CopyDeliveryOutcome.OSC52_ONLY
            ):
                return
            try:
                mounted = self.is_mounted
            except Exception:
                mounted = True
            if not mounted:
                return
            self._mark_copied(marked, flash=True)

        try:
            task.add_done_callback(_mark_outcome)
        except Exception:
            pass


__all__ = ["CopyPanelMixin"]
