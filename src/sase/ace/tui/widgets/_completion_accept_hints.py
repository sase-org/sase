"""What the replace and add keys would do in an open project or model menu.

The menu marks the rows the prompt already picks and names both keys once there
is something to replace. Both facts come from asking the accept planners what
each key would do, so the menu can never disagree with the keys.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from sase.ace.tui.keymaps import (
    KeymapRegistry,
    PromptCompletionKeymaps,
    key_display_name,
    split_key_alternatives,
)
from sase.ace.tui.widgets._directive_completion_types import ModelCompletionMetadata
from sase.ace.tui.widgets._model_shortcut_edits import ModelShortcutPlannedEdit
from sase.ace.tui.widgets.file_completion import CompletionCandidate
from sase.core.completion_accept import CompletionAcceptMode
from sase.macro.model_completion import ModelCompletionEntry
from sase.macro.vcs_project_completion import VcsProjectEntry, VcsProjectTrigger
from sase.project_tags import (
    ProjectTagCatalog,
    ProjectTagSelection,
    apply_project_tag_selection,
)

# The fixed key that accepts a row in every completion menu.
_REPLACE_KEY = "Ctrl+F"


@dataclass(frozen=True, slots=True)
class CompletionAcceptHints:
    """The marks and key hints for one open menu. Falsy when it needs none."""

    included: frozenset[str] = frozenset()
    """Insertions of the visible rows the prompt already picks."""
    replaces: bool = False
    """Whether accepting the highlighted row drops a project or model."""
    adds: bool = False
    """Whether the highlighted row can join, or already joined, the others."""

    def __bool__(self) -> bool:
        return self.replaces or self.adds or bool(self.included)

    def keys_label(self, add_key: str) -> str:
        """Name the keys that apply, such as ``[Ctrl+F] replace  [Alt+F] add``.

        *add_key* is the configured key's display name, empty when unbound.
        """
        keys = []
        if self.replaces:
            keys.append(f"[{_REPLACE_KEY}] replace")
        if self.adds and add_key:
            keys.append(f"[{add_key}] add")
        return "  ".join(keys)


NO_ACCEPT_HINTS = CompletionAcceptHints()


def completion_add_binding(app: object) -> str:
    """Return the configured ``ace.keymaps.prompt_completion.add`` binding."""
    registry = getattr(app, "_keymap_registry", None)
    if isinstance(registry, KeymapRegistry):
        return registry.prompt_completion.add
    return PromptCompletionKeymaps().add


def completion_add_key_label(app: object) -> str:
    """Return the add key's display name, or an empty string when unbound."""
    return key_display_name(split_key_alternatives(completion_add_binding(app))[0])


def project_accept_hints(
    text: str,
    trigger: VcsProjectTrigger,
    rows: Sequence[CompletionCandidate],
    selected: CompletionCandidate,
    catalog: ProjectTagCatalog,
) -> CompletionAcceptHints:
    """Return the hints for an open ``+`` menu showing *rows*."""
    if "#" not in text and text.count("+") < 2:
        # Only the query itself: nothing else here can name a project.
        return NO_ACCEPT_HINTS
    if not isinstance(selected.metadata, VcsProjectEntry):
        return NO_ACCEPT_HINTS

    def plan(
        row: CompletionCandidate, mode: CompletionAcceptMode
    ) -> ProjectTagSelection:
        return apply_project_tag_selection(
            text, trigger.span, row.insertion, mode=mode, catalog=catalog
        )

    added = {row.insertion: plan(row, "add") for row in rows}
    add = added.get(selected.insertion) or plan(selected, "add")
    replace = plan(selected, "replace")
    kept = _ink(text[: trigger.start] + text[trigger.end :])
    return CompletionAcceptHints(
        included=frozenset(
            insertion
            for insertion, planned in added.items()
            if planned.status == "already_present"
        ),
        replaces=_ink(replace.text) < kept + _ink(selected.insertion),
        adds=add.status == "already_present"
        or (add.status == "applied" and add.text != replace.text),
    )


def _ink(text: str) -> int:
    """Count the characters that are not whitespace.

    Accepting a row may tidy spaces, so only lost ink means it dropped a ref.
    """
    return len("".join(text.split()))


ModelPlan = Callable[..., ModelShortcutPlannedEdit | None]


def model_accept_hints(
    text: str,
    cursor_location: tuple[int, int],
    rows: Sequence[CompletionCandidate],
    selected: CompletionCandidate,
    entries: Sequence[ModelCompletionEntry],
    plan_edit: ModelPlan,
) -> CompletionAcceptHints:
    """Return the hints for an open ``=`` or ``==`` menu showing *rows*.

    *plan_edit* is the menu's own accept planner.
    """
    if "%" not in text or not isinstance(selected.metadata, ModelCompletionMetadata):
        return NO_ACCEPT_HINTS
    # The planner needs the row's entry, plus the providers that can scope a
    # query. Copying the whole catalog for every row would cost a frame.
    providers = [entry for entry in entries if entry.kind == "provider"]

    def plan(
        row: CompletionCandidate, mode: CompletionAcceptMode
    ) -> ModelShortcutPlannedEdit | None:
        # A provider-scoped query turns the entry `opus` into `claude/opus`.
        own = [
            entry
            for entry in entries
            if f"/{row.insertion}".endswith(f"/{entry.value}")
        ]
        return plan_edit(text, cursor_location, [*own, *providers], row, mode=mode)

    added = {row.insertion: plan(row, "add") for row in rows}
    add = added.get(selected.insertion) or plan(selected, "add")
    replace = plan(selected, "replace")
    return CompletionAcceptHints(
        included=frozenset(
            insertion
            for insertion, planned in added.items()
            if planned is not None and planned.status == "already_present"
        ),
        replaces=replace is not None and bool(replace.additional_edits),
        adds=add is not None
        and (
            add.status == "already_present"
            or (add.status == "applied" and add != replace)
        ),
    )


__all__ = [
    "NO_ACCEPT_HINTS",
    "CompletionAcceptHints",
    "completion_add_binding",
    "completion_add_key_label",
    "model_accept_hints",
    "project_accept_hints",
]
