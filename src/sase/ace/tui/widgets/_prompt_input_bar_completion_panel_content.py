"""Row-body rendering for the prompt completion panel."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from rich.text import Text

from sase.ace.tui.agent_completion import AgentCompletionCandidate
from sase.ace.tui.models.tribe_display import named_tribe_identity_colors
from sase.ace.tui.widgets._completion_accept_hints import (
    NO_ACCEPT_HINTS,
    CompletionAcceptHints,
)
from sase.ace.tui.widgets._prompt_input_bar_completion_panel_kinds import (
    CompletionPanelKinds,
)
from sase.ace.tui.widgets._next_word_rows import (
    append_next_word_completion_row,
    next_word_label_width,
)
from sase.ace.tui.widgets._prompt_input_bar_completion_rows import (
    JinjaRowStyles,
    append_agent_completion_row,
    append_artifact_ref_completion_row,
    append_at_reference_group_rule,
    append_directive_arg_completion_row,
    append_directive_completion_row,
    append_finalizer_completion_row,
    append_history_word_completion_row,
    append_jinja_completion_row,
    append_macro_arg_value_completion_row,
    append_model_completion_row,
    append_model_shortcut_completion_row,
    append_placeholder_completion_row,
    append_prompt_word_completion_row,
    append_vcs_project_completion_row,
    append_vcs_ref_completion_row,
    append_vcs_repo_completion_row,
    append_macro_arg_name_completion_row,
    append_macro_completion_row,
    artifact_ref_kind_label_width,
    finalizer_completion_column_widths,
    history_word_label_width,
    jinja_badge_width,
    jinja_label_width,
    macro_arg_value_label_width,
    model_completion_column_widths,
    placeholder_label_width,
    vcs_project_label_width,
    vcs_ref_label_width,
    vcs_repo_label_width,
    macro_arg_name_label_width,
)
from sase.ace.tui.widgets.artifact_ref_completion import (
    AtReferenceFileCompletionMetadata,
)
from sase.ace.tui.widgets.directive_completion import (
    FinalizerCompletionMetadata,
    ModelCompletionMetadata,
)
from sase.ace.tui.widgets.file_completion import CompletionCandidate

_INCLUDED_MARK = "✓ "


@dataclass(frozen=True)
class _RowLayout:
    """Per-menu column widths and palettes shared by every visible row."""

    vcs_project: int
    vcs_ref: int
    vcs_repo: int
    model: tuple[int, int]
    finalizer: tuple[int, int]
    artifact_kind: int
    history_word: int
    next_word: int
    placeholder: int
    macro_arg_name: int
    macro_arg_value: int
    jinja_name: int
    jinja_badge: int
    tribe_colors: dict[str, str] | None


def build_completion_panel_content(
    kinds: CompletionPanelKinds,
    visible: list[CompletionCandidate],
    *,
    token: str = "",
    total: int,
    selected_index: int,
    scroll_offset: int,
    group_rule: bool,
    group_directory: str,
    inner_width: int,
    accept_hints: CompletionAcceptHints = NO_ACCEPT_HINTS,
    word_ranking_signals: bool = True,
    placeholder_ranking_signals: bool = True,
    jinja_styles: JinjaRowStyles | None = None,
) -> Text:
    """Render the panel body for the *visible* slice of a completion menu.

    Args:
        kinds: Provider flags for the open menu.
        visible: Candidates inside the current scroll window.
        total: Number of candidates before the window was applied.
        selected_index: Highlighted index into the full candidate list.
        scroll_offset: Index of the first visible entry.
        group_rule: True when a group rule line separates the ``@`` menu's
            artifact and file groups, claiming one of the panel's lines.
        group_directory: Resolved directory named by an ``@`` group rule.
        inner_width: Content width available inside the panel border.
        accept_hints: When set, a narrow column marks the rows the prompt
            already picks.
        word_ranking_signals: Whether history-word rows render their score
            meter and reason chip.
        placeholder_ranking_signals: Whether saved placeholder rows render
            their score meter and reason chip.
    """
    layout = _row_layout(kinds, visible)
    if accept_hints:
        inner_width = max(0, inner_width - len(_INCLUDED_MARK))
    content = Text()
    group_rule_drawn = False
    for i, candidate in enumerate(visible):
        is_selected = scroll_offset + i == selected_index

        if (
            kinds.artifact_ref
            and group_rule
            and not group_rule_drawn
            and isinstance(candidate.metadata, AtReferenceFileCompletionMetadata)
        ):
            append_at_reference_group_rule(content, group_directory, inner_width)
            content.append("\n")
            group_rule_drawn = True

        if is_selected:
            content.append("▸ ", style="bold")
        else:
            content.append("  ")
        if accept_hints:
            included = candidate.insertion in accept_hints.included
            content.append(_INCLUDED_MARK if included else "  ", style="dim")

        _append_candidate_row(
            content,
            candidate,
            is_selected,
            kinds=kinds,
            layout=layout,
            token=token,
            inner_width=inner_width,
            word_ranking_signals=word_ranking_signals,
            placeholder_ranking_signals=placeholder_ranking_signals,
            jinja_styles=jinja_styles,
        )

        if i < len(visible) - 1:
            content.append("\n")

    if kinds.artifact_ref and group_rule and not group_rule_drawn:
        if content:
            content.append("\n")
        append_at_reference_group_rule(content, group_directory, inner_width)

    remaining = total - (scroll_offset + len(visible))
    if remaining > 0:
        content.append(f"\n  ↓ {remaining} more…", style="dim")
    return content


def _row_layout(
    kinds: CompletionPanelKinds,
    visible: list[CompletionCandidate],
) -> _RowLayout:
    """Measure the columns every visible row of this menu must align to."""
    return _RowLayout(
        vcs_project=_max_label_width(
            visible, vcs_project_label_width, kinds.vcs_project
        ),
        vcs_ref=_max_label_width(visible, vcs_ref_label_width, kinds.vcs_ref),
        vcs_repo=_max_label_width(visible, vcs_repo_label_width, kinds.vcs_repo),
        model=(model_completion_column_widths(visible) if kinds.model else (0, 0)),
        finalizer=(
            finalizer_completion_column_widths(visible) if kinds.finalizer else (0, 0)
        ),
        artifact_kind=(
            artifact_ref_kind_label_width(visible) if kinds.artifact_ref else 0
        ),
        history_word=_max_label_width(
            visible, history_word_label_width, kinds.history_word
        ),
        next_word=_max_label_width(visible, next_word_label_width, kinds.next_word),
        placeholder=_max_label_width(
            visible, placeholder_label_width, kinds.placeholder
        ),
        macro_arg_name=_max_label_width(
            visible, macro_arg_name_label_width, kinds.macro_arg_name
        ),
        macro_arg_value=_max_label_width(
            visible, macro_arg_value_label_width, kinds.macro_arg_value
        ),
        jinja_name=_max_label_width(visible, jinja_label_width, kinds.jinja),
        jinja_badge=_max_label_width(visible, jinja_badge_width, kinds.jinja),
        tribe_colors=_tribe_colors(kinds, visible),
    )


def _max_label_width(
    visible: list[CompletionCandidate],
    measure: Callable[[CompletionCandidate], int],
    enabled: bool,
) -> int:
    if not enabled:
        return 0
    return max((measure(candidate) for candidate in visible), default=0)


def _tribe_colors(
    kinds: CompletionPanelKinds,
    visible: list[CompletionCandidate],
) -> dict[str, str] | None:
    if not (kinds.directive_arg_agent or kinds.macro_arg_agent):
        return None
    return named_tribe_identity_colors(
        {
            metadata.name.removeprefix("@")
            for candidate in visible
            if isinstance(
                (metadata := candidate.metadata),
                AgentCompletionCandidate,
            )
            and metadata.kind == "tribe"
        }
    )


def _append_candidate_row(
    content: Text,
    candidate: CompletionCandidate,
    is_selected: bool,
    *,
    kinds: CompletionPanelKinds,
    layout: _RowLayout,
    token: str,
    inner_width: int,
    word_ranking_signals: bool = True,
    placeholder_ranking_signals: bool = True,
    jinja_styles: JinjaRowStyles | None = None,
) -> None:
    """Append the provider-specific rendering of a single candidate."""
    if kinds.macro:
        append_macro_completion_row(content, candidate, is_selected)
    elif kinds.directive:
        append_directive_completion_row(content, candidate, is_selected)
    elif kinds.model_alias:
        if isinstance(candidate.metadata, ModelCompletionMetadata):
            append_model_completion_row(
                content,
                candidate,
                is_selected,
                layout.model,
                match_query=token,
                available_width=max(0, inner_width - 2),
            )
        else:
            content.append(candidate.display, style="dim")
    elif kinds.model_explicit:
        if isinstance(candidate.metadata, ModelCompletionMetadata):
            append_model_shortcut_completion_row(
                content,
                candidate,
                is_selected,
                layout.model,
                match_query=token,
                available_width=max(0, inner_width - 2),
            )
        else:
            content.append(candidate.display, style="dim")
    elif kinds.directive_arg:
        if isinstance(candidate.metadata, ModelCompletionMetadata):
            append_model_completion_row(
                content,
                candidate,
                is_selected,
                layout.model,
            )
        elif isinstance(candidate.metadata, FinalizerCompletionMetadata):
            append_finalizer_completion_row(
                content,
                candidate,
                is_selected,
                layout.finalizer,
            )
        else:
            append_directive_arg_completion_row(
                content,
                candidate,
                is_selected,
                tribe_colors=layout.tribe_colors,
                model_widths=layout.model,
                finalizer_widths=layout.finalizer,
                inner_width=inner_width,
            )
    elif kinds.macro_arg_agent:
        append_agent_completion_row(
            content,
            candidate,
            is_selected,
            tribe_colors=layout.tribe_colors,
            inner_width=inner_width,
        )
    elif kinds.macro_arg_model:
        if kinds.macro_arg_model_effort:
            append_directive_arg_completion_row(
                content,
                candidate,
                is_selected,
                inner_width=inner_width,
            )
        elif isinstance(candidate.metadata, ModelCompletionMetadata):
            append_model_completion_row(
                content,
                candidate,
                is_selected,
                layout.model,
            )
        else:
            content.append(candidate.display, style="dim")
    elif kinds.vcs_project:
        append_vcs_project_completion_row(
            content,
            candidate,
            is_selected,
            layout.vcs_project,
        )
    elif kinds.vcs_ref:
        append_vcs_ref_completion_row(content, candidate, is_selected, layout.vcs_ref)
    elif kinds.vcs_repo:
        append_vcs_repo_completion_row(content, candidate, is_selected, layout.vcs_repo)
    elif kinds.artifact_ref:
        append_artifact_ref_completion_row(
            content,
            candidate,
            is_selected,
            layout.artifact_kind,
            inner_width,
        )
    elif kinds.macro_arg_name:
        append_macro_arg_name_completion_row(
            content,
            candidate,
            is_selected,
            label_width=layout.macro_arg_name,
            inner_width=inner_width,
        )
    elif kinds.arg_completion:
        append_macro_arg_value_completion_row(
            content,
            candidate,
            is_selected,
            label_width=layout.macro_arg_value,
            inner_width=inner_width,
        )
    elif kinds.jinja:
        append_jinja_completion_row(
            content,
            candidate,
            is_selected,
            label_width=layout.jinja_name,
            badge_width=layout.jinja_badge,
            inner_width=inner_width,
            styles=jinja_styles,
        )
    elif kinds.placeholder:
        append_placeholder_completion_row(
            content,
            candidate,
            is_selected,
            label_width=layout.placeholder,
            inner_width=inner_width,
            signals_enabled=placeholder_ranking_signals,
        )
    elif kinds.prompt_word:
        append_prompt_word_completion_row(
            content,
            candidate,
            is_selected,
            inner_width=inner_width,
            signals_enabled=word_ranking_signals,
        )
    elif kinds.history_word:
        append_history_word_completion_row(
            content,
            candidate,
            is_selected,
            label_width=layout.history_word,
            inner_width=inner_width,
            signals_enabled=word_ranking_signals,
        )
    elif kinds.next_word:
        append_next_word_completion_row(
            content,
            candidate,
            is_selected,
            label_width=layout.next_word,
            inner_width=inner_width,
        )
    elif candidate.is_dir:
        content.append("\U0001f4c1 ")
        content.append(candidate.display, style="bold cyan" if is_selected else "cyan")
    else:
        content.append("\U0001f4c4 ")
        content.append(candidate.display, style="bold" if is_selected else "")
