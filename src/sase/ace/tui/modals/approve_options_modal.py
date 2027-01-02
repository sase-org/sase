"""Custom approval modal for plan approval."""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from textual import events
from textual.app import ComposeResult
from textual.containers import Container
from textual.screen import ModalScreen
from textual.widgets import Static

from sase.core.runner_slots.urgency import (
    UrgencyLevelView,
    display_urgency_state,
    urgency_level_views,
)
from sase.macro.queue_directive import (
    QueueCapacity,
    validate_queue_weight,
)
from sase.plan_approval_choices import (
    PLAN_APPROVAL_MODAL_CHOICES,
    custom_modal_choice_for_key,
    require_plan_approval_choice,
)

from ._approve_options_format import (
    canonical_capacity,
    canonical_wait_spec,
    format_capacity_display,
    format_urgency_display,
    format_wait_display,
    model_display_label,
)
from ._approve_options_inputs import (
    open_capacity_editor,
    open_urgency_editor,
    open_wait_spec_editor,
    open_weight_editor,
)
from .approval_weight import (
    WeightPreview,
    display_weight,
    weight_defaults,
)
from .plan_approval_results import (
    PlanApprovalChoice,
    approval_protocol_for_choice,
)


def _short_display(value: str | None) -> str:
    """Render an optional one-line value for the compact modal."""
    display = value or "none"
    if len(display) > 60:
        return display[:57] + "..."
    return display


@dataclass
class ApproveOptionsResult:
    """Result from the custom approval modal.

    The class name is preserved for compatibility with existing imports.
    """

    choice: PlanApprovalChoice
    coder_prompt: str | None
    coder_model: str | None = None
    wait_spec: str | None = None
    capacity: QueueCapacity | None = None
    weight: float | None = None
    urgency: int | None = None

    @property
    def commit_plan(self) -> bool:
        return approval_protocol_for_choice(self.choice).commit_plan

    @property
    def run_coder(self) -> bool:
        return approval_protocol_for_choice(self.choice).run_coder


@dataclass
class ApproveOptionsEditPrompt:
    """Sentinel result: user wants to edit the coder prompt via PromptInputBar."""

    choice: PlanApprovalChoice
    coder_prompt: str
    coder_model: str | None = None
    wait_spec: str | None = None
    capacity: QueueCapacity | None = None
    weight: float | None = None
    urgency: int | None = None

    @property
    def commit_plan(self) -> bool:
        return approval_protocol_for_choice(self.choice).commit_plan

    @property
    def run_coder(self) -> bool:
        return approval_protocol_for_choice(self.choice).run_coder


