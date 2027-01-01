"""Custom approval modal for plan approval."""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, replace

from textual import events
from textual.app import ComposeResult
from textual.containers import Container
from textual.screen import ModalScreen
from textual.widgets import Static

from sase.macro.queue_directive import (
    QueueCapacity,
    QueueCapacityMultiplier,
    validate_queue_capacity_or_multiplier,
    validate_queue_weight,
)
from sase.plan_approval_choices import (
    PLAN_APPROVAL_MODAL_CHOICES,
    custom_modal_choice_for_key,
    require_plan_approval_choice,
)
from sase.wait_spec import WaitSpecError, format_wait_spec, parse_wait_spec

from .approval_weight import (
    ROLE_LINE_SOURCE,
    WeightPreview,
    display_weight,
    weight_defaults,
)
from .plan_approval_results import (
    PlanApprovalChoice,
    approval_protocol_for_choice,
)
from ..widgets.single_line_vim_text_area import SingleLineVimTextArea


def _format_provider_model_with_effort(
    provider: str | None,
    model: str,
    effort: str | None,
) -> str:
    """Format ``PROVIDER(model)`` with a uniform ``@ <effort>`` suffix."""
    from sase.llm_provider.registry import format_provider_model_label

    base = format_provider_model_label(provider, model)
    if effort:
        return f"{base} @ {effort}"
    return base


def _tale_followup_lane(
    plan_file: str | None,
) -> tuple[str | None, str, str | None, bool]:
    """Resolve the default follow-up model for the plan under review."""
    from sase.llm_provider.config import (
        MEDIUM_MODEL_ALIAS_NAME,
        role_model_directive_value,
    )
    from sase.llm_provider.registry import resolve_model_provider
    from sase.macro.effort import split_model_effort

    if plan_file:
        from sase.tale_followup_routing import validated_tale_followup_model_route

        try:
            route = validated_tale_followup_model_route(plan_file)
        except Exception:
            return None, "invalid tale plan", None, False
        clean_directive, effort = split_model_effort(route.directive)
        try:
            provider, model = resolve_model_provider(clean_directive)
        except Exception:
            return None, route.directive, effort, route.explicit_model
        return provider, model, effort, route.explicit_model
    directive = role_model_directive_value(MEDIUM_MODEL_ALIAS_NAME)
    clean_directive, effort = split_model_effort(directive)
    try:
        provider, model = resolve_model_provider(clean_directive)
    except Exception:
        return None, directive, effort, False
    return provider, model, effort, False


def _model_display_label(
    coder_model: str | None,
    choice: PlanApprovalChoice,
    *,
    plan_file: str | None = None,
) -> str:
    """Format the follow-up model for display in the modal.

    When no model is chosen, the displayed default resolves to the model the
    handoff will actually use. Epic execution models live in plan frontmatter,
    so Epic approval has no follow-up-model picker lane.
    """
    from sase.llm_provider.registry import resolve_model_provider
    from sase.macro.effort import split_model_effort

    if coder_model is None:
        if choice in {"epic", "legend"}:
            return f"Configured by {choice} plan frontmatter"
        coder_provider, coder_lane_model, effort, explicit = _tale_followup_lane(
            plan_file
        )
        label = _format_provider_model_with_effort(
            coder_provider, coder_lane_model, effort
        )
        if explicit:
            return f"Plan model — {label}"
        return f"Follow-up — {label}"

    clean_coder_model, effort = split_model_effort(coder_model)
    provider, model = resolve_model_provider(clean_coder_model)
    return _format_provider_model_with_effort(provider, model, effort)


def _canonical_wait_spec(wait_spec: str | None) -> str | None:
    """Return the canonical display/submission form for a wait spec."""
    text = wait_spec.strip() if isinstance(wait_spec, str) else ""
    if not text:
        return None
    return format_wait_spec(parse_wait_spec(text))


def _canonical_capacity(capacity: QueueCapacity | str | None) -> QueueCapacity | None:
    """Return a validated capacity budget, or ``None`` for omission."""
    if capacity is None:
        return None
    return validate_queue_capacity_or_multiplier(capacity)


