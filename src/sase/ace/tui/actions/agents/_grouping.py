"""Grouping actions shared by the Agents and Artifacts tabs.

The Agents tab uses a direct grouping picker. Artifacts panes with grouping
support keep the cycle actions. Per-mode fold registries are kept in
:attr:`_group_fold_registries` (Agents) and
:attr:`_patch_group_fold_registries` (Patches) so a mode-specific
collapse layout is restored when the user cycles back to a
previously-visited mode.

On the AXE tab the action is a silent no-op; AXE has no grouping model.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine
from typing import TYPE_CHECKING, Any, Literal

from ..._app_watchers_footprint import note_picker_command
from ...util.pump_tasks import spawn_pump_free_task
from ...models.agent_panel_layout import AgentPanelLayout, available_panel_layouts
from ._panel_layout import (
    multiple_agent_tabs_for_owner,
    set_panel_layout,
    stored_panel_layout,
)

if TYPE_CHECKING:
    from ...models import Agent
    from ...models.agent_group_fold import AgentGroupFoldRegistry
    from ...models.agent_groups import GroupingMode
    from ...models.patch_groups import PatchGroupingMode
    from ...models.group_fold import GroupFoldRegistry

TabName = Literal[  # legacy compatibility alias
    "artifacts", "patches", "changespecs", "agents", "services"
]
GroupingSaveTarget = Literal[  # legacy compatibility alias
    "agents", "archive", "artifacts", "patches", "changespecs"
]

log = logging.getLogger(__name__)

#: Agents-tab cycle order — STANDARD is included so a single press from
#: BY_MACHINE lands the user back at the project default.
_GROUPING_CYCLE: tuple[str, ...] = (
    "STANDARD",
    "BY_DATE",
    "BY_STATUS",
    "BY_MACHINE",
)

#: Human-readable labels for the Agents-tab toast emitted on each step.
_MODE_LABELS: dict[str, str] = {
    "STANDARD": "by project",
    "BY_DATE": "by date",
    "BY_STATUS": "by status",
    "BY_MACHINE": "by machine",
}

#: Patches-tab cycle order — BY_PROJECT is the first-paint default; the cycle
#: walks through the three real grouping strategies and wraps back.
_PATCH_GROUPING_CYCLE: tuple[str, ...] = (
    "BY_PROJECT",
    "BY_DATE",
    "BY_STATUS",
)

#: Human-readable labels for the Patches-tab toast emitted on each step.
_PATCH_MODE_LABELS: dict[str, str] = {
    "BY_PROJECT": "by project",
    "BY_DATE": "by date",
    "BY_STATUS": "by status",
}


class AgentGroupingMixin:
    """Mixin providing Agents grouping picker and Artifacts cycle actions."""

    current_tab: TabName
    current_idx: int
    _agents: list[Agent]
    _grouping_mode: GroupingMode
    _group_fold_registry: AgentGroupFoldRegistry
    _group_fold_registries: dict[GroupingMode, AgentGroupFoldRegistry]
    _current_group_key: tuple[str, ...] | None
    _patch_grouping_mode: PatchGroupingMode
    _patch_group_fold_registry: GroupFoldRegistry
    _patch_group_fold_registries: dict[PatchGroupingMode, GroupFoldRegistry]
    _current_patch_group_key: tuple[str, ...] | None
    _grouping_mode_save_pending: dict[str, object]
    _grouping_mode_save_inflight: set[str]
    _grouping_mode_save_active: dict[str, object]
    _agents_archive_view: Any

    # Legacy compatibility aliases for older ChangeSpec grouping state names.
    @property
    def _changespec_grouping_mode(self) -> Any:  # legacy compatibility alias
        return getattr(self, "_patch_grouping_mode", None)

    @_changespec_grouping_mode.setter  # legacy compatibility alias
    def _changespec_grouping_mode(self, value: Any) -> None:
        self._patch_grouping_mode = value

    @property
    def _changespec_group_fold_registry(self) -> Any:  # legacy compatibility alias
        return getattr(self, "_patch_group_fold_registry", None)

    @_changespec_group_fold_registry.setter  # legacy compatibility alias
    def _changespec_group_fold_registry(self, value: Any) -> None:
        self._patch_group_fold_registry = value

    @property
    def _changespec_group_fold_registries(self) -> Any:  # legacy compatibility alias
        return getattr(self, "_patch_group_fold_registries", {})

    @_changespec_group_fold_registries.setter  # legacy compatibility alias
    def _changespec_group_fold_registries(self, value: Any) -> None:
        self._patch_group_fold_registries = value

    @property
    def _current_changespec_group_key(self) -> Any:  # legacy compatibility alias
        return getattr(self, "_current_patch_group_key", None)

    @_current_changespec_group_key.setter  # legacy compatibility alias
    def _current_changespec_group_key(self, value: Any) -> None:
        self._current_patch_group_key = value

    def _ensure_changespec_mode_registry(self, mode: Any) -> Any:
        """Legacy compatibility alias for Patch grouping mode registries."""
        return self._ensure_patch_mode_registry(mode)

    def _next_grouping_mode(self, *, reverse: bool = False) -> GroupingMode:
        """Return the mode that follows :attr:`_grouping_mode` in the cycle."""
        from ...models.agent_groups import GroupingMode

        order = [GroupingMode[name] for name in _GROUPING_CYCLE]
        try:
            idx = order.index(self._grouping_mode)
        except ValueError:
            return order[0]
        return order[(idx + (-1 if reverse else 1)) % len(order)]

    def _next_patch_grouping_mode(self, *, reverse: bool = False) -> PatchGroupingMode:
        """Return the PR mode that follows :attr:`_patch_grouping_mode`."""
        from ...models.patch_groups import PatchGroupingMode

        order = [PatchGroupingMode[name] for name in _PATCH_GROUPING_CYCLE]
        try:
            idx = order.index(self._patch_grouping_mode)
        except ValueError:
            return order[0]
        return order[(idx + (-1 if reverse else 1)) % len(order)]

    def _ensure_mode_registry(self, mode: GroupingMode) -> AgentGroupFoldRegistry:
        """Return the Agents fold registry for *mode*, lazily allocating one."""
        from ...models.agent_group_fold import AgentGroupFoldRegistry

        registry = self._group_fold_registries.get(mode)
        if registry is None:
            registry = AgentGroupFoldRegistry()
            self._group_fold_registries[mode] = registry
        return registry

    def _ensure_patch_mode_registry(self, mode: PatchGroupingMode) -> GroupFoldRegistry:
        """Return the PR fold registry for *mode*, lazily allocating one."""
        from ...models.group_fold import GroupFoldRegistry

        registry = self._patch_group_fold_registries.get(mode)
        if registry is None:
            registry = GroupFoldRegistry()
            self._patch_group_fold_registries[mode] = registry
        return registry

    def _ensure_grouping_mode_save_state(self) -> None:
        """Initialize save-coalescing attributes for direct mixin tests."""
        if not hasattr(self, "_grouping_mode_save_pending"):
            self._grouping_mode_save_pending = {}
        if not hasattr(self, "_grouping_mode_save_inflight"):
            self._grouping_mode_save_inflight = set()
        if not hasattr(self, "_grouping_mode_save_active"):
            self._grouping_mode_save_active = {}

    def _schedule_grouping_mode_save(
        self,
        target: GroupingSaveTarget,
        mode: GroupingMode | PatchGroupingMode | str,
    ) -> None:
        """Persist the latest grouping mode for *target* off the key path."""
        self._ensure_grouping_mode_save_state()
        self._grouping_mode_save_pending[target] = mode
        if target in self._grouping_mode_save_inflight:
            return
        self._start_grouping_mode_save(target)

    def _start_grouping_mode_save(self, target: GroupingSaveTarget) -> None:
        mode = self._grouping_mode_save_pending.get(target)
        if mode is None:
            return
        self._grouping_mode_save_inflight.add(target)
        self._grouping_mode_save_active[target] = mode

        async def _runner() -> None:
            active_mode = self._grouping_mode_save_active[target]
            failed = False
            try:
                saved = await asyncio.to_thread(
                    self._save_grouping_mode_now, target, active_mode
                )
                failed = saved is False
            except Exception:
                failed = True
                log.exception("Grouping mode save failed for %s", target)
            finally:
                if (
                    failed
                    and target in {"agents", "archive"}
                    and self._grouping_mode_save_pending.get(target) is active_mode
                ):
                    if target == "archive":
                        try:
                            notify = getattr(self, "notify", None)
                            if callable(notify):
                                notify(
                                    "Could not save Archive grouping preference",
                                    severity="warning",
                                    timeout=3.0,
                                )
                        except Exception:
                            pass
                    else:
                        self._notify_agents_grouping_save_failed()
                self._grouping_mode_save_inflight.discard(target)
                self._grouping_mode_save_active.pop(target, None)
                if self._grouping_mode_save_pending.get(target) is not active_mode:
                    self._start_grouping_mode_save(target)

        self._spawn_grouping_mode_save_task(target, _runner)

    def _spawn_grouping_mode_save_task(
        self,
        target: GroupingSaveTarget,
        coro_factory: Callable[[], Coroutine[Any, Any, None]],
    ) -> None:
        """Spawn one latest-value persistence worker outside the app pump."""
        task = spawn_pump_free_task(
            self,
            coro_factory(),
            name=f"sase-grouping-mode-save-{target}",
            registry_attr="_pump_free_async_tasks",
        )
        if task is None:
            self._grouping_mode_save_inflight.discard(target)
            self._grouping_mode_save_active.pop(target, None)

    def _save_grouping_mode_now(
        self,
        target: GroupingSaveTarget,
        mode: object,
    ) -> bool:
        from ....grouping_strategy import (
            save_agent_grouping_mode,
            save_patch_grouping_mode,
        )
        from ...models.agent_groups import GroupingMode
        from ...models.patch_groups import PatchGroupingMode

        if target == "archive":
            from ....grouping_strategy import save_agent_archive_grouping

            return save_agent_archive_grouping(str(mode))

        if target == "agents":
            if not isinstance(mode, GroupingMode):
                return False
            return save_agent_grouping_mode(mode)
        if not isinstance(mode, PatchGroupingMode):
            return False
        if target == "patches":
            return save_patch_grouping_mode(mode)
        if target == "changespecs":  # legacy compatibility alias
            from ....grouping_strategy import save_changespec_grouping_mode

            return save_changespec_grouping_mode(mode)  # legacy compatibility alias
        return save_patch_grouping_mode(mode)

    def _notify_agents_grouping_save_failed(self) -> None:
        try:
            self.notify(  # type: ignore[attr-defined]
                "Could not save Agents grouping preference",
                severity="warning",
                timeout=3.0,
            )
        except Exception:
            pass

    def action_choose_agent_grouping(self) -> None:
        """Open the Agents grouping picker."""
        if self.current_tab != "agents":
            return
        from textual.screen import ModalScreen

        from ...models.agent_archive_view import AGENTS_VIEW_ARCHIVE

        if (
            getattr(getattr(self, "_agents_archive_view", None), "active_view", None)
            == AGENTS_VIEW_ARCHIVE
        ):
            from ...modals.archive_grouping_modal import ArchiveGroupingModal

            current = self._agents_archive_view.archive.grouping

            def _on_archive_choice(chosen: str | None) -> None:
                if chosen not in {"day", "project", "outcome", "model"}:
                    return
                archive = self._agents_archive_view.archive
                if chosen == archive.grouping:
                    return
                archive.grouping = chosen
                archive.expanded_banners = ()
                archive.folded_banners = ()
                archive.expanded_containers = ()
                archive.loaded_pages = {}
                archive.selected_key = None
                archive.pending_exact_name = None
                archive.reveal_row = None
                from ._archive_controller import request_archive_view_load

                request_archive_view_load(self)
                self._schedule_grouping_mode_save("archive", chosen)
                notify = getattr(self, "notify", None)
                if callable(notify):
                    notify(f"Archive grouped by {chosen}")

            if isinstance(getattr(self, "screen", None), ModalScreen):
                return
            push_screen = getattr(self, "push_screen", None)
            if callable(push_screen):
                push_screen(ArchiveGroupingModal(current), _on_archive_choice)
            return

        from ...modals.agent_grouping_modal import (
            AgentGroupingAction,
            AgentGroupingModal,
            AgentGroupingResult,
        )
        from ...models.agent_groups import GroupingMode

        if isinstance(getattr(self, "screen", None), ModalScreen):
            return
        mode = getattr(self, "_grouping_mode", GroupingMode.STANDARD)
        current_panel_grouped = bool(getattr(self, "_agent_panels_grouped", False))
        current_layout = stored_panel_layout(self)
        offer_all = multiple_agent_tabs_for_owner(self)
        available = available_panel_layouts(offer_all)
        try:
            from ._agent_tabs_catalog import active_tab_label_for_owner

            active_label = active_tab_label_for_owner(self)
        except Exception:
            active_label = ""

        def _on_choice(chosen: AgentGroupingResult) -> None:
            if chosen is None or self.current_tab != "agents":
                return
            if isinstance(chosen, AgentPanelLayout):
                note_picker_command(self, "agents.toggle_panel_grouping")
                self._set_agent_panel_layout(chosen)  # type: ignore[attr-defined]
                return
            if chosen is AgentGroupingAction.TOGGLE_PANELS:
                note_picker_command(self, "agents.toggle_panel_grouping")
                self.action_toggle_agent_panel_grouping()  # type: ignore[attr-defined]
                return
            self._set_agents_grouping_mode(chosen)

        self.push_screen(  # type: ignore[attr-defined]
            AgentGroupingModal(
                mode,
                current_panel_grouped=current_panel_grouped,
                current_layout=current_layout,
                available_layouts=available,
                active_tab_label=active_label,
            ),
            _on_choice,
        )

    def action_cycle_grouping_mode(self) -> None:
        """Advance the focused tab's grouping mode by one step.

        On Patches the active mode advances and the tab is refreshed. On
        other Artifacts subtabs (Beads, Files, Plans/Documents, Stitches) the
        active pane's own declared grouping mode advances instead. Agents has
        a direct picker now, so stale cycle invocations are no-ops there.
        """
        if self.current_tab in {  # legacy compatibility alias
            "patches",
            "changespecs",  # legacy compatibility alias
        }:
            self._cycle_patch_grouping_mode()
        elif self.current_tab == "artifacts":
            self._cycle_artifacts_grouping_mode()

    def action_cycle_grouping_mode_reverse(self) -> None:
        """Advance the focused tab's grouping mode by one step in reverse."""
        if self.current_tab in {  # legacy compatibility alias
            "patches",
            "changespecs",  # legacy compatibility alias
        }:
            self._cycle_patch_grouping_mode(reverse=True)
        elif self.current_tab == "artifacts":
            self._cycle_artifacts_grouping_mode(reverse=True)

    def _cycle_artifacts_grouping_mode(self, *, reverse: bool = False) -> None:
        """Route the Artifacts-tab grouping cycle to the visible pane."""
        if getattr(self, "current_artifacts_pane_key", "patches") == "patches":
            self._cycle_patch_grouping_mode(reverse=reverse)
            return
        navigator = getattr(self, "_artifacts_entry_navigator", None)
        pane = navigator() if callable(navigator) else None
        if pane is None:
            return
        method = getattr(pane, "group_cycle_mode", None)
        if callable(method):
            method(reverse=reverse)

    def _set_agent_panel_layout(self, level: AgentPanelLayout) -> None:
        """Apply a ladder level from the grouping picker.

        The transition preserves the selected node: zooming out keeps it,
        and zooming in from All tabs lands on the selected node's tab.
        """
        set_panel_layout(self, level, reason="picker")

    def _set_agents_grouping_mode(self, mode: GroupingMode) -> None:
        """Apply an explicit Agents grouping mode."""
        if mode is self._grouping_mode:
            return
        self._grouping_mode = mode
        # Swap the active fold registry so existing call sites (loading,
        # folding, display) continue to read ``_group_fold_registry``.
        self._group_fold_registry = self._ensure_mode_registry(mode)
        # Banner focus from the previous mode keys a different tree;
        # snap back to agent focus so the renderer doesn't try to
        # highlight a missing banner.
        self._current_group_key = None
        self._schedule_grouping_mode_save("agents", mode)
        try:
            label = _MODE_LABELS.get(mode.name, mode.name)
            self.notify(  # type: ignore[attr-defined]
                f"Grouping: {label}", timeout=1.5
            )
        except Exception:
            pass
        self._refilter_agents()  # type: ignore[attr-defined]

    def _cycle_agents_grouping_mode(self, *, reverse: bool = False) -> None:
        next_mode = self._next_grouping_mode(reverse=reverse)
        self._set_agents_grouping_mode(next_mode)

    def _cycle_patch_grouping_mode(self, *, reverse: bool = False) -> None:
        next_mode = self._next_patch_grouping_mode(reverse=reverse)
        if next_mode is self._patch_grouping_mode:
            return
        self._patch_grouping_mode = next_mode
        self._patch_group_fold_registry = self._ensure_patch_mode_registry(next_mode)
        # Drop any banner focus from the previous mode — its tuple key
        # belongs to a different tree and would highlight nothing.
        self._current_patch_group_key = None
        target: GroupingSaveTarget = (
            "artifacts"
            if self.current_tab == "artifacts"
            else (
                "changespecs"  # legacy compatibility alias
                if self.current_tab == "changespecs"
                else "patches"
            )
        )
        self._schedule_grouping_mode_save(target, next_mode)
        try:
            label = _PATCH_MODE_LABELS.get(next_mode.name, next_mode.name)
            self.notify(  # type: ignore[attr-defined]
                f"PR grouping: {label}", timeout=1.5
            )
        except Exception:
            pass
        self._refresh_display()  # type: ignore[attr-defined]
