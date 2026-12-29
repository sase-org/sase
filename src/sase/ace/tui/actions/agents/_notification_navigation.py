"""Navigation and lookup helpers for notification actions.

Provides agent/patch lookup by notification fields and tab navigation.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any
from typing import Protocol

from sase.notifications.agent_matching import (
    agent_matches_notification_identity as agent_matches_notification_identity,
)
from sase.project_display_names import humanize_cl_name

from ._notification_utils import loaded_real_agent_roster

if TYPE_CHECKING:
    from sase.notifications import Notification

    from ...models import Agent


class _NamedPatch(Protocol):
    name: str


def find_patch_index_by_name(
    patches: Sequence[_NamedPatch], patch_name: str
) -> int | None:
    """Find a Patch index, preferring exact names over suffix fallback."""
    from sase.core.patch import patch_names_match

    fallback_idx: int | None = None
    for idx, cs in enumerate(patches):
        if cs.name == patch_name:
            return idx
        if fallback_idx is None and patch_names_match(cs.name, patch_name):
            fallback_idx = idx

    return fallback_idx


def get_app_patches(app: object) -> Sequence[_NamedPatch]:
    patches = getattr(app, "patches", None)
    if patches is not None:
        return patches
    return getattr(app, "changespecs", [])  # legacy compatibility alias


def _get_load_patches(app: object) -> object:
    load_patches = getattr(app, "_load_patches", None)
    if load_patches is not None:
        return load_patches
    return getattr(app, "_load_changespecs", None)  # legacy compatibility alias


def find_agent_for_notification(
    app: object, notification: Notification
) -> Agent | None:
    """Find the agent matching a notification's identity fields.

    Matches notification routing metadata against the complete loaded
    agent roster (``_agents_with_children``, falling back to ``_agents``),
    not just the currently visible/folded/filtered projection, so a
    completion for a folded or search-hidden row still resolves. Clan
    container rows are synthetic groupings and are excluded. Timestamped
    notifications can match by agent_cl_name or agent_name.

    Args:
        app: The AceApp instance.
        notification: The notification with action_data containing
            agent identity and optionally agent_timestamp / agent_root_timestamp.

    Returns:
        The matching Agent, or None if not found.
    """
    for agent in loaded_real_agent_roster(app):
        if agent_matches_notification_identity(agent, notification):
            return agent

    return None


def find_agents_for_notification(
    app: object, notification: Notification
) -> list[Agent]:
    """Find every loaded agent row matching a notification's identity.

    Unlike :func:`find_agent_for_notification`, this returns all matches. A
    single ``UserQuestion`` (or ``PlanApproval``) notification carries both
    ``agent_timestamp`` (the concrete asking child row) and
    ``agent_root_timestamp`` (the root/aggregate row); both rows can be loaded
    at the same time and each holds its own status override keyed by
    ``Agent.identity`` (which includes ``raw_suffix``). Status mutations must
    visit every matched row so the visible root and its asking child stay in
    sync. Matches are resolved from the complete loaded roster (see
    :func:`find_agent_for_notification`).

    Args:
        app: The AceApp instance.
        notification: The notification with action_data containing
            agent identity and optionally agent_timestamp / agent_root_timestamp.

    Returns:
        The list of matching agents, in their loaded order (possibly empty).
    """
    return [
        agent
        for agent in loaded_real_agent_roster(app)
        if agent_matches_notification_identity(agent, notification)
    ]


def get_meta_patch_name(agent: Agent) -> str | None:
    """Extract Patch name from step output meta variables.

    Checks the new ``meta_patch`` variable first (from v2 macros),
    then falls back to legacy ``meta_new_cl`` / ``meta_new_pr`` formats
    for agents that ran with older macros.

    Args:
        agent: The agent to check.

    Returns:
        The Patch name if found, or None.
    """
    step_output = agent.step_output
    if not step_output or not isinstance(step_output, dict):
        return None

    # New canonical path: meta_patch contains the Patch name directly
    meta_patch = step_output.get("meta_patch")
    if meta_patch:
        return str(meta_patch).strip()

    meta_changespec = step_output.get("meta_changespec")  # legacy compatibility alias
    if meta_changespec:  # legacy compatibility alias
        return str(meta_changespec).strip()  # legacy compatibility alias

    # Legacy project-agent metadata name.
    meta_patch = step_output.get("meta_patch")
    if meta_patch:
        return str(meta_patch).strip()

    # Legacy support: meta_new_cl format is "full_cl_name (url)"
    meta_new_cl = step_output.get("meta_new_cl")
    if meta_new_cl:
        value = str(meta_new_cl).strip()
        paren_idx = value.rfind(" (")
        if paren_idx > 0:
            return value[:paren_idx].strip()
        return value

    # Legacy support: meta_new_pr + meta_patch
    meta_new_pr = step_output.get("meta_new_pr")
    if meta_new_pr:
        meta_cs = step_output.get(
            "meta_patch"
        ) or step_output.get(  # legacy compatibility alias
            "meta_changespec"  # legacy compatibility alias
        )
        if meta_cs:
            return str(meta_cs).strip()

    return None


get_meta_changespec_name = get_meta_patch_name  # legacy compatibility alias


def resolve_loaded_agent(app: object, predicate: Callable[[Any], bool]) -> Any | None:
    """Return the first loaded agent row satisfying ``predicate``.

    Searches the visible projection first (preserving today's pick when
    several rows match), then the complete loaded roster, then ``I``-hidden
    rows. Clan containers are skipped in every tier. Pure, with no I/O.
    """
    tiers: list[Sequence[Any]] = [
        getattr(app, "_agents", ()),
        loaded_real_agent_roster(app),
        getattr(app, "_hideable_agents", ()),
    ]
    for tier in tiers:
        for agent in tier or ():
            if getattr(agent, "is_clan_container", False):
                continue
            try:
                if predicate(agent):
                    return agent
            except Exception:
                continue
    return None


def enter_agents_tab(app: object) -> None:
    """Switch to the Agents tab, preserving the tab-position contract."""
    if getattr(app, "current_tab", None) == "agents":
        return
    switch = getattr(app, "_switch_to_tab", None)
    if not callable(switch):
        app.current_tab = "agents"  # type: ignore[attr-defined]
        return
    save = getattr(app, "_save_current_tab_position", None)
    if callable(save):
        save()
    switch("agents")


def jump_to_loaded_agent(app: object, target: Any) -> bool:
    """Reveal ``target`` through the Node Finder ladder.

    The ladder's own ``_try_reveal_agent_row`` switches tabs and restores
    on failure, so it must not be pre-switched here. Only the identity-scan
    fallback (used when the ladder is unavailable) needs to switch, and it
    restores the previous tab when the scan comes up empty.
    """
    jump = getattr(app, "_jump_to_node_identity", None)
    if callable(jump):
        return bool(jump(target.identity, name=target.display_name, subject="Agent"))

    from ._agent_tab_jump import ensure_agent_tab_for_identity, restore_agent_tab

    previous_tab = ensure_agent_tab_for_identity(app, target.identity)
    agents = getattr(app, "_agents", ()) or ()
    for idx, agent in enumerate(agents):
        if getattr(agent, "identity", None) == target.identity:
            app.current_idx = idx  # type: ignore[attr-defined]
            return True
    restore_agent_tab(app, previous_tab)
    return False


def navigate_to_agent_tab(
    app: object,
    cl_name: str,
    pid: int | None = None,
    *,
    raw_suffix: str | None = None,
) -> bool:
    """Navigate to an agent in the Agents tab.

    Matches by PID first (most precise), then the runner's raw suffix
    together with ``cl_name``, then ``cl_name`` alone.

    Args:
        app: The AceApp instance.
        cl_name: The Patch name to match.
        pid: Optional PID for precise matching.
        raw_suffix: Optional runner suffix so a clan member wins over a
            sibling that shares ``cl_name``.

    Returns:
        True if the agent was found and selected.
    """
    enter_agents_tab(app)

    # Try PID match first (most precise)
    target: Any | None = None
    if pid is not None:
        target = resolve_loaded_agent(app, lambda agent: agent.pid == pid)

    if target is None and raw_suffix is not None:
        target = resolve_loaded_agent(
            app,
            lambda agent: agent.raw_suffix == raw_suffix and agent.cl_name == cl_name,
        )

    # Fallback to cl_name match
    if target is None:
        target = resolve_loaded_agent(app, lambda agent: agent.cl_name == cl_name)

    if target is None:
        app.notify(f"Agent '{humanize_cl_name(cl_name)}' not found", severity="warning")  # type: ignore[attr-defined]
        return False
    return jump_to_loaded_agent(app, target)


def _normalized_artifact_dir(path: str) -> str:
    """Normalize an artifacts path with string ops only (no disk I/O)."""
    return os.path.normpath(os.path.expanduser(path))


def navigate_to_named_agent(
    app: object, name: str, *, artifact_dir: str | None = None, exact_turn: bool = False
) -> bool:
    """Navigate to a named agent in the Agents tab.

    Each match tier is its own :func:`resolve_loaded_agent` scan so an
    exact later-roster hit beats a looser earlier-roster hit. Order:

    1. Normalized ``artifacts_dir`` (capacity inspector rows).
    2. ``agent_name == name``.
    3. ``monitor_id == name`` (monitor fallback names).

    Args:
        app: The AceApp instance.
        name: Agent name or monitor id from the capacity inspector.
        artifact_dir: Optional artifacts directory from the same row.
        exact_turn: Only jump to this directory. The caller handles a miss
            (a name may now point to a different turn).

    Returns:
        True if the agent was found and selected.
    """
    enter_agents_tab(app)

    target: Any | None = None
    if artifact_dir:
        wanted = _normalized_artifact_dir(artifact_dir)

        def _matches_artifact_dir(agent: Any, *, _wanted: str = wanted) -> bool:
            raw = getattr(agent, "artifacts_dir", None)
            if not raw:
                return False
            return _normalized_artifact_dir(str(raw)) == _wanted

        target = resolve_loaded_agent(app, _matches_artifact_dir)
    if target is None and exact_turn:
        return False
    if target is None:
        target = resolve_loaded_agent(app, lambda agent: agent.agent_name == name)
    if target is None:
        target = resolve_loaded_agent(app, lambda agent: agent.monitor_id == name)

    if target is None:
        app.notify(f"Agent '{name}' not found", severity="warning")  # type: ignore[attr-defined]
        return False
    return jump_to_loaded_agent(app, target)


def navigate_to_patch_tab(app: object, patch_name: str, project_file: str) -> bool:
    """Navigate to a Patch in the Patches tab, changing query if needed.

    1. Switch to Patches tab
    2. Search for patch_name in current filtered list
    3. If found, select it
    4. If NOT found, change query to ``project:<project>``, reload, and select it

    Args:
        app: The AceApp instance.
        patch_name: The name of the Patch to navigate to.
        project_file: Path to the project spec file (used to derive project name).

    Returns:
        True if the patch was found and selected.
    """
    from pathlib import Path

    from ....query import to_canonical_string
    from ....query_history import (
        QueryHistoryStacks,
        push_to_prev_stack,
        save_query_history,
    )
    from ....query_record import QueryRecord, current_profile_digest
    from ...artifact_tabs import switch_to_artifacts_subtab

    switch_to_artifacts_subtab(app, "patches")
    app.current_tab = "patches"  # type: ignore[attr-defined]

    # Search in current filtered list
    patches = get_app_patches(app)
    idx = find_patch_index_by_name(patches, patch_name)
    if idx is not None:
        app.current_idx = idx  # type: ignore[attr-defined]
        return True

    # Not found — change query to show the target Patch
    if not project_file:
        app.notify(  # type: ignore[attr-defined]
            f"Patch '{patch_name}' not found", severity="warning"
        )
        return False

    project_name = Path(project_file).parent.name
    new_query = f"project:{project_name}"

    try:
        parse_patch_query = getattr(app, "_parse_patch_query", None)
        if not callable(parse_patch_query):
            raise RuntimeError("Patch query parser is unavailable")
        new_parsed = parse_patch_query(new_query)
        new_canonical = to_canonical_string(new_parsed)
        current_canonical = app.canonical_query_string  # type: ignore[attr-defined]

        # Push old query to history so user can go back with ^
        if new_canonical != current_canonical:
            recorder = getattr(app, "_record_patch_query_transition", None)
            if callable(recorder):
                recorder(new_canonical)
            else:
                current_record = QueryRecord(
                    source=app.query_string,  # type: ignore[attr-defined]
                    canonical=current_canonical,
                    profile_digest=current_profile_digest("patches"),
                )
                stacks = app._query_history.setdefault(  # type: ignore[attr-defined]
                    "patches", QueryHistoryStacks(prev=[], next=[])
                )
                push_to_prev_stack(current_record, stacks)
                save_query_history("patches", stacks)

        app.parsed_query = new_parsed  # type: ignore[attr-defined]
        app.query_string = new_query  # type: ignore[attr-defined]
        load_patches = _get_load_patches(app)
        if callable(load_patches):
            load_patches()
        app._save_current_query()  # type: ignore[attr-defined]

        # Search again in the new list
        patches = get_app_patches(app)
        idx = find_patch_index_by_name(patches, patch_name)
        if idx is not None:
            app.current_idx = idx  # type: ignore[attr-defined]
            return True

    except Exception as e:
        app.notify(  # type: ignore[attr-defined]
            f"Navigation error: {e}", severity="error"
        )
        return False

    app.notify(  # type: ignore[attr-defined]
        f"Patch '{patch_name}' not found", severity="warning"
    )
    return False


def navigate_to_changespec_tab(  # legacy compatibility alias
    app: object,
    patch_name: str,
    project_file: str,
) -> bool:
    """Legacy wrapper preserving the old ChangeSpecs tab id on success."""
    result = navigate_to_patch_tab(app, patch_name, project_file)
    if result:
        app.current_tab = "changespecs"  # type: ignore[attr-defined]  # legacy compatibility alias
    return result