def _format_capacity_display(
    capacity: QueueCapacity | None, preview: WeightPreview, machine_limit: int | None
) -> str:
    """Render the compact Capacity row for the custom approval modal."""
    if capacity is None:
        if preview.capacity is None:
            return "Default"
        if preview.capacity_source == ROLE_LINE_SOURCE:
            limit = _format_role_line_capacity(preview.capacity, machine_limit)
        else:
            limit = _format_capacity(preview.capacity, preview.minimum, machine_limit)
        return f"Default · {limit} ({preview.capacity_source})"
    return _format_capacity(capacity, preview.minimum, machine_limit)


def _format_role_line_capacity(
    capacity: QueueCapacity, machine_limit: int | None
) -> str:
    """Render a role line's limit as the Agents tab does: ``0.5x = 16 units``."""
    if isinstance(capacity, QueueCapacityMultiplier):
        from sase.macro.queue_units import queue_multiplier_units

        units = queue_multiplier_units(capacity.value, machine_limit)
        if units is not None:
            return f"{capacity} = {display_weight(units)} units"
    return str(capacity)


def _format_capacity(
    capacity: QueueCapacity, min_weight: float, machine_limit: int | None
) -> str:
    if isinstance(capacity, QueueCapacityMultiplier):
        from sase.macro.queue_units import queue_multiplier_units

        units = queue_multiplier_units(capacity.value, machine_limit)
        if units is not None:
            return f"{capacity} ({display_weight(units)} units now)"
    if capacity == 1 and min_weight >= 1:
        return "1 (run alone)"
    return str(capacity)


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

    @property
    def commit_plan(self) -> bool:
        return approval_protocol_for_choice(self.choice).commit_plan

    @property
    def run_coder(self) -> bool:
        return approval_protocol_for_choice(self.choice).run_coder


@dataclass(frozen=True)
class _WaitSpecInputResult:
    """Result from the wait-spec editor."""

    wait_spec: str | None


class _WaitSpecInput(SingleLineVimTextArea):
    """Single-line vim editor for approval wait specs."""


class _WaitSpecInputModal(ModalScreen[_WaitSpecInputResult | None]):
    """Modal for entering an optional approval wait spec."""

    BINDINGS = [
        ("escape", "cancel", "Cancel"),
    ]

    def __init__(self, initial: str | None = None) -> None:
        super().__init__()
        self.add_class("approval-wait-input-modal")
        self._initial = _canonical_wait_spec(initial) or ""

    def compose(self) -> ComposeResult:
        with Container(id="approve-wait-container"):
            yield Static("[bold cyan]Wait For[/bold cyan]", id="approve-wait-title")
            yield Static(
                "Comma-separated agent names, turn=<agent>, bead=<id>, "
                "and hood=<name> entries.",
                id="approve-wait-hint",
            )
            yield _WaitSpecInput(
                self._initial,
                placeholder="agent.name, turn=other.agent, "
                "bead=sase-64.3, hood=sase-11l",
                id="approve-wait-input",
            )
            yield Static("", id="approve-wait-error")
            yield Static(
                "[green]enter[/green]=Confirm  "
                "[dim]blank clears[/dim]  "
                "[dim]esc esc[/dim]=Cancel",
                id="approve-wait-footer",
            )

    def on_mount(self) -> None:
        input_widget = self.query_one("#approve-wait-input", _WaitSpecInput)
        input_widget.focus()
        if self._initial:
            input_widget.cursor_location = input_widget.document.end
        input_widget._update_vim_mode_display()

    def on_single_line_vim_text_area_submitted(
        self, event: SingleLineVimTextArea.Submitted
    ) -> None:
        event.stop()
        text = event.value.strip()
        if not text:
            self.dismiss(_WaitSpecInputResult(None))
            return
        try:
            self.dismiss(_WaitSpecInputResult(_canonical_wait_spec(text)))
        except WaitSpecError as exc:
            self.query_one("#approve-wait-error", Static).update(str(exc))
            self.notify(str(exc), severity="error")

    def action_cancel(self) -> None:
        self.dismiss(None)


@dataclass(frozen=True)
class _CapacityInputResult:
    """Result from the approval capacity editor."""

    capacity: QueueCapacity | None


@dataclass(frozen=True)
class _WeightInputResult:
    weight: float | None


