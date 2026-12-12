"""Footprint recording seams for :class:`AceApp`."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from textual.actions import parse as parse_action

# Built-in prefix modes recorded through the mode seam, which maps a pressed
# key back to its keymap field. ``saved_query`` is handled separately (digit
# slots); ``custom`` collapses to ~custom; ``copy`` records the row picked in
# the Copy as palette instead, because its keys repeat across copy groups.
_BUILTIN_MODES: tuple[str, ...] = ("fold", "leader", "bang", "bead_issue")

_TEXTUAL_ACTION_CACHE: dict[tuple[type, str], bool] = {}
_IDS_MODULE: Any | None = None


def _load_ids() -> Any | None:
    """Load footprint identifiers only after the TUI records its first hit."""
    global _IDS_MODULE
    if _IDS_MODULE is not None:
        return _IDS_MODULE
    try:
        from sase.footprint import ids
    except Exception:
        return None
    _IDS_MODULE = ids
    return ids


def _declared_scope(node: Any) -> str | None:
    """Return the keymap scope *node*'s class declares, if any.

    A class that owns a scoped keymap sets ``FOOTPRINT_SCOPE`` to the matching
    ``KeymapRegistry`` field name. Scopes are never guessed from class names.
    """
    scope = getattr(type(node), "FOOTPRINT_SCOPE", None)
    return scope if isinstance(scope, str) else None


def _textual_defines(cls: type, action: str) -> bool:
    """Return whether any Textual class in *cls*'s MRO defines *action*."""
    cache_key = (cls, action)
    cached = _TEXTUAL_ACTION_CACHE.get(cache_key)
    if cached is None:
        methods = (f"action_{action}", f"_action_{action}")
        cached = any(
            base.__module__.partition(".")[0] == "textual"
            and any(method in vars(base) for method in methods)
            for base in cls.__mro__
        )
        _TEXTUAL_ACTION_CACHE[cache_key] = cached
    return cached


def _flatten(keys: Mapping[str, Any], prefix: str, out: dict[str, list[str]]) -> None:
    """Map raw key strings to every dotted field bound to them.

    Dotted names mirror the catalog generator. One key can drive several
    fields (``fold.set_level_1`` and ``fold.agents.set_level_1``), so every
    field is kept in declaration order.
    """
    for field, spec in keys.items():
        dotted = f"{prefix}.{field}"
        if isinstance(spec, dict):
            _flatten(spec, dotted, out)
        else:
            out.setdefault(str(spec), []).append(dotted)


# -- seams for keys that never reach ``run_action`` -------------------------------


def note_scoped_key(node: Any, action: str) -> None:
    """Record a configured key that *node* handled in its own key handler.

    Textual offers a key to ``on_key`` handlers before bindings, so a handler
    that consumes a configured key also hides it from ``run_action``. Call
    this after running the action. *action* is the keymap field or Textual
    action name. Nodes without a declared scope record nothing, and recording
    never changes key handling.
    """
    try:
        node.app._footprint_record_scoped_key(node, action)
    except Exception:
        pass


def note_copy_pick(app: Any, group: str, target: str) -> None:
    """Record one row picked in the app's Copy as palette."""
    try:
        app._footprint_record_copy_pick(group, target)
    except Exception:
        pass


def note_picker_command(app: Any, command_id: str) -> None:
    """Record a palette command that was chosen through a picker dialog."""
    try:
        app._footprint_record_picker_command(command_id)
    except Exception:
        pass


