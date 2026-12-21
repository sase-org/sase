"""Agents and notification work for TUI auto-refresh."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Any

from sase.core.agent_artifact_index_cursor import (
    AgentArtifactIndexChangeCursor,
    AgentArtifactIndexChanges,
    query_agent_artifact_index_changes_since,
)

from ..agents._notification_utils import request_notification_agents_refresh
from ._constants import AGENTS_LOAD_MIN_INTERVAL_SECONDS
from ._helpers import callable_accepts_kwarg


class EventAutoRefreshAgentSurfaceMixin:
    """Refresh Agents and completion notifications during an auto-refresh pass."""

    async def _refresh_auto_refresh_agent_surfaces(
        self: Any,
        current_tokens: Any,
        *,
        watcher_active: bool,
        sanity_due: bool,
        now_mono: float,
        project_labels_changed: bool,
        refresh_counters: dict[str, Any] | None,
        reloaded: list[str],
        should_refresh: Callable[[str, str], bool],
        record_reason: Callable[[str, str], None],
    ) -> bool:
        """Refresh agent state; return whether the pass should reach Patches."""
        # Self-heal pulse bridge: pulse-only token drift is an explicit skip
        # below, so convert it to a bounded exact delta first. In-memory
        # only (token compare plus roster scan), safe on the pump-free task.
        try:
            from ._auto_refresh_self_heal import bridge_project_pulse_to_delta

            bridge_project_pulse_to_delta(self, current_tokens)
        except Exception:
            pass
        cursor_query_needed = (
            watcher_active
            and not sanity_due
            and getattr(self, "_agents_token_reload_kind", lambda _tokens: "load")(
                current_tokens
            )
            == "cursor"
            and hasattr(self, "_agent_artifact_index_change_cursor")
        )
        if cursor_query_needed:
            cursor = getattr(self, "_agent_artifact_index_change_cursor", None)
            try:
                changes = await asyncio.to_thread(
                    query_agent_artifact_index_changes_since,
                    cursor
                    if isinstance(cursor, AgentArtifactIndexChangeCursor)
                    else None,
                )
            except Exception:
                self._mark_agents_dirty()
            else:
                self._apply_agent_artifact_index_changes(changes, current_tokens)
        queued_agent_artifact_dirs = tuple(
            getattr(self, "_dirty_agent_artifact_dirs", ())
        )
        agent_delta_ready = (
            watcher_active
            and bool(queued_agent_artifact_dirs)
            and getattr(self, "_dirty_agent_artifact_fallback_reason", None) is None
        )
        agents_due = (
            should_refresh("_dirty_agents", "agents")
            or agent_delta_ready
            or project_labels_changed
        )
        if project_labels_changed and refresh_counters is not None:
            refresh_counters["surface_reasons"]["agents"] = "project_labels_changed"
        # Tab-gate: broad (expensive) agent loads are deferred until the
        # user is actually looking at the Agents tab, or the sanity-floor
        # escape hatch below fires. A queued, bounded exact artifact-delta
        # request is cheap and independent of which tab is on screen, so
        # it stays live off-tab -- that is what lets completion/unread
        # state converge promptly while the user is on Artifacts or Axe
        # instead of waiting for a tab switch or the sanity reconcile.
        if (
            agents_due
            and not sanity_due
            and not agent_delta_ready
            and self.current_tab != "agents"
        ):
            agents_due = False
            record_reason("agents", "tab_gated")
        # Debounce: floor the auto-refresh tick to one load per window
        # regardless of how often inotify re-arms ``_dirty_agents``.
        # Leaves the dirty flag set so the next eligible tick retries.
        if agents_due and not sanity_due:
            since_last = now_mono - getattr(self, "_last_agents_load_mono", 0.0)
            if since_last < AGENTS_LOAD_MIN_INTERVAL_SECONDS:
                agents_due = False
                record_reason("agents", "debounced")
        # Notification polling is its own surface so an idle tick (no
        # new notifications) skips the on-disk snapshot read. The
        # gating mirrors the other surfaces: poll on every tick when
        # the watcher is inactive, otherwise wait for inotify to set
        # the dirty flag or the sanity-refresh window to elapse.
        new_agent_notification = False
        remote_attention_changed = False
        if remote_attention_changed or should_refresh(
            "_dirty_notifications", "notifications"
        ):
            new_agent_notification = bool(
                await self._poll_agent_completions()  # type: ignore[attr-defined]
            )
            if remote_attention_changed and not getattr(
                self, "_last_new_completion_notifications", None
            ):
                new_agent_notification = False
            self._dirty_notifications = False
            self._accept_surface_token("notifications", current_tokens)
            reloaded.append("notifications")
            if refresh_counters is not None:
                refresh_counters["surface_outcomes"]["notifications"] = (
                    "applied_changed" if new_agent_notification else "read_unchanged"
                )
        elif refresh_counters is not None:
            refresh_counters["surface_outcomes"]["notifications"] = "skipped"

        # An arrival observed by this tick's own poll must still queue its
        # exact delta even when the tick returns early below. The request
        # only queues behind the in-flight load.
        def _request_tick_arrival_delta() -> None:
            if not new_agent_notification:
                return
            request_notification_agents_refresh(
                self,
                notifications=getattr(self, "_last_new_completion_notifications", None),
                allow_broad_fallback=self.current_tab == "agents",
            )

        # Skip patch/agent refresh if the user is in a transient input
        # mode (hint bar or similar is active).
        if getattr(self, "_hint_mode_active", False):
            if refresh_counters is not None:
                refresh_counters["activity_gate"] = "hint"
            _request_tick_arrival_delta()
            return False
        if getattr(self, "_entry_jump_mode_active", False):
            if refresh_counters is not None:
                refresh_counters["activity_gate"] = "entry_jump"
            _request_tick_arrival_delta()
            return False
        if getattr(self, "_panel_fold_hint_mode_active", False):
            if refresh_counters is not None:
                refresh_counters["activity_gate"] = "panel_fold_hint"
            _request_tick_arrival_delta()
            return False
        if getattr(self, "_accept_mode_active", False):
            if refresh_counters is not None:
                refresh_counters["activity_gate"] = "accept"
            _request_tick_arrival_delta()
            return False

        # Hand broad work to the existing refresh scheduler when another
        # Agents operation already owns, or is about to own, the load slot.
        if (
            self._agents_loading
            or getattr(self, "_agents_refresh_scheduled", False)
            or getattr(self, "_agents_refresh_pending", False)
            or getattr(self, "_agents_artifact_delta_scheduled", None) is not None
        ):
            pending_agents_work = (
                agents_due
                or bool(getattr(self, "_dirty_agents", False))
                or bool(getattr(self, "_dirty_agent_artifact_dirs", ()))
                or getattr(self, "_dirty_agent_artifact_fallback_reason", None)
                is not None
            )
            if pending_agents_work:
                self._schedule_agents_async_refresh(source="auto_refresh")
            if refresh_counters is not None:
                refresh_counters["activity_gate"] = "agents_loading"
                refresh_counters["surface_outcomes"].setdefault("agents", "skipped")
            _request_tick_arrival_delta()
            return False

        # Notification-triggered targeting resolves against the newly
        # observed completions (roster first, then raw_suffix) and is
        # safe off-tab as an exact delta. Suppress it only when this tick
        # actually runs a broad/full agents load; a tick that consumes a
        # bounded delta for unrelated dirs must still reconcile the
        # notified agent. Unresolvable completions stay tab-gated so they
        # cannot start an off-tab Tier 1 load.
        fallback_reason = getattr(self, "_dirty_agent_artifact_fallback_reason", None)
        can_consume_delta = (
            watcher_active
            and not sanity_due
            and fallback_reason is None
            and bool(queued_agent_artifact_dirs)
        )
        ran_broad_agents_load = False
        if agents_due:
            if can_consume_delta:
                consumed_dirty_generation = int(
                    getattr(self, "_agents_dirty_generation", 0)
                )
                consumed_delta_generation = int(
                    getattr(self, "_dirty_agent_artifact_generation", 0)
                )
                consumed_artifact_dirs = tuple(
                    getattr(self, "_dirty_agent_artifact_dirs", ())
                )
                consumed_deleted_dirs = tuple(
                    getattr(self, "_dirty_deleted_agent_artifact_dirs", ())
                )

                def _make_delta_acknowledgment(
                    artifact_dirs: tuple[Any, ...],
                    deleted_dirs: tuple[Any, ...],
                    dirty_generation: int,
                    delta_generation: int,
                ) -> Callable[[], None]:
                    def _acknowledge() -> None:
                        self._ack_agent_artifact_delta_batch(
                            artifact_dirs,
                            deleted_dirs,
                            fallback_reason=None,
                            generation=delta_generation,
                        )
                        remaining_dirs = tuple(
                            getattr(self, "_dirty_agent_artifact_dirs", ())
                        )
                        has_fallback = (
                            getattr(
                                self,
                                "_dirty_agent_artifact_fallback_reason",
                                None,
                            )
                            is not None
                        )
                        token_requires_broad = (
                            self._agents_token_reload_kind(current_tokens) == "load"
                        )
                        self._dirty_agents = (
                            int(getattr(self, "_agents_dirty_generation", 0))
                            != dirty_generation
                            or bool(remaining_dirs)
                            or has_fallback
                            or token_requires_broad
                        )
                        self._last_agents_load_mono = time.monotonic()
                        if not self._dirty_agents:
                            return
                        if (
                            remaining_dirs
                            and not has_fallback
                            and not token_requires_broad
                        ):
                            next_dirty_generation = int(
                                getattr(self, "_agents_dirty_generation", 0)
                            )
                            next_delta_generation = int(
                                getattr(self, "_dirty_agent_artifact_generation", 0)
                            )
                            next_dirs = tuple(
                                getattr(self, "_dirty_agent_artifact_dirs", ())
                            )
                            next_deleted_dirs = tuple(
                                getattr(
                                    self,
                                    "_dirty_deleted_agent_artifact_dirs",
                                    (),
                                )
                            )
                            if self._consume_agent_artifact_delta_refresh(
                                source="watcher",
                                on_complete=_make_delta_acknowledgment(
                                    next_dirs,
                                    next_deleted_dirs,
                                    next_dirty_generation,
                                    next_delta_generation,
                                ),
                            ):
                                return
                        self._schedule_agents_async_refresh(source="auto_refresh")

                    return _acknowledge

                exact_delta_scheduled = self._consume_agent_artifact_delta_refresh(
                    source="watcher",
                    on_complete=_make_delta_acknowledgment(
                        consumed_artifact_dirs,
                        consumed_deleted_dirs,
                        consumed_dirty_generation,
                        consumed_delta_generation,
                    ),
                )
            else:
                exact_delta_scheduled = False
            if exact_delta_scheduled:
                if refresh_counters is not None:
                    refresh_counters["agent_load_kind"] = "exact_delta"
                    refresh_counters["agent_load_reason"] = "watcher_delta"
                    refresh_counters["surface_outcomes"]["agents"] = "applied_changed"
                reloaded.append("agents")
            elif not sanity_due and self.current_tab != "agents":
                # Broad loads stay tab-gated. An off-tab delta that could
                # not be applied (e.g. the delta consumer failed) leaves
                # the dirty state in place for the next Agents-tab entry
                # or sanity pass instead of escalating to a broad load.
                if refresh_counters is not None:
                    refresh_counters["surface_reasons"]["agents"] = (
                        "delta_unavailable_off_tab"
                    )
                    refresh_counters["surface_outcomes"]["agents"] = "skipped"
            else:
                ran_broad_agents_load = True
                if refresh_counters is not None:
                    refresh_counters["agent_load_kind"] = "broad"
                    refresh_counters["agent_load_reason"] = (
                        fallback_reason
                        or refresh_counters.get("surface_reasons", {}).get(
                            "agents", "auto_refresh"
                        )
                    )
                if fallback_reason is not None:
                    self._record_agent_artifact_delta_fallback(
                        fallback_reason,
                        source="auto_refresh",
                    )
                dirty_generation = int(getattr(self, "_agents_dirty_generation", 0))
                delta_generation = int(
                    getattr(self, "_dirty_agent_artifact_generation", 0)
                )
                consumed_artifact_dirs = tuple(
                    getattr(self, "_dirty_agent_artifact_dirs", ())
                )
                consumed_deleted_artifact_dirs = tuple(
                    getattr(self, "_dirty_deleted_agent_artifact_dirs", ())
                )
                consumed_fallback_reason = getattr(
                    self, "_dirty_agent_artifact_fallback_reason", None
                )
                fallback_artifact_dirs = (
                    list(consumed_artifact_dirs)
                    if consumed_fallback_reason is not None
                    else []
                )
                fallback_deleted_artifact_dirs = (
                    list(consumed_deleted_artifact_dirs)
                    if fallback_artifact_dirs
                    else []
                )
                fallback_delta_covered = not fallback_artifact_dirs

                async def _run_broad_load_and_cover_snapshot() -> bool:
                    nonlocal fallback_delta_covered
                    try:
                        load_agents_async = self._load_agents_async  # type: ignore[attr-defined]
                        kwargs: dict[str, Any] = {}
                        if callable_accepts_kwarg(load_agents_async, "source"):
                            kwargs["source"] = "auto_refresh"
                        load_applied = await load_agents_async(**kwargs)
                        if load_applied is False:
                            fallback_delta_covered = False
                            return False
                        if fallback_artifact_dirs:
                            load_delta_async = getattr(
                                self,
                                "_load_agent_artifact_delta_async",
                                None,
                            )
                            if callable(load_delta_async):
                                try:
                                    fallback_delta_covered = bool(
                                        await load_delta_async(
                                            fallback_artifact_dirs,
                                            source="watcher",
                                            deleted_artifact_dirs=(
                                                fallback_deleted_artifact_dirs
                                            ),
                                        )
                                    )
                                except Exception:  # noqa: BLE001 - broad fallback survives.
                                    self._record_agent_artifact_delta_fallback(
                                        "delta_read_failure",
                                        source="watcher",
                                    )
                            else:
                                self._record_agent_artifact_delta_fallback(
                                    "delta_read_failure",
                                    source="watcher",
                                )
                        if not fallback_delta_covered:
                            return False
                        latest_tokens = await asyncio.to_thread(
                            self._probe_surface_tokens
                        )
                        covered = bool(
                            latest_tokens is not None
                            and current_tokens is not None
                            and latest_tokens.agents == current_tokens.agents
                        )
                        if covered:
                            await self._anchor_agent_artifact_index_change_cursor()
                        return covered
                    except Exception:
                        self._mark_agents_dirty()
                        raise

                try:
                    load_applied = await self._run_guarded_agents_refresh(
                        _run_broad_load_and_cover_snapshot,
                        source="auto_refresh",
                    )
                finally:
                    self._last_agents_load_mono = time.monotonic()
                if refresh_counters is not None:
                    refresh_counters["surface_outcomes"]["agents"] = (
                        "applied_changed" if load_applied else "skipped"
                    )
                if load_applied:
                    self._ack_agent_artifact_delta_batch(
                        consumed_artifact_dirs,
                        consumed_deleted_artifact_dirs,
                        fallback_reason=consumed_fallback_reason,
                        generation=delta_generation,
                    )
                    has_unconsumed_delta = bool(
                        getattr(self, "_dirty_agent_artifact_dirs", ())
                        or getattr(self, "_dirty_agent_artifact_fallback_reason", None)
                    )
                    self._dirty_agents = (
                        int(getattr(self, "_agents_dirty_generation", 0))
                        != dirty_generation
                        or has_unconsumed_delta
                    )
                    self._accept_surface_token("agents", current_tokens)
                    reloaded.append("agents")
                else:
                    self._mark_agents_dirty()
        else:
            if refresh_counters is not None:
                refresh_counters["surface_outcomes"]["agents"] = "skipped"
            if not new_agent_notification:
                self._refresh_selected_agent_file_panel()

        if new_agent_notification and not ran_broad_agents_load:
            request_notification_agents_refresh(
                self,
                notifications=getattr(self, "_last_new_completion_notifications", None),
                allow_broad_fallback=self.current_tab == "agents",
            )

        return True

    def _apply_agent_artifact_index_changes(
        self: Any,
        changes: AgentArtifactIndexChanges,
        current_tokens: Any,
    ) -> None:
        """Route one cursor read into the exact-delta queue or a broad load."""
        # Advance before queueing the load. Writes after this read get a
        # later sequence and are observed on the next index drift.
        self._agent_artifact_index_change_cursor = changes.cursor
        if changes.overflow or changes.dismissed_changed:
            self._mark_agents_dirty()
            return
        if changes.artifact_dirs or changes.deleted_dirs:
            enqueue = getattr(self, "_enqueue_agent_artifact_delta_dirs", None)
            if callable(enqueue):
                enqueue(
                    (*changes.artifact_dirs, *changes.deleted_dirs),
                    deleted_artifact_dirs=changes.deleted_dirs,
                )
            else:
                self._mark_agents_dirty()
        # The cursor now owns every index change through its head;
        # acknowledging the probe avoids a query on every tick.
        self._accept_surface_token("agents", current_tokens)

    async def _anchor_agent_artifact_index_change_cursor(self) -> None:
        """Anchor the cursor after a successful broad Tier 1 load."""
        if not hasattr(self, "_agent_artifact_index_change_cursor"):
            return
        try:
            changes = await asyncio.to_thread(
                query_agent_artifact_index_changes_since,
                None,
            )
        except Exception:
            return
        self._agent_artifact_index_change_cursor = changes.cursor