class _QueueInputModal[T](ModalScreen[T | None]):
    """One-line editor shared by the two approval queue settings."""

    BINDINGS = [("escape", "cancel", "Cancel")]
    field: str
    hint: str

    def __init__(self, initial: float | QueueCapacityMultiplier | None = None) -> None:
        super().__init__()
        self.add_class("approval-capacity-input-modal")
        if isinstance(initial, QueueCapacityMultiplier):
            self._initial = str(initial)
        else:
            self._initial = "" if initial is None else display_weight(initial)

    def compose(self) -> ComposeResult:
        prefix = f"approve-{self.field}"
        with Container(id=f"{prefix}-container"):
            yield Static(
                f"[bold cyan]{self.field.title()}[/bold cyan]", id=f"{prefix}-title"
            )
            yield Static(self.hint, id=f"{prefix}-hint")
            yield SingleLineVimTextArea(
                self._initial, placeholder="Default", id=f"{prefix}-input"
            )
            yield Static("", id=f"{prefix}-error")
            yield Static(
                "[green]enter[/green]=Confirm  "
                "[dim]blank clears[/dim]  "
                "[dim]esc esc[/dim]=Cancel",
                id=f"{prefix}-footer",
            )

    def on_mount(self) -> None:
        input_widget = self.query_one(SingleLineVimTextArea)
        input_widget.focus()
        if self._initial:
            input_widget.cursor_location = input_widget.document.end
        input_widget._update_vim_mode_display()

    def _parse(self, text: str) -> T:
        raise NotImplementedError

    def on_single_line_vim_text_area_submitted(
        self, event: SingleLineVimTextArea.Submitted
    ) -> None:
        event.stop()
        try:
            self.dismiss(self._parse(event.value.strip()))
        except ValueError as exc:
            self.query_one(f"#approve-{self.field}-error", Static).update(str(exc))
            self.notify(str(exc), severity="error")

    def action_cancel(self) -> None:
        self.dismiss(None)


class _CapacityInputModal(_QueueInputModal[_CapacityInputResult]):
    field = "capacity"
    hint = (
        "Units, such as 3, or a multiple of this machine's limit, such as 0.6x. "
        "A budget of 1 runs weights of 1 or more alone. Blank keeps queue defaults."
    )

    def _parse(self, text: str) -> _CapacityInputResult:
        return _CapacityInputResult(_canonical_capacity(text or None))