class ApproveOptionsModal(
    ModalScreen[ApproveOptionsResult | ApproveOptionsEditPrompt | None],
):
    """Modal for choosing a custom plan approval action."""

    VERTICAL_BREAKPOINTS = [(0, "-short"), (30, "-tall")]

    BINDINGS = [
        ("escape", "cancel", "Cancel"),
        ("enter", "approve", "Choose"),
        ("a", "choose_approve", "Approve"),
        ("t", "choose_tale", "Tale"),
        ("e", "choose_epic", "Epic"),
        ("l", "choose_legend", "Legend"),
        ("p", "edit_prompt", "Edit prompt"),
        ("m", "select_model", "Model"),
        ("w", "edit_wait", "Wait"),
        ("u", "edit_urgency", "Urgency"),
        ("c", "edit_capacity", "Capacity"),
        ("W", "edit_weight", "Weight"),
        ("q", "cancel", "Quit"),
    ]

    def __init__(
        self,
        commit_plan: bool = True,
        run_coder: bool = True,
        coder_prompt: str = "",
        coder_model: str | None = None,
        wait_spec: str | None = None,
        capacity: QueueCapacity | None = None,
        choice: PlanApprovalChoice | None = None,
        *,
        weight: float | None = None,
        urgency: int | None = None,
        planner_action_data: Mapping[str, str] | None = None,
        plan_file: str | None = None,
        planner_llm_provider: str | None = None,
    ) -> None:
        super().__init__()
        self._choice = choice or _choice_from_legacy_flags(commit_plan, run_coder)
        self._coder_prompt = coder_prompt
        self._coder_model = coder_model
        self._wait_spec = canonical_wait_spec(wait_spec)
        self._capacity = canonical_capacity(capacity)
        self._weight = validate_queue_weight(weight) if weight is not None else None
        self._urgency = urgency
        self._urgency_state: dict[str, Any] | None = None
        self._planner_action_data = planner_action_data
        self._defaults: tuple[WeightPreview, WeightPreview] | None = None
        self._machine_limit: int | None = None
        self._plan_file = plan_file
        self._planner_llm_provider = planner_llm_provider

    def compose(self) -> ComposeResult:
        with Container(id="approve-options-container"):
            yield Static(
                "[bold cyan]Custom Approval[/bold cyan]",
                id="approve-options-title",
            )

            for choice in PLAN_APPROVAL_MODAL_CHOICES:
                yield Static(
                    self._choice_row_markup(choice),
                    id=f"approval-choice-{choice}",
                    classes="approval-choice-row",
                )

            yield Static("Coder model:", classes="approve-options-model-label")
            yield Static(
                self._model_display_label(),
                id="coder-model-display",
            )

            yield Static("Wait for:", classes="approve-options-wait-label")
            yield Static(
                self._wait_display_label(),
                id="approval-wait-display",
            )

            # Shown once the levels are read, and only on a machine that has some.
            yield Static(
                "Urgency:",
                id="approval-urgency-label",
                classes="approve-options-capacity-label",
            )
            yield Static("", id="approval-urgency-display")

            yield Static(
                "Capacity:",
                classes="approve-options-capacity-label",
            )
            yield Static(
                format_capacity_display(
                    self._capacity, self._weight_preview(), self._machine_limit
                ),
                id="approval-capacity-display",
            )
            yield Static("Weight:", classes="approve-options-capacity-label")
            yield Static(self._weight_preview().label, id="approval-weight-display")

            yield Static("Additional prompt:", classes="approve-options-prompt-label")
            yield Static(_short_display(self._coder_prompt), id="coder-prompt-display")

            yield Static(self._footer_markup(), id="approve-options-footer")

    def _footer_markup(self) -> str:
        urgency = (
            "" if self._urgency_state is None else "[magenta]u[/magenta]=Urgency  "
        )
        return (
            "[green]enter[/green]=Choose  "
            "[green]a/t/e/l[/green]=Action  "
            "[magenta]m[/magenta]=Model  "
            "[magenta]p[/magenta]=Prompt\n"
            f"[magenta]w[/magenta]=Wait  {urgency}"
            "[magenta]c[/magenta]=Capacity  "
            "[magenta]W[/magenta]=Weight  "
            "[dim]ctrl+n/p[/dim]=Next/Prev  "
            "[dim]q/esc[/dim]=Back"
        )

    def on_mount(self) -> None:
        self._refresh_choice_rows()
        self.run_worker(self._load_queue_defaults())

    async def _load_queue_defaults(self) -> None:
        def load() -> tuple[
            tuple[WeightPreview, WeightPreview], int | None, dict[str, Any] | None
        ]:
            from sase.config.core import get_max_running_agents

            state = display_urgency_state()
            defaults = weight_defaults(
                self._planner_action_data,
                self._coder_prompt,
                self._plan_file,
                None if state is None else state["table"],
            )
            try:
                limit = get_max_running_agents()
            except Exception:
                # The preview is optional. Admission reads the live limit again.
                return defaults, None, state
            return defaults, limit, state

        (
            self._defaults,
            self._machine_limit,
            self._urgency_state,
        ) = await asyncio.to_thread(load)
        if self.is_mounted:
            self.query_one("#approve-options-footer", Static).update(
                self._footer_markup()
            )
            self._update_queue_display()

    def _weight_preview(self) -> WeightPreview:
        if self._weight is not None:
            label = (
                "0 (adds no load)"
                if self._weight == 0
                else display_weight(self._weight)
            )
            return replace(self._default_preview(), label=label, minimum=self._weight)
        return self._default_preview()

    def _default_preview(self) -> WeightPreview:
        if self._defaults is None:
            return WeightPreview("Default …", 0)
        return self._defaults[1 if self._choice in {"epic", "legend"} else 0]

    def _level_views(self, weight: float) -> tuple[UrgencyLevelView, ...]:
        """Return the levels and what each gives an agent of *weight* now."""
        if self._urgency_state is None:
            return ()
        return urgency_level_views(
            self._machine_limit, weight=weight, state=self._urgency_state
        )

    def _update_queue_display(self) -> None:
        preview = self._weight_preview()
        self.query_one("#approval-weight-display", Static).update(preview.label)
        level = preview.urgency if self._urgency is None else self._urgency
        view = next(
            (v for v in self._level_views(preview.minimum) if v.level == level), None
        )
        for row in ("#approval-urgency-label", "#approval-urgency-display"):
            self.query_one(row, Static).display = self._urgency_state is not None
        self.query_one("#approval-urgency-display", Static).update(
            format_urgency_display(
                level, view, preview.urgency_source if self._urgency is None else None
            )
        )
        self.query_one("#approval-capacity-display", Static).update(
            format_capacity_display(self._capacity, preview, self._machine_limit, view)
        )

    def _choice_row_markup(self, choice: PlanApprovalChoice) -> str:
        """Render one selectable action row."""
        marker = ">" if choice == self._choice else " "
        record = require_plan_approval_choice(choice)
        key = record.custom_modal_key or "?"
        label = record.display_label
        # The full multi-phase description includes monitor tracking instructions.
        # Keep the action visible on one row in this compact dialog.
        consequence = (
            f"Save to sdd/plans (tier: {choice}) and launch beads"
            if choice in {"epic", "legend"}
            else record.consequence_text
        )
        if choice == self._choice:
            return f"[bold green]{marker} {key} {label:<7}[/] [dim]{consequence}[/]"
        return (
            f"[dim]{marker}[/] [green]{key}[/green] {label:<7} [dim]{consequence}[/dim]"
        )

    def _refresh_choice_rows(self) -> None:
        """Refresh action rows after the current choice changes."""
        for choice in PLAN_APPROVAL_MODAL_CHOICES:
            row = self.query_one(f"#approval-choice-{choice}", Static)
            row.update(self._choice_row_markup(choice))
            row.set_class(choice == self._choice, "selected")

    def _select_choice(self, choice: PlanApprovalChoice) -> None:
        self._choice = choice
        self._refresh_choice_rows()
        # The unset default differs by role, so the displayed default must
        # track the selected action.
        self._update_model_display()
        self._update_queue_display()

    def on_key(self, event: events.Key) -> None:
        """Handle key events within the modal.

        Escape and enter are handled directly (not via BINDINGS) so the modal
        acts as an event barrier.  Printable characters (except space, which
        Switch needs for toggling) are stopped here to prevent them from
        reaching ``EventHandlersMixin.on_key`` and accidentally activating a
        custom-mode prefix.
        """
        if event.key == "enter":
            event.prevent_default()
            event.stop()
            self.action_approve()
        elif event.key == "escape":
            event.prevent_default()
            event.stop()
            self.action_cancel()
        elif (choice := custom_modal_choice_for_key(event.key)) is not None:
            event.prevent_default()
            event.stop()
            self._select_choice(choice)
        elif event.key == "p":
            event.prevent_default()
            event.stop()
            self.action_edit_prompt()
        elif event.key == "m":
            event.prevent_default()
            event.stop()
            self.action_select_model()
        elif event.key == "w":
            event.prevent_default()
            event.stop()
            self.action_edit_wait()
        elif event.key == "W":
            event.prevent_default()
            event.stop()
            self.action_edit_weight()
        elif event.key == "u":
            event.prevent_default()
            event.stop()
            self.action_edit_urgency()
        elif event.key == "c":
            event.prevent_default()
            event.stop()
            self.action_edit_capacity()
        elif event.key == "q":
            event.prevent_default()
            event.stop()
            self.action_cancel()
        elif event.key == "ctrl+n":
            event.prevent_default()
            event.stop()
            self._select_relative_choice(1)
        elif event.key == "ctrl+p":
            event.prevent_default()
            event.stop()
            self._select_relative_choice(-1)
        elif event.character and event.character.isprintable():
            event.stop()

    def _select_relative_choice(self, offset: int) -> None:
        index = PLAN_APPROVAL_MODAL_CHOICES.index(self._choice)
        self._select_choice(
            PLAN_APPROVAL_MODAL_CHOICES[
                (index + offset) % len(PLAN_APPROVAL_MODAL_CHOICES)
            ]
        )

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_choose_approve(self) -> None:
        self._select_choice("approve")

    def action_choose_tale(self) -> None:
        self._select_choice("tale")

    def action_choose_epic(self) -> None:
        self._select_choice("epic")

    def action_choose_legend(self) -> None:
        self._select_choice("legend")

    def action_select_model(self) -> None:
        """Open the model picker modal."""

        from .custom_model_input_modal import CustomModelInputModal
        from .model_picker_modal import (
            CUSTOM_SENTINEL,
            DEFAULT_SENTINEL,
            ModelPickerModal,
        )

        def on_picker_dismiss(result: str | None) -> None:
            if result == CUSTOM_SENTINEL:
                # Open the custom model input modal
                def on_custom_dismiss(custom_result: str | None) -> None:
                    if custom_result is not None:
                        self._coder_model = custom_result
                        self._update_model_display()

                self.app.push_screen(CustomModelInputModal(), on_custom_dismiss)
            elif result == DEFAULT_SENTINEL:
                # "Follow-up default" selected: reset any prior coder model
                # back to the provider-specific coder role default.
                self._coder_model = None
                self._update_model_display()
            elif result is not None:
                # A known model was selected (result is the model id)
                self._coder_model = result
                self._update_model_display()
            # result is None means cancel (escape): leave the current selection
            # untouched. The picker uses distinct_default=True so the follow-up
            # default returns DEFAULT_SENTINEL, distinct from cancel.

        self.app.push_screen(ModelPickerModal(distinct_default=True), on_picker_dismiss)

    def _model_display_label(self) -> str:
        """Format the current follow-up model for display, with planner context."""
        return model_display_label(
            self._coder_model,
            self._choice,
            plan_file=self._plan_file,
        )

    def _update_model_display(self) -> None:
        """Refresh the model display label."""
        model_display = self.query_one("#coder-model-display", Static)
        model_display.update(self._model_display_label())

    def _wait_display_label(self) -> str:
        return _short_display(format_wait_display(self._wait_spec))

    def _update_wait_display(self) -> None:
        wait_display = self.query_one("#approval-wait-display", Static)
        wait_display.update(self._wait_display_label())

    def action_edit_wait(self) -> None:
        """Open the approval wait-spec editor."""

        def on_submit(wait_spec: str | None) -> None:
            self._wait_spec = wait_spec
            self._update_wait_display()

        open_wait_spec_editor(self.app, self._wait_spec, on_submit)

    def action_edit_urgency(self) -> None:
        """Open the editor for the level of everything that the approval starts."""
        levels = self._level_views(self._weight_preview().minimum)
        if not levels:
            return

        def on_submit(level: int | None) -> None:
            self._urgency = level
            self._update_queue_display()

        open_urgency_editor(self.app, self._urgency, levels, on_submit)

    def action_edit_capacity(self) -> None:
        """Open the capacity editor for the selected approval."""

        def on_submit(capacity: QueueCapacity | None) -> None:
            self._capacity = capacity
            self._update_queue_display()

        open_capacity_editor(self.app, self._capacity, on_submit)

    def action_edit_weight(self) -> None:
        """Edit the load held by the coder or each epic worker."""

        def on_submit(weight: float | None) -> None:
            self._weight = weight
            self._update_queue_display()

        open_weight_editor(self.app, self._weight, on_submit)

    def action_edit_prompt(self) -> None:
        """Dismiss with edit-prompt sentinel so the caller can delegate to PromptInputBar."""
        self.dismiss(
            ApproveOptionsEditPrompt(
                choice=self._choice,
                coder_prompt=self._coder_prompt,
                coder_model=self._coder_model,
                wait_spec=self._wait_spec,
                capacity=self._capacity,
                weight=self._weight,
                urgency=self._urgency,
            )
        )

    def action_approve(self) -> None:
        coder_prompt = self._coder_prompt if self._coder_prompt else None
        self.dismiss(
            ApproveOptionsResult(
                choice=self._choice,
                coder_prompt=coder_prompt,
                coder_model=self._coder_model,
                wait_spec=self._wait_spec,
                capacity=self._capacity,
                weight=self._weight,
                urgency=self._urgency,
            )
        )


def _choice_from_legacy_flags(
    commit_plan: bool,
    run_coder: bool,  # noqa: ARG001 - kept to accept old caller state.
) -> PlanApprovalChoice:
    """Map old switch state to the closest explicit custom action."""
    return "tale" if commit_plan else "approve"


CustomApprovalModal = ApproveOptionsModal
CustomApprovalResult = ApproveOptionsResult
CustomApprovalEditPrompt = ApproveOptionsEditPrompt
