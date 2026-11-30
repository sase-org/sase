"""Remote attention answer and gate approval actions."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from sase.dispatch.attention_inbox import remote_attention_from_notification

from ...util.pump_tasks import spawn_pump_free_task
from ..agent_durable import submit_machine_attention_action
from ._remote_attention_common import (
    has_pending_remote_attention,
    request_id_from_attention,
)

if TYPE_CHECKING:
    from ...models import Agent
    from ..proc_actions import TrackedProcCompletion


class RemoteAttentionActionsMixin:
    """Remote-attention behavior for the Agents application."""

    def action_answer_remote_attention(self) -> None:
        """Answer or approve the selected row's pending remote attention."""
        agent = self._get_selected_agent()  # type: ignore[attr-defined]
        self._answer_remote_attention_for(agent)

    def _answer_remote_attention_for(self, agent: Agent | None) -> None:
        """Answer or approve *agent*'s pending remote attention.

        Shared by :meth:`action_answer_remote_attention` and the Enter
        target executor, so both validate and open the modal identically.
        """
        if not has_pending_remote_attention(agent):
            self.notify(  # type: ignore[attr-defined]
                "Select a remote row with a pending question or gate",
                severity="warning",
            )
            return
        alias = getattr(agent, "fleet_origin_alias", None)
        attention = getattr(agent, "fleet_attention", None)
        if not alias or not isinstance(attention, Mapping):
            return
        attention = dict(attention)
        identity = agent.identity  # type: ignore[union-attr]

        from ...modals.remote_attention_modal import RemoteAttentionModal

        def _on_dismiss(intent: dict[str, Any] | None) -> None:
            if not intent:
                return
            current = self._agent_by_identity(identity)  # type: ignore[attr-defined]
            if not has_pending_remote_attention(current):
                self.notify(  # type: ignore[attr-defined]
                    "Attention request is no longer pending",
                    severity="warning",
                )
                return
            self._submit_remote_attention_answer(current, alias, attention, intent)

        self.push_screen(  # type: ignore[attr-defined]
            RemoteAttentionModal(alias=alias, entry=attention),
            _on_dismiss,
        )

    def _open_remote_attention_notification(self, notification: Any) -> bool:
        """Open a remote-attention notification with the existing answer modal."""
        payload = remote_attention_from_notification(notification)
        if payload is None:
            self.notify(  # type: ignore[attr-defined]
                "Remote attention notification is missing its request payload",
                severity="warning",
            )
            return False
        alias, attention = payload

        from ...modals.remote_attention_modal import RemoteAttentionModal

        def _on_dismiss(intent: dict[str, Any] | None) -> None:
            if not intent:
                return
            self._submit_remote_attention_answer(None, alias, attention, intent)

        self.push_screen(  # type: ignore[attr-defined]
            RemoteAttentionModal(alias=alias, entry=attention),
            _on_dismiss,
        )
        return True

    def _submit_remote_attention_answer(
        self,
        agent: Agent | None,
        alias: str,
        attention: Mapping[str, Any],
        intent: Mapping[str, Any],
    ) -> None:
        request_id = request_id_from_attention(attention)
        if not request_id:
            return
        from sase.dispatch.config import load_dispatch_config

        machine = load_dispatch_config().machine_by_alias().get(alias)
        if machine is None or machine.quarantined:
            reason = (
                getattr(machine, "quarantine_reason", None) or "machine is quarantined"
                if machine is not None
                else "machine is not enrolled"
            )
            self.notify(f"{alias}: {reason}", severity="error")  # type: ignore[attr-defined]
            return
        kind = str(intent.get("kind") or attention.get("kind") or "answer")
        # The modal only decides the user's selection/answer; the request's
        # own identity and observed revision come from the entry ACE already
        # read, so the durable runner can trust this sidecar payload outright
        # instead of re-reading attention itself.
        full_intent: dict[str, Any] = {
            "kind": kind,
            "request_key": dict(attention.get("request_key") or {}),
            "observed_revision": attention.get("revision"),
            "selected_option_ids": [],
            "feedback": None,
            "question_choice": None,
            "question_index": None,
            "selected_option_id": None,
            "selected_option_label": None,
            "selected_option_index": None,
            "custom_answer": None,
            "global_note": None,
        }
        full_intent.update(
            {key: value for key, value in intent.items() if key != "kind"}
        )
        label = "answering" if kind == "question" else "approving"
        if agent is not None:
            live = self._agent_by_identity(agent.identity) or agent  # type: ignore[attr-defined]
            live.status = label
            from ._roster_generation import notify_roster_status_mutation

            notify_roster_status_mutation(self)
            overrides = getattr(self, "_agent_status_overrides", None)
            if isinstance(overrides, dict):
                overrides[live.identity] = label
            refilter = getattr(self, "_refilter_agents", None)
            if callable(refilter):
                refilter()
        submitted = submit_machine_attention_action(
            self,
            kind="approve" if kind == "gate" else "answer",
            alias=alias,
            request_id=request_id,
            payload={
                "alias": alias,
                "request_id": request_id,
                "intent": full_intent,
            },
            display_name=f"Answering {alias}",
            on_complete=self._on_remote_attention_complete,
        )
        if not submitted:
            self.notify(f"Unable to submit answer on {alias}", severity="error")  # type: ignore[attr-defined]

    def _on_remote_attention_complete(
        self,
        completion: TrackedProcCompletion[Any],
    ) -> None:
        payload = completion.payload if isinstance(completion.payload, Mapping) else {}
        message = payload.get("message") if isinstance(payload, Mapping) else None
        notice = str(message) if message else (completion.message or "Answer submitted")
        self.notify(notice)  # type: ignore[attr-defined]
        overrides = getattr(self, "_agent_status_overrides", None)
        if isinstance(overrides, dict):
            for identity, status in list(overrides.items()):
                if status in {"answering", "approving"}:
                    overrides.pop(identity, None)
        self._schedule_agents_fleet_refresh(source="remote_attention", force=True)  # type: ignore[attr-defined]
        poll_inventory = getattr(self, "_poll_fleet_attention_inventory", None)
        if callable(poll_inventory):
            task = spawn_pump_free_task(
                self,
                poll_inventory(source="remote_attention"),
                name="sase-agents-fleet-attention-inventory",
                registry_attr="_agents_fleet_async_tasks",
            )
            if task is None:
                self._dirty_notifications = True
