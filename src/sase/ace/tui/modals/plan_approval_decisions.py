"""Decision handling for the plan approval modal.

Everything that turns a reviewer's action into a
:class:`~sase.ace.tui.modals.plan_approval_results.PlanApprovalResult` lives
here: the branch-resolution handler, the backward-compatible programmatic
choice actions, and the coder-options round trip behind the ``c`` key. That
leaves :class:`~sase.ace.tui.modals.plan_approval_modal.PlanApprovalModal`
owning layout, scrolling, and copying.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from sase.plan_gate import PLAN_APPROVE_OPTION_ID, PLAN_COMMIT_OPTION_ID

from .gate_branch_controls import GateBranchControls, GateBranchData
from .plan_approval_results import (
    PlanApprovalChoice,
    PlanApprovalResult,
    approval_selection_option_ids,
    plan_approval_result_for_choice,
    plan_approval_result_for_selection,
)

if TYPE_CHECKING:
    from sase.macro.queue_directive import QueueCapacity


def build_decision_option_inputs(
    gate: GateBranchData,
    selected_option_ids: tuple[str, ...],
    decision_map: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    """Write the same ``decision_*`` map into every selected declaring option.

    Only options whose input schema declares the key receive it, so
    ``approve`` and ``commit`` cannot disagree and ``reject`` (whose
    schema declares none) sends none.
    """
    if not decision_map:
        return {}
    declaring: dict[str, set[str]] = {}
    for option in gate.options:
        if option.id not in selected_option_ids:
            continue
        schema = getattr(option, "input_schema", None)
        props = schema.get("properties") if isinstance(schema, dict) else None
        if not isinstance(props, dict):
            continue
        declaring[option.id] = {
            str(name) for name in props if str(name).startswith("decision_")
        }
    merged: dict[str, dict[str, Any]] = {}
    for option_id in selected_option_ids:
        keys = declaring.get(option_id)
        if not keys:
            continue
        merged[option_id] = {
            key: value for key, value in decision_map.items() if key in keys
        }
    return merged


class PlanApprovalDecisionsMixin:
    """Turn plan-review actions into modal results.

    The mixin reads the gate model and the mounted branch controls the modal
    already owns; it never renders anything of its own.
    """

    _gate: GateBranchData
    _default_choice: PlanApprovalChoice
    _llm_provider: str | None
    _plan_file: str
    _planner_action_data: Mapping[str, str] | None

    # -- branch submission -------------------------------------------------
    # The modal owns the only ``Resolved`` handler; this mixin only
    # builds results so a second handler cannot double-dismiss.

    def _result_for_selection(
        self,
        selected_option_ids: tuple[str, ...],
        *,
        feedback: str | None = None,
        coder_prompt: str | None = None,
        coder_model: str | None = None,
        wait_spec: str | None = None,
        capacity: QueueCapacity | None = None,
        weight: float | None = None,
        urgency: int | None = None,
        option_inputs: Mapping[str, dict[str, Any]] | None = None,
    ) -> PlanApprovalResult:
        return plan_approval_result_for_selection(
            selected_option_ids,
            epic=self._default_choice == "epic",
            legend=self._default_choice == "legend",
            feedback=feedback,
            coder_prompt=coder_prompt,
            coder_model=coder_model,
            wait_spec=wait_spec,
            capacity=capacity,
            weight=weight,
            urgency=urgency,
            option_inputs=option_inputs,
        )

    # -- programmatic choice actions ---------------------------------------

    def action_approve(self) -> None:
        """Backward-compatible programmatic plain-approval action."""
        if not self._choice_allowed("approve"):
            return
        self.dismiss(plan_approval_result_for_choice("approve"))  # type: ignore[attr-defined]

    def action_approve_default(self) -> None:
        """Backward-compatible alias for submitting the active branch."""
        self.action_submit_branch()  # type: ignore[attr-defined]

    def action_tale(self) -> None:
        """Backward-compatible programmatic tale selection."""
        if not self._choice_allowed("tale"):
            return
        self.dismiss(plan_approval_result_for_choice("tale"))  # type: ignore[attr-defined]

    def action_reject(self) -> None:
        """Reject the plan without feedback."""
        self.dismiss(PlanApprovalResult(action="reject"))  # type: ignore[attr-defined]

    def action_epic(self) -> None:
        """Create an epic from the plan."""
        if not self._choice_allowed("epic"):
            return
        self.dismiss(plan_approval_result_for_choice("epic"))  # type: ignore[attr-defined]

    def action_legend(self) -> None:
        """Create a legend epic from the plan."""
        if not self._choice_allowed("legend"):
            return
        self.dismiss(plan_approval_result_for_choice("legend"))  # type: ignore[attr-defined]

    def action_feedback(self) -> None:
        """Dismiss modal and request feedback via PromptInputBar."""
        self.dismiss(PlanApprovalResult(action="feedback_requested"))  # type: ignore[attr-defined]

    def _choice_allowed(self, choice: PlanApprovalChoice) -> bool:
        option_ids = {option.id for option in self._gate.options}
        allowed = (
            PLAN_APPROVE_OPTION_ID in option_ids
            if choice in {"approve", "epic", "legend"}
            else {PLAN_APPROVE_OPTION_ID, PLAN_COMMIT_OPTION_ID} <= option_ids
        )
        if allowed:
            return True
        self.notify(  # type: ignore[attr-defined]
            "Choice is not present in this approval request",
            severity="warning",
        )
        return False

    # -- coder options round trip ------------------------------------------

    def action_custom(self) -> None:
        """Open the custom approval modal."""
        if not any(
            option.id == PLAN_APPROVE_OPTION_ID for option in self._gate.options
        ):
            self.notify(  # type: ignore[attr-defined]
                "Custom approval is not available for this gate",
                severity="warning",
            )
            return
        if self._has_approval_extras():
            commit_plan, run_coder = self._selected_approval_flags()
            choice: PlanApprovalChoice = "tale" if commit_plan else "approve"
            self._push_approve_options(
                commit_plan=commit_plan,
                run_coder=run_coder,
                choice=choice,
            )
            return
        self._push_approve_options(choice=getattr(self, "_default_choice", "approve"))

    def action_approve_options(self) -> None:
        """Backward-compatible alias for the old action name."""
        self.action_custom()

    def _push_approve_options(
        self,
        commit_plan: bool = True,
        run_coder: bool = True,
        coder_prompt: str = "",
        coder_model: str | None = None,
        wait_spec: str | None = None,
        capacity: QueueCapacity | None = None,
        weight: float | None = None,
        urgency: int | None = None,
        choice: PlanApprovalChoice | None = None,
    ) -> None:
        """Push the custom approval modal with the given initial state."""
        from .approve_options_modal import (
            ApproveOptionsEditPrompt,
            ApproveOptionsModal,
            ApproveOptionsResult,
        )

        def on_options_dismiss(
            result: ApproveOptionsResult | ApproveOptionsEditPrompt | None,
        ) -> None:
            if result is None:
                return
            if isinstance(result, ApproveOptionsEditPrompt):
                self.dismiss(  # type: ignore[attr-defined]
                    PlanApprovalResult(
                        action="approve_prompt_edit",
                        commit_plan=result.commit_plan,
                        run_coder=result.run_coder,
                        coder_prompt=result.coder_prompt,
                        coder_model=result.coder_model,
                        wait_spec=result.wait_spec,
                        capacity=result.capacity,
                        weight=result.weight,
                        urgency=result.urgency,
                        choice=result.choice,
                        selected_option_ids=approval_selection_option_ids(
                            result.commit_plan,
                            result.run_coder,
                        ),
                    )
                )
                return
            approval_result = self._result_for_selection(
                (
                    (PLAN_APPROVE_OPTION_ID,)
                    if result.choice in {"epic", "legend"}
                    else approval_selection_option_ids(
                        result.commit_plan,
                        result.run_coder,
                    )
                ),
                coder_prompt=result.coder_prompt,
                coder_model=result.coder_model,
                wait_spec=result.wait_spec,
                capacity=result.capacity,
                weight=result.weight,
                urgency=result.urgency,
            )
            self.dismiss(approval_result)  # type: ignore[attr-defined]

        self.app.push_screen(  # type: ignore[attr-defined]
            ApproveOptionsModal(
                commit_plan=commit_plan,
                run_coder=run_coder,
                coder_prompt=coder_prompt,
                coder_model=coder_model,
                wait_spec=wait_spec,
                capacity=capacity,
                weight=weight,
                urgency=urgency,
                choice=choice,
                plan_file=self._plan_file,
                planner_llm_provider=self._llm_provider,
                planner_action_data=self._planner_action_data,
            ),
            on_options_dismiss,
        )

    def _has_approval_extras(self) -> bool:
        return any(len(branch) > 1 for branch in self._gate.branches)

    def _selected_approval_flags(self) -> tuple[bool, bool]:
        controls = self.query_one(GateBranchControls)  # type: ignore[attr-defined]
        branch_index = next(
            index
            for index, branch in enumerate(self._gate.branches)
            if PLAN_APPROVE_OPTION_ID in branch
        )
        selected = set(controls.selected_option_ids(branch_index))
        return (
            PLAN_COMMIT_OPTION_ID in selected,
            PLAN_APPROVE_OPTION_ID in selected,
        )


__all__ = ["PlanApprovalDecisionsMixin", "build_decision_option_inputs"]