class FootprintTuiMixin:
    """Recording seams for :class:`AceApp`. First in the bases order."""

    FOOTPRINT_SCOPE = "app"

    _footprint_mouse_flag: bool = False
    _footprint_mode_maps_id: int | None = None
    _footprint_mode_maps: dict[str, dict[str, list[str]]] | None = None
    _footprint_tabs_seen: set[str] | None = None

    # -- low-level ------------------------------------------------------
    def _footprint_bump(self, feature_id: str, via: str) -> None:
        try:
            from sase.footprint._tui import bump

            bump(feature_id, via)
        except Exception:
            pass

    def _footprint_take_via(self) -> str:
        """Consume the one-shot mouse flag and return the resulting ``via``."""
        via = "mouse" if self._footprint_mouse_flag else "key"
        self._footprint_mouse_flag = False
        return via

    def _footprint_record(self, feature_id: str, via: str) -> None:
        """Count one ``tui:`` hit under its catalog ID."""
        ids = _load_ids()
        if ids is None:
            return
        feature_id = ids.TUI_ACTION_ALIASES.get(feature_id, feature_id)
        if feature_id in ids.NAVIGATION_ACTIONS:
            return
        self._footprint_bump(feature_id, via)

    # -- run_action seam --------------------------------------------------
    async def run_action(  # type: ignore[no-untyped-def]
        self,
        action,
        default_namespace=None,
        namespaces=None,
    ) -> bool:
        # Resolve the target first: the action may replace the active screen.
        call = self._footprint_resolve_action(action, default_namespace, namespaces)
        result = await super().run_action(action, default_namespace, namespaces)  # type: ignore[misc]
        if result and call is not None:
            try:
                self._footprint_record_action(*call)
            except Exception:
                pass
        return result

    def _footprint_resolve_action(
        self, action: Any, default_namespace: Any, namespaces: Any
    ) -> tuple[Any, str, tuple[Any, ...]] | None:
        """Return ``(target, name, params)`` the way Textual resolves them.

        An ``app.`` / ``screen.`` / ``focused.`` prefix names the target and is
        not part of the action name.
        """
        try:
            destination, name, params = (
                action if isinstance(action, tuple) else parse_action(action)
            )
            target = None if namespaces is None else namespaces.get(destination)
            if target is None and destination:
                target = getattr(self, destination, None)
            if target is None:
                target = self if default_namespace is None else default_namespace
        except Exception:
            return None
        if not isinstance(name, str) or not name:
            return None
        return target, name, tuple(params)

    def _footprint_record_action(
        self, target: Any, name: str, params: tuple[Any, ...]
    ) -> None:
        via = self._footprint_take_via()
        scope = _declared_scope(target)
        if _textual_defines(type(target), name) and not (
            scope is not None and self._footprint_scope_binds(scope, name)
        ):
            # Textual's own editing, cursor, focus, and button actions.
            return
        if name == "show_artifacts_digit":
            pane_id = self._footprint_digit_pane(params)
            if pane_id is not None:
                self._footprint_record_picker_command(f"artifacts.{pane_id}", via)
            return
        ids = _load_ids()
        if ids is None:
            return
        self._footprint_record(ids.tui_id(scope or "app", name), via)

    def _footprint_scope_binds(self, scope: str, name: str) -> bool:
        """Return whether the *scope* keymap configures an action called *name*.

        This keeps real sase keys such as ``app.quit`` and
        ``statistics.scroll_down`` whose names Textual also defines.
        """
        registry = getattr(self, "_keymap_registry", None)
        return hasattr(getattr(registry, scope, None), name)

    def _footprint_digit_pane(self, params: tuple[Any, ...]) -> str | None:
        """Return the built-in Artifacts pane behind a numbered jump.

        Provider panes are not catalogued, so their jumps record nothing.
        """
        snapshot = self._artifacts_snapshot()  # type: ignore[attr-defined]
        if snapshot is None or not params:
            return None
        descriptor = snapshot.lookup_digit(params[0])
        if descriptor is None or descriptor.provider_kind is not None:
            return None
        return str(descriptor.id)

    # -- seams for keys handled outside run_action --------------------------
    def _footprint_record_scoped_key(self, node: Any, action: str) -> None:
        scope = _declared_scope(node)
        ids = _load_ids()
        if scope is None or ids is None:
            return
        self._footprint_record(ids.tui_id(scope, action), self._footprint_take_via())

    def _footprint_record_copy_pick(self, group: str, target: str) -> None:
        from .copy_targets import copy_target_for

        self._footprint_mouse_flag = False
        resolved = copy_target_for(group, target)
        ids = _load_ids()
        if resolved is None or ids is None:
            return
        command_id = f"copy.{resolved.group}.{resolved.target}"
        self._footprint_record(f"tui:{ids.sanitize(command_id)}", "mode")

    def _footprint_record_picker_command(
        self, command_id: str, via: str | None = None
    ) -> None:
        ids = _load_ids()
        if ids is None:
            return
        self._footprint_record(
            f"tui:{ids.sanitize(command_id)}", via or self._footprint_take_via()
        )

    # -- mouse seam ---------------------------------------------------------
    def on_mouse_down(self, event: Any) -> None:
        self._footprint_mouse_flag = True
        return super().on_mouse_down(event)  # type: ignore[misc]

    # -- palette seam target --------------------------------------------------
    def _footprint_record_palette(self, spec_id: str) -> None:
        if not isinstance(spec_id, str) or not spec_id:
            return
        ids = _load_ids()
        if ids is None:
            return
        if spec_id.startswith("custom."):
            self._footprint_bump(ids.custom_id("tui"), "palette")
            return
        feature_id = f"tui:{ids.sanitize(spec_id)}"
        if not ids.is_valid_feature_id(feature_id):
            self._footprint_bump(ids.other_id("tui"), "palette")
            return
        if feature_id in ids.NAVIGATION_ACTIONS:
            return
        self._footprint_bump(feature_id, "palette")

    # -- prefix-mode seam ------------------------------------------------------
    def _footprint_mode_maps_current(self) -> dict[str, dict[str, list[str]]]:
        registry = getattr(self, "_keymap_registry", None)
        if registry is None:
            return {}
        if self._footprint_mode_maps is not None and self._footprint_mode_maps_id == id(
            registry
        ):
            return self._footprint_mode_maps
        modes: dict[str, dict[str, list[str]]] = {}
        for short in _BUILTIN_MODES:
            mode_name = f"{short}_mode" if short != "bead_issue" else "bead_issue_mode"
            mode = (getattr(registry, "modes", {}) or {}).get(mode_name)
            keys = getattr(mode, "keys", None)
            if not isinstance(keys, dict):
                continue
            fields_by_key: dict[str, list[str]] = {}
            _flatten(keys, short, fields_by_key)
            modes[short] = fields_by_key
        self._footprint_mode_maps = modes
        self._footprint_mode_maps_id = id(registry)
        return modes

    def _footprint_record_mode_key(self, mode: str, key: str) -> None:
        if not isinstance(key, str) or key == "escape":
            return
        if mode == "custom":
            ids = _load_ids()
            if ids is None:
                return
            self._footprint_bump(ids.custom_id("tui"), "mode")
            return
        if mode == "saved_query":
            if len(key) == 1 and key.isdigit():
                self._footprint_bump(f"tui:saved_query.{key}", "mode")
            return
        if mode not in _BUILTIN_MODES:
            return
        candidates = self._footprint_mode_maps_current().get(mode, {}).get(key, [])
        if mode == "fold":
            # ``_handle_fold_key`` reads ``fold.agents.*`` on the Agents tab and
            # the top-level fields everywhere else.
            on_agents = getattr(self, "current_tab", None) == "agents"
            candidates = [
                dotted
                for dotted in candidates
                if dotted.startswith("fold.agents.") == on_agents
            ]
        if not candidates:
            return
        self._footprint_bump(f"tui:{candidates[0]}", "mode")

    # -- view-entry seams ---------------------------------------------------------
    def _footprint_record_view(self, feature_id: str) -> None:
        ids = _load_ids()
        if ids is None:
            return
        if ids.is_valid_feature_id(feature_id):
            self._footprint_bump(feature_id, "key")

    def _footprint_record_tab(self, tab: Any) -> None:
        if getattr(self, "_mounting", False):
            return
        if getattr(self, "_startup_initial_tab", None) is None:
            return
        name = str(tab)
        seen = self._footprint_tabs_seen
        if seen is None:
            seen = set()
            self._footprint_tabs_seen = seen
        if name == str(getattr(self, "_startup_initial_tab", None)) and not seen:
            seen.add(name)
            return
        seen.add(name)
        ids = _load_ids()
        if ids is None:
            return
        self._footprint_record_view(ids.tab_view_id(name))

    def _footprint_record_subtab(self, subtab: Any) -> None:
        if getattr(self, "_mounting", False):
            return
        if getattr(self, "_startup_initial_tab", None) is None:
            return
        ids = _load_ids()
        if ids is None:
            return
        self._footprint_record_view(ids.tab_view_id(str(subtab)))

    def _footprint_record_admin_tab(self, tab: Any) -> None:
        ids = _load_ids()
        if ids is None:
            return
        self._footprint_record_view(ids.admin_view_id(str(tab)))

    def _footprint_record_stats_view(self, view: Any) -> None:
        ids = _load_ids()
        if ids is None:
            return
        name = getattr(view, "value", view)
        self._footprint_record_view(ids.stats_view_id(str(name)))

    # -- modal seam ------------------------------------------------------------------
    def push_screen(  # type: ignore[no-untyped-def]
        self,
        screen,
        callback=None,
        wait_for_dismiss=False,
        *,
        mode=None,
    ):
        try:
            from textual.screen import ModalScreen

            if isinstance(screen, ModalScreen):
                ids = _load_ids()
                if ids is not None:
                    self._footprint_record_view(ids.modal_id(type(screen).__name__))
        except Exception:
            pass
        return super().push_screen(  # type: ignore[misc]
            screen,
            callback,
            wait_for_dismiss,
            mode=mode,
        )
