"""Files spread probe scheduling, retries, and results for ``DeckPanel``."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from textual.worker import Worker, WorkerState

from ..file_panel._spread_probe import FilesSpreadProbe
from .model import DeckId, DeckView, RenderMode

_FILES_MEDIA_BLOCKED_TOAST = "Files stays paged: images and videos can't spread"
_FILES_PROBE_LAYOUT_RETRIES = 8


class PanelFilesProbeMixin:
    """Decide the Files mode from the bounded or complete spread probe."""

    _files_probe_agent: Any | None
    _files_pending_probe: Any | None
    _files_probe_complete: bool
    _files_probe_retries_left: int
    _files_media_toast_armed: bool
    _files_spread_pending: bool
    _files_spread_blocked: bool

    if TYPE_CHECKING:

        def __getattr__(self, name: str) -> Any: ...

    def _refresh_files_mode_for_shown(self) -> None:
        if self._deck is not DeckId.FILES:
            return
        try:
            policy = self.view_policy(DeckId.FILES)  # type: ignore[attr-defined]
        except Exception:
            policy = DeckView.AUTO
        if policy is DeckView.PAGE_CARDS:
            # Fixed page cards: always paged; never probe.
            try:
                if self._render_mode.get(DeckId.FILES) is not RenderMode.PAGED:
                    self._render_mode[DeckId.FILES] = RenderMode.PAGED
                    self._sync_files_views()
                    self.refresh_chrome()
            except Exception:
                pass
            return
        if policy is DeckView.SPREAD:
            try:
                complete = bool(self._files_probe_complete)
            except Exception:
                complete = False
            if not complete:
                try:
                    self._schedule_files_probe(reason="resize-needs-complete")
                except Exception:
                    pass
                return
        rows, width = self._spread_viewport(DeckId.FILES)
        if rows <= 0 or width <= 0:
            self._retry_files_probe_after_layout()
            return
        # Recompute from stored pages without I/O when possible.
        if self._files_probe_pages:
            total = self._recompute_files_rows(width)
            spread_max = self._spread_settings_max_screens()
            from .render_mode import spread_budget_rows as _budget

            budget = _budget(spread_max, rows)
            if (
                self._files_probe_exceeded
                and total is not None
                and total > budget * 1.10
            ):
                self._schedule_files_probe(reason="resize-exceeded")
                return
            same = True
            new_mode = self._decide_files_mode(
                same_subject=same,
                total_rows=total,
                has_solo=False,
                card_count=len(self._files_probe_slots) or 1,
            )
            old_mode = self._render_mode.get(DeckId.FILES, RenderMode.PAGED)
            if new_mode is not old_mode:
                self._apply_files_transition(new_mode)
            return
        self._schedule_files_probe(reason="resize-no-pages")

    def _schedule_files_probe(self, *, reason: str = "") -> None:
        del reason
        try:
            policy = self.view_policy(DeckId.FILES)  # type: ignore[attr-defined]
        except Exception:
            policy = DeckView.AUTO
        try:
            file_view = self.file_view
            slots = tuple(getattr(file_view, "_file_list", ()))
        except Exception:
            return
        if not slots:
            return
        if policy is DeckView.PAGE_CARDS:
            # Fixed page cards skips the spread probe entirely.
            try:
                if self._render_mode.get(DeckId.FILES) is not RenderMode.PAGED:
                    self._render_mode[DeckId.FILES] = RenderMode.PAGED
                    self._sync_files_views()
                    self.refresh_chrome()
            except Exception:
                pass
            return
        try:
            agent = getattr(file_view, "_current_agent", None)
            subject = getattr(file_view, "_anchor_agent_identity", None)
        except Exception:
            agent = None
            subject = None
        rows, width = self._spread_viewport(DeckId.FILES)
        if rows <= 0 or width <= 0:
            self._retry_files_probe_after_layout()
            return
        self._files_probe_retries_left = 0
        spread_max = self._spread_settings_max_screens()
        if spread_max <= 0:
            if self._render_mode.get(DeckId.FILES) is not RenderMode.PAGED:
                self._render_mode[DeckId.FILES] = RenderMode.PAGED
                self._sync_files_views()
                self.refresh_chrome()
            return
        from .render_mode import spread_budget_rows as _budget

        budget = _budget(spread_max, rows)
        stop_after = budget * 1.10
        want_complete = policy is DeckView.SPREAD
        current_slots = self._files_probe_slots
        current_subject = self._files_probe_subject
        if (
            tuple(slots) == tuple(current_slots)
            and subject == current_subject
            and self._files_probe_pages
        ):
            try:
                complete = bool(self._files_probe_complete)
            except Exception:
                complete = False
            if not want_complete or complete:
                return
            # Fixed spread with only bounded pages: fall through to a
            # complete re-probe.
        # New subject starts paged until the probe lands.
        if subject != current_subject:
            self._files_probe_complete = False
            self._files_spread_pending = False  # type: ignore[attr-defined]
            self._files_spread_blocked = False  # type: ignore[attr-defined]
            self._files_media_toast_armed = False
            try:
                self._files_transition_generation += 1  # type: ignore[attr-defined]
            except Exception:
                pass
            try:
                self._clear_files_pending_scroll()  # type: ignore[attr-defined]
            except Exception:
                pass
            self._render_mode[DeckId.FILES] = RenderMode.PAGED
            self._sync_files_views()
            self.refresh_chrome()
        probe_agent = agent
        probe_slots = tuple(slots)
        probe_subject = subject
        probe_width = width
        probe_stop = stop_after
        probe_complete = want_complete

        def _task() -> Any:
            from ..file_panel._spread_probe import probe_files_spread

            return probe_files_spread(
                probe_agent,
                probe_slots,
                width=probe_width,
                stop_after_rows=probe_stop,
                complete=probe_complete,
            )

        try:
            worker = self.run_worker(
                _task,
                thread=True,
                exclusive=True,
                exit_on_error=False,
                group=f"deck-files-spread-{self._panel_index}",
            )
            # Attach completion via worker state change.
            self._files_probe_agent = probe_agent
            self._files_pending_probe = (
                worker,
                probe_agent,
                probe_slots,
                probe_subject,
            )
            if want_complete:
                self._files_spread_pending = True  # type: ignore[attr-defined]
                self.refresh_chrome()
        except Exception:
            # Fall back to a synchronous probe of the same mode.
            try:
                from ..file_panel._spread_probe import probe_files_spread

                probe = probe_files_spread(
                    probe_agent,
                    probe_slots,
                    width=width,
                    stop_after_rows=stop_after,
                    complete=probe_complete,
                )
                self._on_files_probe_result(probe, probe_agent, probe_slots, subject)
            except Exception:
                pass

    def _retry_files_probe_after_layout(self) -> None:
        """Ask for the probe again once the Files scroll has a size.

        Showing the deck and loading its files can both happen before the
        scroll is laid out, and the panel itself is not resized afterwards, so
        nothing else would ask again. Every new request renews the bounded
        budget, and at most one retry waits at a time.
        """
        waiting = self._files_probe_retries_left > 0
        self._files_probe_retries_left = _FILES_PROBE_LAYOUT_RETRIES
        if not waiting:
            self._queue_files_probe_retry()

    def _queue_files_probe_retry(self) -> None:
        try:
            self.call_after_refresh(self._run_files_probe_retry)
        except Exception:
            self._files_probe_retries_left = 0

    def _run_files_probe_retry(self) -> None:
        if self._files_probe_retries_left <= 0:
            return
        if self._deck is not DeckId.FILES:
            # Showing the deck again asks for a new probe.
            self._files_probe_retries_left = 0
            return
        rows, width = self._spread_viewport(DeckId.FILES)
        if rows <= 0 or width <= 0:
            self._files_probe_retries_left -= 1
            if self._files_probe_retries_left > 0:
                self._queue_files_probe_retry()
            return
        # Nothing waits any more, even if the request below ends early.
        self._files_probe_retries_left = 0
        self._schedule_files_probe(reason="layout-ready")

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        """Apply the Files spread probe once its worker reaches a terminal state.

        ``Worker.StateChanged`` carries only ``worker`` and ``state``, so the
        gate is the state itself. Events for any other worker on this panel are
        ignored untouched, and a probe that errored or was cancelled leaves the
        deck in whatever mode it already had (paged for a new subject).
        """
        pending = self._files_pending_probe
        if pending is None:
            return
        worker, agent, slots, subject = pending
        if event.worker is not worker:
            return
        if event.state is WorkerState.SUCCESS:
            self._files_pending_probe = None
            result = event.worker.result
            if isinstance(result, FilesSpreadProbe):
                self._on_files_probe_result(result, agent, slots, subject)
        elif event.state in (WorkerState.ERROR, WorkerState.CANCELLED):
            self._files_pending_probe = None

    def _on_files_probe_result(
        self, probe: Any, agent: Any, slots: tuple[str, ...], subject: Any
    ) -> None:
        # Drop stale results.
        try:
            file_view = self.file_view
            current_slots = tuple(getattr(file_view, "_file_list", ()))
            current_subject = getattr(file_view, "_anchor_agent_identity", None)
            if tuple(slots) != tuple(current_slots) or subject != current_subject:
                return
        except Exception:
            pass
        self._files_probe_pages = tuple(probe.pages)
        self._files_probe_total = probe.total_rows
        self._files_probe_exceeded = bool(probe.exceeded)
        self._files_probe_bound = float(probe.bound)
        self._files_probe_subject = subject
        self._files_probe_slots = tuple(slots)
        self._files_probe_agent = agent
        # Auto-probe pages count as complete only when the probe did not
        # exceed its bound and found no media.
        self._files_probe_complete = bool(
            getattr(probe, "complete", False)
            or (not probe.exceeded and not probe.has_solo)
        )
        try:
            policy = self.view_policy(DeckId.FILES)  # type: ignore[attr-defined]
        except Exception:
            policy = DeckView.AUTO
        if policy is DeckView.PAGE_CARDS:
            # A probe that landed after the switch to fixed page cards:
            # keep the pages, stay paged.
            self._files_spread_pending = False  # type: ignore[attr-defined]
            self._files_spread_blocked = False  # type: ignore[attr-defined]
            self._mode_subject[DeckId.FILES] = subject
            if self._render_mode.get(DeckId.FILES) is not RenderMode.PAGED:
                self._apply_files_transition(RenderMode.PAGED)
            else:
                self.refresh_chrome()
            return
        if policy is DeckView.SPREAD:
            self._files_spread_pending = False  # type: ignore[attr-defined]
            if probe.has_solo:
                # Media can never spread: stay paged and keep the fixed
                # preference for the next compatible subject.
                self._files_spread_blocked = True  # type: ignore[attr-defined]
                self._mode_subject[DeckId.FILES] = subject
                if self._files_media_toast_armed:
                    self._files_media_toast_armed = False
                    self._post_files_media_toast()
                self.refresh_chrome()
                return
            self._files_spread_blocked = False  # type: ignore[attr-defined]
            if not self._files_probe_complete:
                # A bounded probe that landed after the switch to fixed
                # spread: re-probe completely instead of spreading partial
                # pages.
                self._files_spread_pending = True  # type: ignore[attr-defined]
                self.refresh_chrome()
                self._schedule_files_probe(reason="spread-incomplete")
                return
            self._files_media_toast_armed = False
            self._mode_subject[DeckId.FILES] = subject
            if self._render_mode.get(DeckId.FILES) is not RenderMode.SPREAD:
                self._apply_files_transition(RenderMode.SPREAD)
            else:
                self.refresh_chrome()
            return
        self._files_spread_pending = False  # type: ignore[attr-defined]
        self._files_spread_blocked = False  # type: ignore[attr-defined]
        self._files_media_toast_armed = False
        same = True
        # Solo cards force paged.
        if probe.has_solo:
            total: int | None = None
        elif probe.exceeded:
            total = probe.total_rows
        else:
            total = probe.total_rows
        new_mode = self._decide_files_mode(
            same_subject=same,
            total_rows=total,
            has_solo=bool(probe.has_solo),
            card_count=len(slots),
        )
        old_mode = self._render_mode.get(DeckId.FILES, RenderMode.PAGED)
        # New subjects are already paged; only switch when the probe says spread.
        if new_mode is old_mode:
            self._mode_subject[DeckId.FILES] = subject
            return
        self._mode_subject[DeckId.FILES] = subject
        self._apply_files_transition(new_mode)

    def _post_files_media_toast(self) -> None:
        """Post the one-shot media toast for a user-initiated spread request."""
        try:
            notify = getattr(self, "notify", None)
            if callable(notify):
                notify(_FILES_MEDIA_BLOCKED_TOAST, severity="warning")
        except Exception:
            pass
