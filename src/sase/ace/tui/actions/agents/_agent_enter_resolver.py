"""Ordered Enter-target resolution over agent rows and notifications."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING

from ...models._agent_clan import clan_lone_stopped_member
from ...models.agent_session_members import (
    concrete_agent_session_turn_rows,
    agent_session_roster_container,
    row_is_agent_session_turn,
)
from ._agent_enter_builders import (
    gate_row_target,
    notification_gate_target,
    patch_target,
    question_marker_target,
    remote_attention_target,
    workflow_hitl_target,
)
from ._agent_enter_index import (
    GateNotificationIndex,
    identity_matched_gate_notifications,
    linked_notification,
)
from ._agent_enter_models import (
    CLAN_EMPTY_MESSAGE,
    AgentEnterResolution,
    AgentEnterTarget,
    identity_of,
)
from ._agent_enter_scopes import (
    classify_scope,
    is_pending_gate_row,
    is_settled_gate_row,
    scope_title,
)

if TYPE_CHECKING:
    from ...models import Agent
    from sase.notifications import Notification

    from ._agent_enter_models import PatchSummary


def _order_gate_targets(
    targets: list[AgentEnterTarget],
) -> list[AgentEnterTarget]:
    # Stable sort: gates newest first (unknown age last). Row-backed targets
    # were appended before notification-only ones, so ties keep row priority.
    targets.sort(
        key=lambda target: (
            target.age_seconds is None,
            target.age_seconds or 0.0,
        )
    )
    return targets


def _dedupe_notification_targets(
    candidates: list[Notification],
    *,
    scope_agent: Agent,
    seen_notification_ids: set[str],
    seen_bundle_paths: set[str],
    settled_bundle_paths: set[str],
    seen_gate_ids: set[str],
    settled_gate_ids: set[str],
) -> list[AgentEnterTarget]:
    targets: list[AgentEnterTarget] = []
    for notification in candidates:
        if notification.id in seen_notification_ids:
            continue
        bundle_path = notification.action_data.get("bundle_path")
        bundle_text = str(bundle_path) if bundle_path else None
        if bundle_text and (
            bundle_text in seen_bundle_paths or bundle_text in settled_bundle_paths
        ):
            continue
        request_id = notification.action_data.get("request_id")
        request_text = str(request_id) if request_id else None
        if request_text and (
            request_text in seen_gate_ids or request_text in settled_gate_ids
        ):
            continue
        seen_notification_ids.add(notification.id)
        if bundle_text:
            seen_bundle_paths.add(bundle_text)
        if request_text:
            seen_gate_ids.add(request_text)
        targets.append(notification_gate_target(notification, scope_agent=scope_agent))
    return targets


def _newest_member_patch(
    rows: Sequence[Agent],
    patch_name_for: Callable[[Agent], str | None],
) -> tuple[str | None, str | None]:
    best_name: str | None = None
    best_project: str | None = None
    best_time = float("-inf")
    for row in rows:
        if row_is_agent_session_turn(row) or bool(getattr(row, "is_named_proc", False)):
            continue
        try:
            name = patch_name_for(row)
        except Exception:
            continue
        if not name:
            continue
        start = getattr(row, "start_time", None)
        stamp = float("-inf")
        if isinstance(start, datetime):
            try:
                stamp = start.timestamp()
            except (OverflowError, OSError, ValueError):
                stamp = float("-inf")
        if stamp >= best_time:
            best_time = stamp
            best_name = name
            best_project = getattr(row, "project_file", None)
    return best_name, best_project


def resolve_agent_enter_targets(
    agent: Agent,
    *,
    gate_notifications: GateNotificationIndex,
    patch_name_for: Callable[[Agent], str | None],
    patch_lookup: Callable[[str], PatchSummary | None],
) -> AgentEnterResolution:
    """Resolve the ordered Enter targets for one selected agent row.

    Implements the epic scope table: pending gate rows (never settled or
    ``settling`` gates, never a container mirroring ``gate_state``),
    identity-matched gate notifications, the legacy question-marker and
    workflow-HITL fallbacks, and the row's Patch. Gates come first, newest
    first; the Patch comes last.

    A clan container with exactly one stopped direct member delegates to
    that member when the member itself resolves at least one target;
    otherwise the clan keeps the inside-the-clan empty message.
    """
    from ._remote_attention import has_pending_remote_attention

    scope = classify_scope(agent)
    title = scope_title(agent)

    # A clan mirrors its hijacked member's status but owns nothing to recover,
    # so it falls through to the clan branch and delegates to that member.
    if scope != "clan" and getattr(agent, "status", None) == "HIJACKED":
        name = getattr(agent, "agent_name", None) or title or "agent"
        hijack_id = getattr(agent, "hijack_id", None)
        target = AgentEnterTarget(
            kind="hijack",
            source="hijack",
            key=f"hijack:{hijack_id or name}",
            label="Recover agent",
            detail="workspace held",
            badge=agent.display_status,
            badge_style="bold #FF5FAF",
            row_identity=identity_of(agent),
        )
        return AgentEnterResolution(targets=(target,), scope_title=title)

    from ...models.agent_escalation_presentation import (
        live_boundary_incident,
        withheld_enter_label,
    )

    incident = live_boundary_incident(getattr(agent, "escalation_incident", None))
    if incident is not None:
        incident_id = str(incident.get("incident_id") or "")
        label = withheld_enter_label(incident)
        target = AgentEnterTarget(
            kind="escalation",
            source="escalation",
            key=f"escalation:{incident_id or title}",
            label=label,
            detail=str(incident.get("to_rung") or None),
            badge="ESCALATED",
            badge_style="bold #FFAF00",
            row_identity=identity_of(agent),
        )
        return AgentEnterResolution(targets=(target,), scope_title=title)

    if scope == "clan":
        member = clan_lone_stopped_member(agent)
        targets: list[AgentEnterTarget] = []
        subject = None
        scope_heading = title
        if member is not None:
            delegated = resolve_agent_enter_targets(
                member,
                gate_notifications=gate_notifications,
                patch_name_for=patch_name_for,
                patch_lookup=patch_lookup,
            )
            if delegated.targets:
                targets = list(delegated.targets)
                subject = identity_of(member)
                scope_heading = delegated.scope_title or title
        from ._agent_enter_stranded import append_stranded_target

        append_stranded_target(targets, agent)
        if targets:
            return AgentEnterResolution(
                targets=tuple(targets),
                scope_title=scope_heading,
                subject_identity=subject,
            )
        return AgentEnterResolution(
            targets=(), scope_title=title, empty_message=CLAN_EMPTY_MESSAGE
        )
    if scope == "monitor_proc":
        return AgentEnterResolution(targets=(), scope_title=title)

    if scope == "gate":
        if is_pending_gate_row(agent):
            target = gate_row_target(
                agent, linked=linked_notification(agent, gate_notifications)
            )
            return AgentEnterResolution(targets=(target,), scope_title=title)
        stop_status = getattr(agent, "gate_stop_status", None)
        state = getattr(agent, "gate_state", None)
        settled = stop_status or state or "settled"
        return AgentEnterResolution(
            targets=(),
            scope_title=title,
            empty_message=f"This gate already settled ({settled})",
        )

    if scope == "remote":
        try:
            pending = has_pending_remote_attention(agent)
        except Exception:
            pending = False
        if pending:
            return AgentEnterResolution(
                targets=(remote_attention_target(agent),), scope_title=title
            )
        return AgentEnterResolution(targets=(), scope_title=title)

    gate_targets: list[AgentEnterTarget] = []
    seen_notification_ids: set[str] = set()
    seen_bundle_paths: set[str] = set()
    settled_bundle_paths: set[str] = set()

    roster: tuple[Agent, ...] = ()
    if scope == "container":
        roster = concrete_agent_session_turn_rows(agent)
        pending_rows = [row for row in roster if is_pending_gate_row(row)]
        seen_gate_ids: set[str] = set()
        for row in pending_rows:
            gate_id = getattr(row, "gate_id", None)
            if gate_id in seen_gate_ids:
                continue
            if gate_id is not None:
                seen_gate_ids.add(gate_id)
            linked = linked_notification(row, gate_notifications)
            if linked is not None:
                seen_notification_ids.add(linked.id)
                linked_bundle = linked.action_data.get("bundle_path")
                if linked_bundle:
                    seen_bundle_paths.add(str(linked_bundle))
            bundle_path = getattr(row, "gate_bundle_path", None)
            if bundle_path:
                seen_bundle_paths.add(str(bundle_path))
            gate_targets.append(gate_row_target(row, linked=linked))
        settled_bundle_paths = {
            str(getattr(row, "gate_bundle_path", None))
            for row in roster
            if is_settled_gate_row(row) and getattr(row, "gate_bundle_path", None)
        }
        settled_gate_ids = {
            str(getattr(row, "gate_id", None))
            for row in roster
            if is_settled_gate_row(row) and getattr(row, "gate_id", None)
        }
        member_turns: list[Agent] = [agent] + [
            row for row in roster if not row_is_agent_session_turn(row)
        ]
        candidates = identity_matched_gate_notifications(
            member_turns, gate_notifications
        )
        gate_targets.extend(
            _dedupe_notification_targets(
                candidates,
                scope_agent=agent,
                seen_notification_ids=seen_notification_ids,
                seen_bundle_paths=seen_bundle_paths,
                settled_bundle_paths=settled_bundle_paths,
                seen_gate_ids=seen_gate_ids,
                settled_gate_ids=settled_gate_ids,
            )
        )
        patch_name: str | None = None
        patch_project: str | None = None
        try:
            patch_name = patch_name_for(agent)
        except Exception:
            patch_name = None
        if patch_name:
            patch_project = getattr(agent, "project_file", None)
        else:
            patch_name, patch_project = _newest_member_patch(roster, patch_name_for)
    else:
        if scope == "member":
            container = agent_session_roster_container(agent)
            roster = (
                concrete_agent_session_turn_rows(container)
                if container is not None
                else ()
            )
            created: list[Agent] = []
            seen_gate_ids = set()
            member_gate_id = getattr(agent, "gate_id", None)
            member_name = getattr(agent, "agent_name", None)
            for row in roster:
                if not is_pending_gate_row(row):
                    continue
                row_gate_id = getattr(row, "gate_id", None)
                creator = getattr(row, "gate_creator_agent", None)
                if member_gate_id is not None and row_gate_id == member_gate_id:
                    pass
                elif creator and member_name and creator == member_name:
                    pass
                else:
                    continue
                if row_gate_id in seen_gate_ids:
                    continue
                if row_gate_id is not None:
                    seen_gate_ids.add(row_gate_id)
                created.append(row)
            for row in created:
                linked = linked_notification(row, gate_notifications)
                if linked is not None:
                    seen_notification_ids.add(linked.id)
                    linked_bundle = linked.action_data.get("bundle_path")
                    if linked_bundle:
                        seen_bundle_paths.add(str(linked_bundle))
                bundle_path = getattr(row, "gate_bundle_path", None)
                if bundle_path:
                    seen_bundle_paths.add(str(bundle_path))
                gate_targets.append(gate_row_target(row, linked=linked))
            settled_bundle_paths = {
                str(getattr(row, "gate_bundle_path", None))
                for row in roster
                if is_settled_gate_row(row) and getattr(row, "gate_bundle_path", None)
            }
            candidates = identity_matched_gate_notifications(
                [agent], gate_notifications
            )
            pending_gate_ids = {
                str(getattr(row, "gate_id", None))
                for row in roster
                if is_pending_gate_row(row) and getattr(row, "gate_id", None)
            }
            settled_gate_ids = {
                str(getattr(row, "gate_id", None))
                for row in roster
                if is_settled_gate_row(row) and getattr(row, "gate_id", None)
            }
        else:
            candidates = identity_matched_gate_notifications(
                [agent], gate_notifications
            )
            pending_gate_ids = set()
            settled_gate_ids = set()
        gate_targets.extend(
            _dedupe_notification_targets(
                candidates,
                scope_agent=agent,
                seen_notification_ids=seen_notification_ids,
                seen_bundle_paths=seen_bundle_paths,
                settled_bundle_paths=settled_bundle_paths,
                seen_gate_ids=pending_gate_ids,
                settled_gate_ids=settled_gate_ids,
            )
        )
        if not gate_targets:
            status = getattr(agent, "status", None)
            if scope != "workflow_step" and status == "QUESTION":
                gate_targets.append(question_marker_target(agent))
            if status == "WAITING INPUT":
                gate_targets.append(workflow_hitl_target(agent))
        try:
            patch_name = patch_name_for(agent)
        except Exception:
            patch_name = None
        patch_project = getattr(agent, "project_file", None) if patch_name else None

    targets = _order_gate_targets(gate_targets)
    if patch_name:
        try:
            summary = patch_lookup(patch_name)
        except Exception:
            summary = None
        targets.append(
            patch_target(
                patch_name=patch_name,
                project_file=patch_project,
                summary=summary,
                scope_agent=agent,
            )
        )
    from ._agent_enter_stranded import append_stranded_target

    append_stranded_target(targets, agent)
    return AgentEnterResolution(
        targets=tuple(targets), scope_title=title, empty_message=None
    )


def enter_action_label_for_targets(
    targets: tuple[AgentEnterTarget, ...] | list[AgentEnterTarget],
) -> str | None:
    """Return the footer hint for Enter given resolved targets.

    One target renders its lowercase label (a lone Patch keeps the
    historical ``go to PR`` hint); several render ``choose action``; none
    renders no hint.
    """
    if not targets:
        return None
    if len(targets) >= 2:
        return "choose action"
    if targets[0].kind == "patch":
        return "go to PR"
    return targets[0].label.lower()


__all__ = [
    "enter_action_label_for_targets",
    "resolve_agent_enter_targets",
]
