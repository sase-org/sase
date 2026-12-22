"""Modal for choosing which tmux workspace to open for an agent.

When the selected Agents-tab row has a visible ``WORKSPACES`` lane in
``SASE CONTEXT``, pressing ``t`` opens this keyboard-first chooser instead of
immediately opening the agent's own workspace. It offers one ``CURRENT`` option
for the agent's own project / Patch workspace plus one ``LINKED`` option
for every unique repository the agent context opened through ``sase repo open``.
A checkout from another workspace names that workspace and is marked read-only.

``m`` marks or unmarks the highlighted target and advances. ``Enter`` opens
every marked target in display order, or the highlighted target when nothing is
marked. A displayed selector key still opens that one row immediately.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.containers import Container
from textual.screen import ModalScreen
from textual.widgets import Label, OptionList, Static
from textual.widgets.option_list import Option

from sase.ace.tui.models.agent import Agent
from sase.ace.tui.opened_workspaces import OpenedWorkspaceDisplayEvent
from sase.project_display_names import humanize_cl_name, project_display_name_for

from .base import OptionListNavigationMixin

# Workspace accent colors mirrored from the WORKSPACES SASE CONTEXT lane so the
# chooser visually echoes the lane that gates it (_agent_context_common.py).
_COLOR_SELECTOR = "bold #D7AF5F"
_COLOR_GLYPH = "bold #FF87D7"
_COLOR_TYPE_CURRENT = "bold #FF87D7"
_COLOR_TYPE_LINKED = "bold #AF87D7"
_COLOR_PRIMARY = "bold #FFAFD7"
_COLOR_PROJECT = "dim #D7AFD7"
_COLOR_PATH = "dim #D7AFD7"
_COLOR_REASON = "dim #D7D7AF"
_COLOR_OBSERVED = "italic #D7D7AF"
_COLOR_ROLE = "italic #AF87FF"
_COLOR_MARKED = "bold #A6E3A1"

_WORKSPACE_GLYPH = "▣"  # ▣ fallback workspace glyph
_PATH_CONNECTOR = "→"  # →

_MAX_LABEL_LEN = 30
_MAX_PROJECT_LEN = 16
_MAX_PATH_LEN = 30
_MAX_REASON_LEN = 28
_MAX_ROLE_LEN = 10

# Selector pool large enough for ``MAX_KEPT_OPENED_WORKSPACES`` (50) plus the
# always-present ``CURRENT`` option, while skipping the keys reserved for modal
# navigation (j/k), mark (m), and cancel (q). Upper-case M stays available.
_RESERVED_LOWER = {"j", "k", "m", "q"}
_RESERVED_UPPER = {"J", "K", "Q"}


@dataclass(frozen=True)
class AgentWorkspaceTmuxChoice:
    """One tmux workspace target offered by :class:`AgentWorkspaceTmuxModal`."""

    kind: str  # "current" or "linked"
    label: str
    window_name: str
    project_name: str | None = None
    workspace_dir: str | None = None
    reason: str = ""
    agent_label: str | None = None
    observed_badge: str = ""


@dataclass(frozen=True)
class AgentWorkspaceTmuxSelection:
    """Normalized chooser result: selected row indexes in display order.

    Cancel is ``None`` on the modal, not an empty ``indexes`` tuple. A quick
    selector, unmarked Enter, and unmarked OptionList activation each yield
    exactly one index. Marked Enter / activation yield every marked index in
    original row order.
    """

    indexes: tuple[int, ...]


def _selector_pool() -> list[str]:
    """Return the ordered single-key selector pool for the chooser."""
    lower = [c for c in "abcdefghijklmnopqrstuvwxyz" if c not in _RESERVED_LOWER]
    digits = list("0123456789")
    upper = [c for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if c not in _RESERVED_UPPER]
    return lower + digits + upper


def _workspace_tmux_selector_keys(count: int) -> list[str]:
    """Return ``count`` quick-select keys that avoid navigation/cancel/mark keys."""
    return _selector_pool()[:count]


def _short_text(value: object, *, max_len: int) -> str:
    text = str(value or "")
    if len(text) <= max_len:
        return text
    if max_len <= 1:
        return text[:max_len]
    return text[: max_len - 1] + "…"


def _linked_window_name(event: OpenedWorkspaceDisplayEvent) -> str:
    """Return the tmux window name for a linked workspace event.

    Prefers the workspace directory basename (e.g. ``sase-core_12``) so sibling
    workspaces stay distinguishable on disk, falling back to the repo name. An
    observed checkout adds its workspace number: opening reuses a window with a
    matching name, and every workspace's clone of a repo has the same basename.
    """
    workspace_dir = (event.workspace_dir or "").rstrip("/")
    name = (Path(workspace_dir).name if workspace_dir else "") or event.name
    if event.observed and event.workspace_num is not None:
        return f"{name}_{event.workspace_num}"
    return name


def build_agent_workspace_tmux_choices(
    agent: Agent,
    events: tuple[OpenedWorkspaceDisplayEvent, ...],
    *,
    current_workspace_dir: str | None = None,
) -> list[AgentWorkspaceTmuxChoice]:
    """Build chooser targets: ``CURRENT`` first, then deduped ``LINKED`` repos.

    Pure and I/O-free: ``events`` are the cached opened-workspace events already
    loaded for the detail panel. Linked repos are deduped by
    ``(name, workspace_dir)`` so an agent-session context yields one option per
    repo destination, keeping the newest event's reason / role label.
    """
    project_name = (
        project_display_name_for(Path(agent.project_file).parent.name)
        if agent.project_file
        else None
    )
    current = AgentWorkspaceTmuxChoice(
        kind="current",
        label=agent.display_name or humanize_cl_name(agent.cl_name) or "workspace",
        window_name="",
        project_name=project_name,
        workspace_dir=current_workspace_dir,
    )
    choices: list[AgentWorkspaceTmuxChoice] = [current]

    seen: set[tuple[str, str]] = set()
    for event in events:
        workspace_dir = (event.workspace_dir or "").rstrip("/")
        if not workspace_dir:
            continue
        dedupe_key = (event.name, workspace_dir)
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        choices.append(
            AgentWorkspaceTmuxChoice(
                kind="linked",
                label=event.name,
                window_name=_linked_window_name(event),
                workspace_dir=workspace_dir,
                reason=event.reason,
                agent_label=event.agent_label,
                observed_badge=event.observed_badge,
            )
        )
    return choices


def _agent_workspace_tmux_option_text(
    selector: str | None,
    choice: AgentWorkspaceTmuxChoice,
    *,
    marked: bool = False,
) -> Text:
    """Render one workspace choice as compact OptionList text."""
    text = Text()
    if selector is None:
        text.append("   ", style="dim")
    else:
        text.append(f"{selector}  ", style=_COLOR_SELECTOR)

    marker = "[x] " if marked else "    "
    text.append(marker, style=_COLOR_MARKED if marked else "dim")

    text.append(f"{_WORKSPACE_GLYPH} ", style=_COLOR_GLYPH)

    if choice.kind == "current":
        text.append("CURRENT", style=_COLOR_TYPE_CURRENT)
    else:
        text.append("LINKED ", style=_COLOR_TYPE_LINKED)
    text.append("  ")

    text.append(
        _short_text(choice.label, max_len=_MAX_LABEL_LEN),
        style=_COLOR_PRIMARY,
    )

    if choice.kind == "current" and choice.project_name:
        text.append("  · ")
        text.append(
            _short_text(choice.project_name, max_len=_MAX_PROJECT_LEN),
            style=_COLOR_PROJECT,
        )

    if choice.observed_badge:
        text.append(f"  {choice.observed_badge}", style=_COLOR_OBSERVED)

    if choice.workspace_dir:
        text.append(f"  {_PATH_CONNECTOR} ")
        text.append(
            _short_text(_compact_path(choice.workspace_dir), max_len=_MAX_PATH_LEN),
            style=_COLOR_PATH,
        )

    if choice.agent_label:
        text.append("  ")
        text.append(
            _short_text(choice.agent_label, max_len=_MAX_ROLE_LEN),
            style=_COLOR_ROLE,
        )

    if choice.reason:
        text.append("  · ")
        text.append(
            _short_text(choice.reason, max_len=_MAX_REASON_LEN),
            style=_COLOR_REASON,
        )
    return text


def _compact_path(path: str) -> str:
    """Return a home-relative display for ``path`` when possible."""
    try:
        home = str(Path.home())
    except (OSError, RuntimeError):
        home = ""
    if home and path.startswith(home):
        return "~" + path[len(home) :]
    return path


class AgentWorkspaceTmuxModal(
    OptionListNavigationMixin,
    ModalScreen[AgentWorkspaceTmuxSelection | None],
):
    """Keyboard-first chooser for an agent's tmux workspace targets."""

    _option_list_id = "agent-workspace-tmux-list"
    BINDINGS = [
        *OptionListNavigationMixin.NAVIGATION_BINDINGS,
        ("m", "toggle_mark", "Mark"),
        ("enter", "select_highlighted", "Open"),
    ]

    def __init__(self, choices: list[AgentWorkspaceTmuxChoice]) -> None:
        super().__init__()
        self._choices = choices
        selectors = _workspace_tmux_selector_keys(len(choices))
        self._selector_by_index = selectors
        self._index_by_selector = {key: index for index, key in enumerate(selectors)}
        self._marked_indexes: set[int] = set()

    def compose(self) -> ComposeResult:
        with Container(id="agent-workspace-tmux-container"):
            yield Label(self._title_text(), id="agent-workspace-tmux-title")
            yield OptionList(*self._create_options(), id=self._option_list_id)
            yield Static(self._hint_text(), id="agent-workspace-tmux-hints")

    def _title_text(self) -> str:
        count = len(self._choices)
        plural = "" if count == 1 else "s"
        return f"Tmux Workspace · {count} target{plural}"

    def _hint_text(self) -> str:
        base = "a-z/0-9 select  enter open  m mark  j/k move  q/esc close"
        mark_count = len(self._marked_indexes)
        if mark_count:
            return f"{base}  marked: {mark_count}"
        return base

    def _create_options(self) -> list[Option]:
        options: list[Option] = []
        for index, choice in enumerate(self._choices):
            selector = (
                self._selector_by_index[index]
                if index < len(self._selector_by_index)
                else None
            )
            options.append(
                Option(
                    _agent_workspace_tmux_option_text(
                        selector,
                        choice,
                        marked=index in self._marked_indexes,
                    ),
                    id=str(index),
                )
            )
        return options

    def on_mount(self) -> None:
        self.query_one(f"#{self._option_list_id}", OptionList).focus()

    def on_key(self, event: events.Key) -> None:
        if event.key not in self._index_by_selector:
            return
        self.dismiss(
            AgentWorkspaceTmuxSelection(indexes=(self._index_by_selector[event.key],))
        )
        event.prevent_default()
        event.stop()

    def action_toggle_mark(self) -> None:
        index = self._selected_index()
        if index is None:
            return
        option_list = self.query_one(f"#{self._option_list_id}", OptionList)
        if index in self._marked_indexes:
            self._marked_indexes.remove(index)
        else:
            self._marked_indexes.add(index)
        self._refresh_option(index)
        option_list.highlighted = (index + 1) % len(self._choices)
        self._update_hints()

    def action_select_highlighted(self) -> None:
        indexes = self._result_indexes()
        if indexes is None:
            return
        self.dismiss(AgentWorkspaceTmuxSelection(indexes=indexes))

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.action_select_highlighted()

    def _selected_index(self) -> int | None:
        option_list = self.query_one(f"#{self._option_list_id}", OptionList)
        index = option_list.highlighted
        if index is None or not 0 <= index < len(self._choices):
            return None
        return index

    def _result_indexes(self) -> tuple[int, ...] | None:
        if self._marked_indexes:
            return tuple(
                index
                for index in range(len(self._choices))
                if index in self._marked_indexes
            )
        index = self._selected_index()
        if index is None:
            return None
        return (index,)

    def _refresh_option(self, index: int) -> None:
        selector = (
            self._selector_by_index[index]
            if index < len(self._selector_by_index)
            else None
        )
        option_list = self.query_one(f"#{self._option_list_id}", OptionList)
        option_list.replace_option_prompt_at_index(
            index,
            _agent_workspace_tmux_option_text(
                selector,
                self._choices[index],
                marked=index in self._marked_indexes,
            ),
        )
        option_list.highlighted = index

    def _update_hints(self) -> None:
        self.query_one("#agent-workspace-tmux-hints", Static).update(self._hint_text())