class _WeightInputModal(_QueueInputModal[_WeightInputResult]):
    field = "weight"
    hint = (
        "Units this launch holds while it runs. A planner weighs 1. "
        "Blank uses the default; 0 adds no load."
    )

    def _parse(self, text: str) -> _WeightInputResult:
        return _WeightInputResult(validate_queue_weight(text) if text else None)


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
        planner_action_data: Mapping[str, str] | None = None,
        plan_file: str | None = None,
        planner_llm_provider: str | None = None,
    ) -> None:
        super().__init__()
        self._choice = choice or _choice_from_legacy_flags(commit_plan, run_coder)
        self._coder_prompt = coder_prompt
        self._coder_model = coder_model
        self._wait_spec = _canonical_wait_spec(wait_spec)
        self._capacity = _canonical_capacity(capacity)
        self._weight = validate_queue_weight(weight) if weight is not None else None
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

            yield Static(
                "Capacity:",
                classes="approve-options-capacity-label",
            )
            yield Static(
                _format_capacity_display(
                    self._capacity, self._weight_preview(), self._machine_limit
                ),
                id="approval-capacity-display",
            )
            yield Static("Weight:", classes="approve-options-capacity-label")
            yield Static(self._weight_preview().label, id="approval-weight-display")

            yield Static("Additional prompt:", classes="approve-options-prompt-label")
            yield Static(_short_display(self._coder_prompt), id="coder-prompt-display")

            yield Static(
                "[green]enter[/green]=Choose  "
                "[green]a/t/e/l[/green]=Action  "
                "[magenta]m[/magenta]=Model  "
                "[magenta]p[/magenta]=Prompt\n"
                "[magenta]w[/magenta]=Wait  "
                "[magenta]c[/magenta]=Capacity  "
                "[magenta]W[/magenta]=Weight  "
                "[dim]ctrl+n/p[/dim]=Next/Prev  "
                "[dim]q/esc[/dim]=Back",
                id="approve-options-footer",
            )

    def on_mount(self) -> None:
        self._refresh_choice_rows()
        self.run_worker(self._load_queue_defaults())

    async def _load_queue_defaults(self) -> None:
        def load() -> tuple[tuple[WeightPreview, WeightPreview], int | None]:
            from sase.config.core import get_max_running_agents

            defaults = weight_defaults(
                self._planner_action_data, self._coder_prompt, self._plan_file
            )
            try:
                limit = get_max_running_agents()
            except Exception:
                # The preview is optional. Admission reads the live limit again.
                return defaults, None
            return defaults, limit

        self._defaults, self._machine_limit = await asyncio.to_thread(load)
        if self.is_mounted:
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

    def _update_queue_display(self) -> None:
        preview = self._weight_preview()
        self.query_one("#approval-weight-display", Static).update(preview.label)
        self.query_one("#approval-capacity-display", Static).update(
            _format_capacity_display(self._capacity, preview, self._machine_limit)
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
        return _model_display_label(
            self._coder_model,
            self._choice,
            plan_file=self._plan_file,
        )

    def _update_model_display(self) -> None:
        """Refresh the model display label."""
        model_display = self.query_one("#coder-model-display", Static)
        model_display.update(self._model_display_label())

    def _wait_display_label(self) -> str:
        return _short_display(_format_wait_display(self._wait_spec))

    def _update_wait_display(self) -> None:
        wait_display = self.query_one("#approval-wait-display", Static)
        wait_display.update(self._wait_display_label())

    def action_edit_wait(self) -> None:
        """Open the approval wait-spec editor."""

        def on_wait_dismiss(result: _WaitSpecInputResult | None) -> None:
            if result is None:
                return
            self._wait_spec = result.wait_spec
            self._update_wait_display()

        self.app.push_screen(
            _WaitSpecInputModal(self._wait_spec),
            on_wait_dismiss,
        )

    def action_edit_capacity(self) -> None:
        """Open the capacity editor for the selected approval."""

        def on_capacity_dismiss(result: _CapacityInputResult | None) -> None:
            if result is None:
                return
            self._capacity = result.capacity
            self._update_queue_display()

        self.app.push_screen(
            _CapacityInputModal(self._capacity),
            on_capacity_dismiss,
        )

    def action_edit_weight(self) -> None:
        """Edit the load held by the coder or each epic worker."""

        def on_weight_dismiss(result: _WeightInputResult | None) -> None:
            if result is not None:
                self._weight = result.weight
                self._update_queue_display()

        self.app.push_screen(_WeightInputModal(self._weight), on_weight_dismiss)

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
            )
        )


def _format_wait_display(wait_spec: str | None) -> str | None:
    """Render the compact Wait-for row, marking turn entries as ``(turn)``."""
    if not wait_spec:
        return None
    try:
        parsed = parse_wait_spec(wait_spec)
    except WaitSpecError:
        return wait_spec
    if not parsed.turn_target_agents:
        return wait_spec
    turn_set = set(parsed.turn_target_agents)
    agent_set = set(parsed.agents)
    parts = [agent for agent in parsed.agents if agent not in turn_set]
    parts.extend(f"{agent} (turn)" for agent in parsed.agents if agent in turn_set)
    parts.extend(
        f"{agent} (turn)"
        for agent in parsed.turn_target_agents
        if agent not in agent_set
    )
    parts.extend(f"bead={bead_id}" for bead_id in parsed.beads)
    parts.extend(f"hood={hood}" for hood in parsed.hoods)
    return ",".join(parts)


def _choice_from_legacy_flags(
    commit_plan: bool,
    run_coder: bool,  # noqa: ARG001 - kept to accept old caller state.
) -> PlanApprovalChoice:
    """Map old switch state to the closest explicit custom action."""
    return "tale" if commit_plan else "approve"


CustomApprovalModal = ApproveOptionsModal
CustomApprovalResult = ApproveOptionsResult
CustomApprovalEditPrompt = ApproveOptionsEditPrompt
