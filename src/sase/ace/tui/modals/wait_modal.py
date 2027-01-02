"""Wait modal for sase's TUI."""

from __future__ import annotations

from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container
from textual.widgets import Input, Label, OptionList, Static

from .wait_modal_beads import BeadsValidation, validate_beads_selection
from .wait_modal_completion import WaitModalCompletionScreen
from .wait_modal_types import WaitAgentCandidate, WaitModalResult
from .wait_modal_values import (
    CapacityValidation,
    PriorityValidation,
    TimeValidation,
    active_fragment as _active_fragment,
    parse_agents_field,
    parse_beads_value,
    prefill_time_token as _prefill_time_token,
    replace_active_fragment as _replace_active_fragment,
    validate_capacity_token as _validate_capacity_token,
    validate_priority_token as _validate_priority_token,
    validate_time_token as _validate_time_token,
)
from .wait_modal_widgets import (
    AgentCompletionList,
    BeadCompletionList,
    UrgencyCompletionList,
    WaitInput,
    candidate_option as _candidate_option,
)


class WaitModal(WaitModalCompletionScreen):
    """Modal for changing an agent wait spec."""

    BINDINGS = [
        ("escape", "cancel", "Cancel"),
        ("ctrl+r", "run_now", "Run now"),
        ("tab", "accept_completion", "Complete"),
        ("down", "next_candidate", "Next"),
        ("up", "prev_candidate", "Previous"),
        ("ctrl+n", "next_candidate", "Next"),
        ("ctrl+p", "prev_candidate", "Previous"),
        Binding("ctrl+j", "next_field", "Next Field", priority=True),
        Binding("ctrl+k", "prev_field", "Prev Field", priority=True),
    ]

    _TIME_CLASSES = ("wait-time-neutral", "wait-time-valid", "wait-time-error")
    _FIELD_INPUT_IDS = (
        "agents-input",
        "follow-epics-toggle",
        "beads-input",
        "time-input",
        "urgency-input",
        "capacity-input",
        "priority-input",
    )
    _COMPLETION_OWNER_IDS = {
        "agent-completion": "agents-input",
        "bead-completion": "beads-input",
        "urgency-completion": "urgency-input",
    }

    def compose(self) -> ComposeResult:
        """Compose the modal layout."""
        from sase.core.wait_epic_follow_view import follow_toggle_label
        from sase.wait_spec import format_wait_spec, wait_spec_from_name_lists

        turn_set = set(self._current_turn_target_agents)
        session_names = [
            name for name in self._current_waiting_for if name not in turn_set
        ]
        spec = wait_spec_from_name_lists(
            agents=list(session_names),
            turn_agents=list(self._current_turn_target_agents),
        )
        self._agent_prefill = (
            format_wait_spec(spec).replace(",", ", ") if spec is not None else ""
        )
        with Container(id="wait-modal-body"):
            yield Label("Wait", id="modal-title")
            yield Static(
                "Wait for agents, beads, a time floor, and/or a runner-capacity budget.",
                id="wait-modal-summary",
            )
            yield Label("Agents", classes="wait-field-label")
            yield WaitInput(
                value=self._agent_prefill,
                placeholder="agent, turn=other",
                id="agents-input",
            )
            yield AgentCompletionList(id="agent-completion")
            yield Static(
                follow_toggle_label(self._follow_mode),
                id="follow-epics-toggle",
            )
            yield Label("Beads", classes="wait-field-label")
            yield WaitInput(
                value=self._bead_prefill,
                placeholder="bead-1, bead-2",
                id="beads-input",
            )
            yield BeadCompletionList(id="bead-completion")
            yield Static("", id="beads-preview")
            yield Label("Time", classes="wait-field-label")
            yield WaitInput(
                value=self._time_prefill,
                placeholder="5m, 1h30m, 2d, 1430",
                id="time-input",
            )
            yield Static("", id="time-preview")
            with Container(id="urgency-section"):
                yield Label("Urgency", classes="wait-field-label")
                yield WaitInput(
                    value=(
                        ""
                        if self._current_urgency is None
                        else str(self._current_urgency)
                    ),
                    placeholder="level number",
                    id="urgency-input",
                )
                yield UrgencyCompletionList(id="urgency-completion")
                yield Static("", id="urgency-preview")
            yield Label("Capacity", classes="wait-field-label")
            yield WaitInput(
                value=self._capacity_prefill,
                placeholder="20, 0.6x, or 3/4",
                id="capacity-input",
            )
            yield Static("", id="capacity-preview")
            yield Label("Priority", classes="wait-field-label")
            yield WaitInput(
                value=self._priority_prefill,
                placeholder="10",
                id="priority-input",
            )
            yield Static("", id="priority-preview")
            yield Static(self._footer_text(), id="wait-footer")

    def on_mount(self) -> None:
        """Focus the agents field, initialize live state, and load the lists."""
        self.query_one("#urgency-section", Container).display = False
        self._refresh_completion()
        self._refresh_bead_completion()
        self._update_time_preview()
        self._update_capacity_preview()
        self._update_priority_preview()
        self._update_beads_preview()
        self._apply_active_completion_visibility()
        try:
            toggle = self.query_one("#follow-epics-toggle", Static)
            toggle.can_focus = True
        except Exception:  # noqa: BLE001 - row styling only.
            pass
        self._refresh_follow_row()
        agents_input = self.query_one("#agents-input", WaitInput)
        agents_input.focus()
        agents_input.cursor_position = len(agents_input.value)
        self.call_after_refresh(self._scroll_body_home)
        self._bead_catalog_worker = self.run_worker(
            self._load_bead_catalog, thread=True, exclusive=True
        )
        self._start_urgency_worker()

    def _scroll_body_home(self) -> None:
        """Keep the title in view even though focusing a field can autoscroll."""
        self.query_one("#wait-modal-body", Container).scroll_home(animate=False)

    def on_key(self, event: events.Key) -> None:
        """Keep completion keys local to the modal."""
        if event.key == "space":
            focused = self.focused
            if focused is not None and getattr(focused, "id", None) == (
                "follow-epics-toggle"
            ):
                self._cycle_follow_mode()
                event.prevent_default()
                event.stop()
                return
        if event.key != "enter":
            return
        focused = self.focused
        if focused is not None and getattr(focused, "id", None) == (
            "follow-epics-toggle"
        ):
            self._apply()
            event.prevent_default()
            event.stop()
            return
        if isinstance(self.focused, AgentCompletionList):
            self._accept_highlighted_candidate()
            event.prevent_default()
            event.stop()
        elif isinstance(self.focused, BeadCompletionList):
            self._accept_highlighted_bead_candidate()
            event.prevent_default()
            event.stop()
        elif isinstance(self.focused, UrgencyCompletionList):
            self._accept_highlighted_urgency()
            event.prevent_default()
            event.stop()

    def on_descendant_focus(self, event: events.DescendantFocus) -> None:
        """Track which completion field last had focus."""
        widget_id = getattr(event.widget, "id", None)
        if widget_id == "agents-input":
            self._set_active_completion("agents")
        elif widget_id == "beads-input":
            self._set_active_completion("beads")
        elif widget_id == "urgency-input":
            self._set_active_completion("urgency")
            self.call_after_refresh(self._show_urgency_section)
        elif widget_id == "capacity-input":
            # A populated completion list can leave just the input visible.
            self.query_one("#capacity-preview", Static).scroll_visible(animate=False)

    def _show_urgency_section(self) -> None:
        """Keep the levels in view, which can open below a short screen."""
        self.query_one("#urgency-section", Container).scroll_visible(animate=False)

    def on_input_changed(self, event: Input.Changed) -> None:
        """Refresh completions and live validation as inputs change."""
        if event.input.id == "agents-input":
            self._refresh_completion()
            self._refresh_follow_row()
            return
        if event.input.id == "beads-input":
            self._bead_guard_armed = False
            self._refresh_bead_completion()
            self._update_beads_preview()
            self._update_footer()
            return
        if event.input.id == "time-input":
            self._update_time_preview()
            return
        if event.input.id == "urgency-input":
            self._urgency_changed()
            return
        if event.input.id == "capacity-input":
            self._update_capacity_preview()
            return
        if event.input.id == "priority-input":
            self._update_priority_preview()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Handle Enter in any input."""
        event.stop()
        if event.input.id == "agents-input" and _active_fragment(event.value):
            if self._accept_highlighted_candidate():
                return
        elif event.input.id == "beads-input" and _active_fragment(event.value):
            if self._accept_highlighted_bead_candidate():
                return
        self._apply()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        """Accept a completion row from whichever list it belongs to."""
        if event.option_list.id == "agent-completion":
            self._accept_candidate_index(event.option_index)
        elif event.option_list.id == "bead-completion":
            self._accept_bead_candidate_index(event.option_index)
        elif event.option_list.id == "urgency-completion":
            self._accept_urgency_index(event.option_index)

    def on_option_list_option_highlighted(
        self, event: OptionList.OptionHighlighted
    ) -> None:
        """Suppress programmatic completion highlight echoes."""
        if event.option_list.id == "agent-completion" and self._programmatic_highlight:
            event.stop()
        elif (
            event.option_list.id == "bead-completion"
            and self._programmatic_bead_highlight
        ):
            event.stop()

    def action_cancel(self) -> None:
        """Cancel the modal."""
        self.dismiss(None)

    def action_run_now(self) -> None:
        """Dismiss with an explicit run-now result."""
        self.dismiss(
            WaitModalResult(
                agents=[],
                time_token=None,
                beads=[],
                run_now=True,
                follow_mode="off",
                epic_follow_agents=(),
            )
        )

    def action_accept_completion(self) -> None:
        """Accept the highlighted completion, if any, else move focus."""
        accept = {
            "agents": self._accept_highlighted_candidate,
            "beads": self._accept_highlighted_bead_candidate,
            "urgency": self._accept_highlighted_urgency,
        }[self._active_completion]
        if not accept():
            self.focus_next()

    def action_next_candidate(self) -> None:
        """Move to the next completion candidate in the active list."""
        option_list = self._active_completion_list()
        if option_list.option_count:
            option_list.action_cursor_down()

    def action_prev_candidate(self) -> None:
        """Move to the previous completion candidate in the active list."""
        option_list = self._active_completion_list()
        if option_list.option_count:
            option_list.action_cursor_up()

    def action_next_field(self) -> None:
        """Focus the next wait form field."""
        self._focus_field_by_offset(1)

    def action_prev_field(self) -> None:
        """Focus the previous wait form field."""
        self._focus_field_by_offset(-1)

    def _focus_field_by_offset(self, offset: int) -> None:
        """Focus a wait field by offset from the currently focused field."""
        focused_index = self._focused_field_index()
        if focused_index is None:
            target_index = 0 if offset > 0 else len(self._FIELD_INPUT_IDS) - 1
        else:
            target_index = (focused_index + offset) % len(self._FIELD_INPUT_IDS)
        target_id = self._FIELD_INPUT_IDS[target_index]
        if target_id == "urgency-input" and not self._has_urgency:
            target_id = self._FIELD_INPUT_IDS[target_index + offset]
        if target_id == "follow-epics-toggle":
            try:
                toggle = self.query_one("#follow-epics-toggle", Static)
                toggle.focus()
            except Exception:  # noqa: BLE001 - focus best effort.
                pass
            return
        target_input = self.query_one(
            f"#{target_id}",
            WaitInput,
        )
        target_input.focus()
        target_input.cursor_position = len(target_input.value)

    def _focused_field_index(self) -> int | None:
        """Return the field-ring index for the currently focused widget."""
        focused = self.focused
        focused_id = focused.id if focused is not None else None
        if focused_id in self._COMPLETION_OWNER_IDS:
            focused_id = self._COMPLETION_OWNER_IDS[focused_id]
        if focused_id in self._FIELD_INPUT_IDS:
            return self._FIELD_INPUT_IDS.index(focused_id)
        return None

    def _footer_text(self) -> str:
        if self._bead_guard_armed:
            return "enter again to wait on unverified beads | esc cancel"
        footer = "enter apply | tab complete | ^j/^k field | ^r run now | esc cancel"
        if self._is_running:
            footer = f"{footer} | active agents restart"
        return footer

    def _update_footer(self) -> None:
        self.query_one("#wait-footer", Static).update(self._footer_text())

    def _apply_validation_preview(
        self,
        preview_id: str,
        message: str,
        css_class: str,
    ) -> None:
        preview = self.query_one(preview_id, Static)
        preview.update(message)
        for old_class in self._TIME_CLASSES:
            preview.remove_class(old_class)
        preview.add_class(css_class)

    def _update_time_preview(self) -> TimeValidation:
        """Update the time preview label and return the current validation state."""
        validation = _validate_time_token(
            self.query_one("#time-input", WaitInput).value
        )
        self._apply_validation_preview(
            "#time-preview", validation.message, validation.css_class
        )
        return validation

    def _update_capacity_preview(self) -> CapacityValidation:
        """Update runner-capacity budget preview and return validation state."""
        validation = _validate_capacity_token(
            self.query_one("#capacity-input", WaitInput).value,
            self._runner_effective_limit,
        )
        self._apply_validation_preview(
            "#capacity-preview",
            self._unset_hint(validation, "capacity") or validation.message,
            validation.css_class,
        )
        return validation

    def _update_priority_preview(self) -> PriorityValidation:
        """Update runner-priority preview and return validation state."""
        validation = _validate_priority_token(
            self.query_one("#priority-input", WaitInput).value
        )
        self._apply_validation_preview(
            "#priority-preview",
            self._unset_hint(validation, "priority") or validation.message,
            validation.css_class,
        )
        return validation

    def _unset_hint(
        self, validation: CapacityValidation | PriorityValidation, name: str
    ) -> str | None:
        """Say what an empty field takes from the chosen urgency level."""
        neutral = validation.css_class == "wait-time-neutral"
        return self._level_hint(name) if neutral else None

    def _update_beads_preview(self) -> BeadsValidation:
        """Update the beads preview label and return the current validation state."""
        bead_ids = parse_beads_value(self.query_one("#beads-input", WaitInput).value)
        validation = validate_beads_selection(
            self._bead_catalog,
            bead_ids,
            own_bead_ids=self._own_bead_ids,
            project_label=self._project_label,
        )
        self._apply_validation_preview(
            "#beads-preview", validation.message, validation.css_class
        )
        return validation

    def _apply(self) -> None:
        """Validate and dismiss with a structured wait result."""
        validation = self._update_time_preview()
        if not validation.valid:
            self.query_one("#time-input", WaitInput).focus()
            return
        urgency_validation = self._update_urgency_preview()
        if not urgency_validation.valid:
            self.query_one("#urgency-input", WaitInput).focus()
            return
        capacity_validation = self._update_capacity_preview()
        if not capacity_validation.valid:
            self.query_one("#capacity-input", WaitInput).focus()
            return
        priority_validation = self._update_priority_preview()
        if not priority_validation.valid:
            self.query_one("#priority-input", WaitInput).focus()
            return

        beads_validation = self._update_beads_preview()
        if beads_validation.guard_armed and not self._bead_guard_armed:
            self._bead_guard_armed = True
            self.query_one("#beads-input", WaitInput).focus()
            self._update_footer()
            return

        from sase.wait_spec import WaitSpecError

        try:
            session_agents, turn_agents = parse_agents_field(
                self.query_one("#agents-input", WaitInput).value
            )
        except WaitSpecError as exc:
            self.notify(str(exc), severity="error")
            self.query_one("#agents-input", WaitInput).focus()
            return
        agents = list(session_agents)
        agents.extend(name for name in turn_agents if name not in session_agents)
        beads = beads_validation.bead_ids
        hoods = list(self._current_waiting_for_hoods)
        from sase.core.wait_epic_follow_view import resolve_epic_follow_agents

        if self._follow_disabled_reason():
            follow_mode = "off"
        else:
            follow_mode = self._follow_mode
        epic_follow = resolve_epic_follow_agents(
            [name for name in agents if name not in set(turn_agents)],
            follow_mode,
            self._current_wait_for_epics_of,
        )
        update_urgency = urgency_validation.level != self._current_urgency
        run_now = (
            not update_urgency
            and not agents
            and not beads
            and not hoods
            and validation.token is None
            and capacity_validation.value is None
            and capacity_validation.multiplier is None
            and priority_validation.value is None
        )
        self.dismiss(
            WaitModalResult(
                agents=agents,
                time_token=validation.token,
                capacity=capacity_validation.value,
                priority=priority_validation.value,
                update_priority=(
                    priority_validation.value != self._current_wait_priority
                ),
                beads=beads,
                hoods=hoods,
                run_now=run_now,
                capacity_multiplier=capacity_validation.multiplier,
                follow_mode=follow_mode,
                epic_follow_agents=tuple(epic_follow),
                turn_agents=list(turn_agents),
                urgency=urgency_validation.level,
                update_urgency=update_urgency,
                urgency_only=update_urgency and self._only_urgency_changed(),
            )
        )

    def _only_urgency_changed(self) -> bool:
        """Return whether every other field is as it was, or cleared by the level."""
        if self._follow_mode != self._initial_follow_mode:
            return False
        typed = (
            self.query_one("#capacity-input", WaitInput).value.strip(),
            self.query_one("#priority-input", WaitInput).value.strip(),
        )
        kept = typed == (self._capacity_prefill, self._priority_prefill)
        cleared = self._seen_urgency is not None and typed == ("", "")
        return (kept or cleared) and all(
            self.query_one(f"#{widget_id}", WaitInput).value == prefill
            for widget_id, prefill in (
                ("agents-input", self._agent_prefill),
                ("beads-input", self._bead_prefill),
                ("time-input", self._time_prefill),
            )
        )


__all__ = ["WaitAgentCandidate", "WaitModal", "WaitModalResult"]
