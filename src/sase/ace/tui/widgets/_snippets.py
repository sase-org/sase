"""Snippet expansion mixin for PromptTextArea."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Literal, cast

from textual.document._edit import Edit
from textual.widgets.text_area import Selection

from sase.core.snippet_session_facade import (
    SnippetSessionState,
    advance_snippet_session,
    apply_snippet_session_edit,
    clear_snippet_session,
    empty_snippet_session,
    expand_rich_snippet_session,
    plan_rich_snippet_expansion,
    retreat_snippet_session,
)

if TYPE_CHECKING:
    from textual.document._document import EditResult
    from textual.widgets import TextArea as _MixinBase

    from ..app import AceApp
else:
    _MixinBase = object

SnippetExpansionPolicy = Literal["nest", "reset"]


class SnippetExpansionMixin(_MixinBase):
    """Mixin providing snippet expansion and tabstop navigation.

    Mixed into :class:`~sase.ace.tui.widgets.prompt_text_area.PromptTextArea`.
    """

    # -- Attributes and method stubs for type checking --
    if TYPE_CHECKING:
        _snippet_session: SnippetSessionState

        @property
        def _ace_app(self) -> AceApp: ...

        def _absolute_offset(self, location: tuple[int, int]) -> int: ...
        def _location_from_absolute(self, offset: int) -> tuple[int, int]: ...
        def _macro_arg_assist_project_from_text(self) -> str | None: ...
        def _replace_via_keyboard(
            self, insert: str, start: tuple[int, int], end: tuple[int, int]
        ) -> EditResult | None: ...
        def _try_auto_placeholder_completion(self) -> bool: ...

    # -- Mixin implementation --

    @property
    def snippet_session_active(self) -> bool:
        """Return True while a snippet tabstop session is live."""
        return self._snippet_session.is_active

    def _clear_snippet_session(self) -> None:
        """End any active snippet tabstop session."""
        self._snippet_session = clear_snippet_session(self._snippet_session).state
        try:
            clearer = getattr(self, "_clear_next_word_chain", None)
            if callable(clearer):
                clearer()
        except Exception:
            pass

    def edit(self, edit: Edit) -> EditResult:
        """Feed every document mutation's delta to the active snippet session.

        Every ``insert``/``delete``/``replace`` call and the whole vim
        keyboard-editing tower route through this single Textual hook
        (``TextArea.edit``), so intercepting it here is the one place that
        can keep tabstop anchors correct under arbitrary editing -- including
        a snippet expansion's own substitution of a shorter trigger word for
        a longer (or shorter) template, which must shift every later stop by
        the same length delta a normal edit would.
        """
        if not self._snippet_session.is_active:
            return super().edit(edit)

        start_loc, end_loc = sorted((edit.from_location, edit.to_location))
        edit_start = self._absolute_offset(start_loc)
        edit_end = self._absolute_offset(end_loc)
        result = super().edit(edit)
        transition = apply_snippet_session_edit(
            self._snippet_session,
            edit_start=edit_start,
            edit_end=edit_end,
            inserted_len=len(edit.text),
        )
        self._snippet_session = transition.state
        return result

    def load_text(self, text: str) -> None:
        """Load text wholesale, ending any active snippet session.

        ``load_text`` replaces the whole document without going through
        :meth:`edit`, so it gives the session no delta to remap tabstops
        from; clearing it here is the only correct response.
        """
        super().load_text(text)
        self._snippet_session = empty_snippet_session()

    def _call_snippet_host_hook(self, attr: str) -> Any:
        """Invoke a snippet accessor on ``self.app``, falling back to ``_ace_app``."""
        hook = getattr(self.app, attr, None)
        if callable(hook):
            return hook()
        try:
            ace_app = self._ace_app
        except AssertionError:
            return None
        ace_hook = getattr(ace_app, attr, None)
        return ace_hook() if callable(ace_hook) else None

    def _get_snippets(self) -> dict[str, str]:
        """Get the snippet registry from the app config."""
        snippets = self._call_snippet_host_hook("get_snippets")
        return cast("dict[str, str]", snippets) if isinstance(snippets, dict) else {}

    def _get_snippet_match_modes(self) -> Mapping[str, str]:
        """Get trigger match modes (``word`` or ``suffix``) from the app."""
        modes = self._call_snippet_host_hook("get_snippet_match_modes")
        return modes if isinstance(modes, Mapping) else {}

    def _try_expand_snippet(self) -> bool:
        """Try to expand a word or suffix snippet trigger at the cursor.

        Checks exact word triggers (``[A-Za-z0-9_]+``) first, then longest
        active ``suffix`` trigger ending at the cursor (such as ``--`` ->
        ``—``). Supports rich tabstops (``${1:default}``), sequential stops,
        and ``$0`` final placement.

        Returns True if a snippet was expanded.
        """
        snippets = self._get_snippets()
        if not snippets:
            return False

        row, col = self.cursor_location
        line = self.document.get_line(row)
        match_modes = self._get_snippet_match_modes()

        trigger: str | None = None
        start_col = col

        # 1. Word trigger immediately before cursor (alphanumeric + underscore)
        word_start = col
        while word_start > 0 and (
            line[word_start - 1].isalnum() or line[word_start - 1] == "_"
        ):
            word_start -= 1

        if word_start < col:
            word = line[word_start:col]
            if word in snippets and match_modes.get(word, "word") == "word":
                trigger = word
                start_col = word_start

        # 2. Longest Suffix trigger ending at cursor (e.g., `--` -> `—`)
        if trigger is None:
            before_cursor = line[:col]
            suffix_matches = [
                cand
                for cand in snippets
                if match_modes.get(cand) == "suffix" and before_cursor.endswith(cand)
            ]
            if suffix_matches:
                trigger = max(suffix_matches, key=len)
                start_col = col - len(trigger)

        if trigger is None:
            return False

        template = snippets[trigger]
        variables: dict[str, str] | None = None
        if "#{" in template:
            project = self._snippet_project_name()
            if project:
                variables = {"project": project}
        expanded = self._expand_snippet_template_at_range(
            template,
            (row, start_col),
            (row, col),
            session_policy="nest",
            variables=variables,
        )
        if expanded:
            self._try_auto_placeholder_completion()
        return expanded

    def _snippet_project_name(self) -> str | None:
        """Resolve the ``#{project}`` snippet variable for this prompt.

        Prefers the prompt's own explicit target (a leading ``+<project>``
        tag or ``#`` VCS ref, then a non-home prompt context), then the
        cached current project, else ``None``. Reads only already-warm
        in-memory state -- no disk I/O, subprocess, or catalog build -- so
        this stays safe on the Tab keystroke path.
        """
        try:
            project = self._macro_arg_assist_project_from_text()
        except Exception:  # noqa: BLE001 - keystroke path degrades to None.
            project = None
        if project:
            return project
        try:
            if not self.is_attached:
                return None
            from sase.ace.tui.widgets.launch_context_source import (
                LaunchContextSource,
            )

            source = self.app.query_one("#launch-context-source", LaunchContextSource)
            snapshot = source.state.project_snapshot
            current = None if snapshot is None else snapshot.project
            name = None if current is None else current.display_name
        except Exception:  # noqa: BLE001 - keystroke path degrades to None.
            return None
        return name or None

    def _expand_snippet_template_at_range(
        self,
        template: str,
        start: tuple[int, int],
        end: tuple[int, int],
        *,
        session_policy: SnippetExpansionPolicy,
        variables: Mapping[str, str] | None = None,
    ) -> bool:
        """Expand a snippet template at an explicit document range.

        ``"nest"`` lets the Rust session engine apply its containment rule:
        nest inside the active session when *start*/*end* fall inside the
        innermost expansion, otherwise reset. ``"reset"`` always replaces any
        active session before installing the new expansion.
        """
        row = start[0]
        line = self.document.get_line(row)
        indent_len = len(line) - len(line.lstrip())
        indent = line[:indent_len]

        plan = plan_rich_snippet_expansion(
            template,
            indent,
            indent_continuation_lines=bool(indent),
            variables=variables,
        )

        if "#{project}" in template and "#{project}" in plan.text:
            self.notify(
                "Snippet left #{project} unresolved; add a +<project> tag",
                severity="warning",
            )

        range_start = self._absolute_offset(start)

        self._replace_via_keyboard(plan.text, start, end)

        state = (
            empty_snippet_session()
            if session_policy == "reset"
            else self._snippet_session
        )
        transition = expand_rich_snippet_session(
            state,
            range_start=range_start,
            range_end=range_start + len(plan.text),
            stops=plan.stops,
        )
        self._snippet_session = transition.state
        if plan.stops:
            # Markerless text keeps the insertion caret even with a binding
            # that reports the outer stop.
            self._apply_snippet_cursor(
                transition.cursor_offset, transition.cursor_length
            )
        try:
            clearer = getattr(self, "_clear_next_word_chain", None)
            if callable(clearer):
                clearer()
        except Exception:
            pass

        return True

    def _apply_snippet_cursor(
        self,
        cursor_offset: int | None,
        cursor_length: int | None,
    ) -> None:
        """Move cursor to *cursor_offset* and select default text when *cursor_length* > 0."""
        if cursor_offset is None:
            return
        start_loc = self._location_from_absolute(cursor_offset)
        if cursor_length is not None and cursor_length > 0:
            end_loc = self._location_from_absolute(cursor_offset + cursor_length)
            self.selection = Selection(start_loc, end_loc)
        else:
            self.selection = Selection.cursor(start_loc)

    def _try_advance_tabstop(self) -> bool:
        """Advance to the next snippet tabstop. Returns True if advanced."""
        if not self._snippet_session.is_active:
            return False

        transition = advance_snippet_session(self._snippet_session)
        self._snippet_session = transition.state
        if transition.cursor_offset is None:
            return False

        self._apply_snippet_cursor(transition.cursor_offset, transition.cursor_length)
        self._try_auto_placeholder_completion()
        try:
            clearer = getattr(self, "_clear_next_word_chain", None)
            if callable(clearer):
                clearer()
        except Exception:
            pass
        return True

    def _snippet_tabstop_jump_moves(self, *, retreat: bool) -> bool:
        """Return True when a tabstop jump would land on another stop.

        The engine's transitions are pure, so this asks it for the answer and
        discards the returned state rather than reimplementing "is there a next
        stop?" in Python -- advancing off the last stop ends the session and
        retreating at the first stop stays put, and both report no target.
        """
        if not self._snippet_session.is_active:
            return False
        move = retreat_snippet_session if retreat else advance_snippet_session
        return move(self._snippet_session).cursor_offset is not None

    def _try_retreat_tabstop(self) -> bool:
        """Retreat to the previous snippet tabstop. Returns True if retreated."""
        if not self._snippet_session.is_active:
            return False

        transition = retreat_snippet_session(self._snippet_session)
        self._snippet_session = transition.state
        if transition.cursor_offset is None:
            return False

        self._apply_snippet_cursor(transition.cursor_offset, transition.cursor_length)
        self._try_auto_placeholder_completion()
        try:
            clearer = getattr(self, "_clear_next_word_chain", None)
            if callable(clearer):
                clearer()
        except Exception:
            pass
        return True
