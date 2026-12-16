"""Tribe and custom-selection flows for agent cleanup actions."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ...models import Agent
    from ...models.agent import AgentType
    from ...modals.agent_cleanup_modal import AgentCleanupAgentIdentity


def _tribe_cleanup_header(
    owner: object, tribes: tuple[str, ...], *, label: str | None = None
) -> str:
    """Return the tribe cleanup confirmation header with tab scope wording.

    Tribe cleanup targets the active tab's rows, so the header names the tab
    (``Tribe: @deploy on sase``) when a bulk scope label exists. None keeps
    today's header byte-identical.
    """
    from ._agent_tabs import bulk_scope_label_for_owner

    if label is None:
        label = f"Tribe: @{tribes[0]}" if tribes else "Tribe"
    scope = bulk_scope_label_for_owner(owner)
    return f"{label} {scope}" if scope else label


def _custom_cleanup_header(owner: object) -> str:
    """Return the custom cleanup confirmation header with tab scope wording.

    Custom cleanup candidates come from the focused panel on the active
    tab, so the header names that tab (``Custom selection on sase``) when
    a bulk scope label exists. ``across all tabs`` is used only at the
    all-tabs scope. None keeps today's header byte-identical.
    """
    from ._agent_tabs import bulk_scope_label_for_owner

    label = "Custom selection"
    scope = bulk_scope_label_for_owner(owner)
    return f"{label} {scope}" if scope else label


class AgentCleanupSelectionMixin:
    """Mixin providing tribe and custom agent cleanup selection."""

    _agents_with_children: list[Agent]

    def _open_tribe_cleanup_selector(self) -> None:
        from ...modals import AgentCleanupTribeModal, AgentCleanupTribeResult

        tribes = self._known_agent_cleanup_tribes()  # type: ignore[attr-defined]
        if not tribes:
            self.notify("No agent tribes found", severity="warning")  # type: ignore[attr-defined]
            return

        def on_dismiss(result: AgentCleanupTribeResult | None) -> None:
            if result is None:
                return
            self._present_tribe_cleanup_for_tribes(result.tribes)

        self.push_screen(  # type: ignore[attr-defined]
            AgentCleanupTribeModal(
                tribes=tribes,
                targets=self._agent_cleanup_current_scope_targets(),  # type: ignore[attr-defined]
            ),
            on_dismiss,
        )

    def _open_custom_cleanup_selector(self) -> None:
        from ...modals import AgentCleanupCustomModal, AgentCleanupCustomResult

        candidates = self._agents_in_focused_panel()  # type: ignore[attr-defined]
        if not candidates:
            self.notify("No agents in focused panel", severity="warning")  # type: ignore[attr-defined]
            return

        def on_dismiss(result: AgentCleanupCustomResult | None) -> None:
            if result is None:
                return
            self._present_custom_cleanup(result.identities)

        self.push_screen(  # type: ignore[attr-defined]
            AgentCleanupCustomModal(
                candidates=candidates,
                targets=list(self._agents_with_children),
                focused_panel_label=self._focused_panel_label(),  # type: ignore[attr-defined]
            ),
            on_dismiss,
        )

    def _present_tribe_cleanup(self, tribe: str) -> None:
        self._present_tribe_cleanup_for_tribes((tribe,))

    def _present_tribe_cleanup_for_tribes(self, tribes: tuple[str, ...]) -> None:
        if not tribes:
            self.notify("No tribes selected", severity="warning")  # type: ignore[attr-defined]
            return

        if len(tribes) > 1:
            self._present_multi_tribe_cleanup(tribes)
            return

        tribe = tribes[0]
        from sase.core.agent_cleanup_wire import (
            AGENT_CLEANUP_WIRE_SCHEMA_VERSION,
            CLEANUP_MODE_KILL_AND_DISMISS,
            CLEANUP_SCOPE_TRIBE,
            AgentCleanupRequestWire,
        )

        request = AgentCleanupRequestWire(
            schema_version=AGENT_CLEANUP_WIRE_SCHEMA_VERSION,
            scope=CLEANUP_SCOPE_TRIBE,
            mode=CLEANUP_MODE_KILL_AND_DISMISS,
            tribe=tribe,
            include_pidless_as_dismissable=True,
        )
        self._present_planned_cleanup(  # type: ignore[attr-defined]
            request,
            header=_tribe_cleanup_header(self, (tribe,)),
            targets=self._agent_cleanup_current_scope_targets(),  # type: ignore[attr-defined]
        )

    def _present_multi_tribe_cleanup(self, tribes: tuple[str, ...]) -> None:
        from sase.core.agent_cleanup_facade import (
            agent_to_cleanup_target,
            agents_to_cleanup_targets,
            plan_agent_cleanup,
        )
        from sase.core.agent_cleanup_wire import (
            AGENT_CLEANUP_WIRE_SCHEMA_VERSION,
            CLEANUP_MODE_KILL_AND_DISMISS,
            CLEANUP_SCOPE_CUSTOM_SELECTION,
            CLEANUP_SCOPE_TRIBE,
            AgentCleanupIdentityWire,
            AgentCleanupRequestWire,
        )

        cleanup_targets = self._agent_cleanup_current_scope_targets()  # type: ignore[attr-defined]
        from ._marking_kill import partition_live_decision_gates

        planner_targets, live_gates = partition_live_decision_gates(cleanup_targets)
        target_wires = agents_to_cleanup_targets(planner_targets)
        seen: set[AgentCleanupIdentityWire] = set()
        identities: list[AgentCleanupIdentityWire] = []
        for tribe in tribes:
            request = AgentCleanupRequestWire(
                schema_version=AGENT_CLEANUP_WIRE_SCHEMA_VERSION,
                scope=CLEANUP_SCOPE_TRIBE,
                mode=CLEANUP_MODE_KILL_AND_DISMISS,
                tribe=tribe,
                include_pidless_as_dismissable=True,
            )
            plan = plan_agent_cleanup(target_wires, request)
            for identity in plan.selected_identities:
                if identity in seen:
                    continue
                seen.add(identity)
                identities.append(identity)

        from ...models.agent_panels import effective_tribe_per_agent

        selected_tribes = {tribe.casefold() for tribe in tribes}
        for agent, effective_tribe in zip(
            cleanup_targets,
            effective_tribe_per_agent(cleanup_targets),
            strict=True,
        ):
            if agent in live_gates and effective_tribe.casefold() in selected_tribes:
                identity = agent_to_cleanup_target(agent).identity
                if identity not in seen:
                    seen.add(identity)
                    identities.append(identity)

        request = AgentCleanupRequestWire(
            schema_version=AGENT_CLEANUP_WIRE_SCHEMA_VERSION,
            scope=CLEANUP_SCOPE_CUSTOM_SELECTION,
            mode=CLEANUP_MODE_KILL_AND_DISMISS,
            identities=tuple(identities),
            include_pidless_as_dismissable=True,
        )
        tribe_label = ", ".join(f"@{tribe}" for tribe in tribes)
        self._present_planned_cleanup(  # type: ignore[attr-defined]
            request,
            header=_tribe_cleanup_header(self, tribes, label=f"Tribes: {tribe_label}"),
            targets=cleanup_targets,
        )

    def _present_custom_cleanup(
        self, identities: tuple[AgentCleanupAgentIdentity, ...]
    ) -> None:
        if not identities:
            self.notify("No agents selected", severity="warning")  # type: ignore[attr-defined]
            return

        from sase.core.agent_cleanup_facade import agent_to_cleanup_target
        from sase.core.agent_cleanup_wire import (
            AGENT_CLEANUP_WIRE_SCHEMA_VERSION,
            CLEANUP_MODE_KILL_AND_DISMISS,
            CLEANUP_SCOPE_CUSTOM_SELECTION,
            AgentCleanupRequestWire,
        )

        selected = set(identities)
        selected_agents: list[Agent] = []
        seen_selected: set[tuple[AgentType, str, str | None]] = set()
        from ._clan_cleanup import clan_members_for_container

        selected_containers = [
            agent
            for agent in self._agents_with_children
            if agent.identity in selected and agent.is_clan_container
        ]

        for agent in self._agents_with_children:
            if agent.identity not in selected:
                continue
            if agent.is_named_proc:
                # Custom selection goes through the Rust cleanup planner,
                # which has no named-proc concept.
                continue
            candidates = (
                clan_members_for_container(agent, self._agents_with_children)
                if agent.is_clan_container
                else [agent]
            )
            for candidate in candidates:
                if candidate.identity in seen_selected:
                    continue
                seen_selected.add(candidate.identity)
                selected_agents.append(candidate)
        selected_wire = tuple(
            agent_to_cleanup_target(agent).identity for agent in selected_agents
        )
        request = AgentCleanupRequestWire(
            schema_version=AGENT_CLEANUP_WIRE_SCHEMA_VERSION,
            scope=CLEANUP_SCOPE_CUSTOM_SELECTION,
            mode=CLEANUP_MODE_KILL_AND_DISMISS,
            identities=selected_wire,
            include_pidless_as_dismissable=True,
        )
        self._present_planned_cleanup(  # type: ignore[attr-defined]
            request,
            header=_custom_cleanup_header(self),
            targets=selected_agents,
            clan_containers=selected_containers,
        )
