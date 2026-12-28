"""Tag-aware helpers over the core ``project_tag`` bindings (D3/D4)."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from sase.core.completion_accept import CompletionAcceptMode, CompletionAcceptStatus

if TYPE_CHECKING:
    from sase.macro.vcs_project_completion import VcsProjectTrigger


class ProjectTagError(RuntimeError):
    """Raised when a prompt's project tags fail launch validation (D3)."""


class ProjectTagSelection(NamedTuple):
    """A prompt after accepting one row of the ``+`` menu."""

    text: str
    cursor: int
    """Code-point offset just past the inserted row."""
    status: CompletionAcceptStatus
    message: str | None
    """Why nothing was added; ``None`` when the row was written."""


def _scan_binding() -> Any:
    from sase.core.rust import require_rust_binding

    return require_rust_binding("project_tag_scan")


def _expand_binding() -> Any:
    from sase.core.rust import require_rust_binding

    return require_rust_binding("project_tag_expand")


def _errors_binding() -> Any:
    from sase.core.rust import require_rust_binding

    return require_rust_binding("project_tag_errors")


def _trigger_binding() -> Any:
    from sase.core.rust import require_rust_binding

    return require_rust_binding("project_tag_trigger")


def _apply_selection_binding() -> Any:
    from sase.core.rust import require_rust_binding

    return require_rust_binding("project_tag_apply_selection")


def _line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, max(0, offset)) + 1


def find_project_tags(text: str) -> list[dict[str, object]]:
    """Return core scan spans for ``+<project>`` tags in *text* (D1).

    Short-circuits to ``[]`` when ``"+"`` is not in the text. Offsets are
    Python code-point offsets.
    """

    if "+" not in text:
        return []
    spans = _scan_binding()(text)
    return [dict(span) for span in spans]


def _catalog_wire_targets(
    projects_dir: Path | str | None,
) -> tuple[Any, list[dict[str, object]]]:
    from sase.project_tags.catalog import load_project_tag_catalog

    catalog = load_project_tag_catalog(projects_dir)
    return catalog, catalog.wire_targets()


def expand_project_tags(
    text: str,
    projects_dir: Path | str | None = None,
) -> str:
    """Rewrite resolved ``+<project>`` tags to ``#<workflow>:<key>`` (D4).

    Only resolved tags whose target has a workflow type are rewritten, to
    ``#<workflow_type>:<key>``. Never raises for unknown tags; policy (D3)
    belongs to :func:`validate_project_tags_for_launch`. Short-circuits
    when ``"+"`` is not in the text.
    """

    if "+" not in text:
        return text
    catalog, wire_targets = _catalog_wire_targets(projects_dir)
    expansion = _expand_binding()(text, wire_targets)
    _check_configured_tags(catalog, expansion["tags"])
    return str(expansion["text"])


def expand_project_tags_with_catalog(text: str, catalog: Any) -> str:
    """Rewrite resolved ``+<project>`` tags using a loaded snapshot (D4).

    Same policy as :func:`expand_project_tags` but takes a previously
    loaded snapshot, so render and keystroke paths can expand with
    :func:`~sase.project_tags.catalog.peek_project_tag_catalog` and fall
    back to the unexpanded text (never build) when the catalog is cold.
    """

    if "+" not in text:
        return text
    wire_targets = catalog.wire_targets()
    expansion = _expand_binding()(text, wire_targets)
    return str(expansion["text"])


def expand_project_tags_report(
    text: str,
    projects_dir: Path | str | None = None,
) -> dict[str, object]:
    """Return the core expansion ``{text, tags}`` report for *text*."""

    if "+" not in text:
        return {"text": text, "tags": []}
    _, wire_targets = _catalog_wire_targets(projects_dir)
    expansion = _expand_binding()(text, wire_targets)
    return {"text": str(expansion["text"]), "tags": list(expansion["tags"])}


def scan_project_tags_with_catalog(text: str, catalog: Any) -> list[dict[str, object]]:
    """Return each tag in *text* with its resolution, using a loaded snapshot.

    The entries are :func:`expand_project_tags_report`'s ``tags``.
    """

    if "+" not in text:
        return []
    expansion = _expand_binding()(text, catalog.wire_targets())
    return [dict(tag) for tag in expansion["tags"]]


def _unknown_tag_message(
    text: str, name: str, start: int, suggestions: list[str], known: list[str]
) -> str:
    line = _line_of(text, start)
    message = f"Unknown project tag +{name} (line {line})."
    if suggestions:
        if len(suggestions) == 1:
            message += f" Did you mean {suggestions[0]}?"
        else:
            *rest, last = suggestions
            message += f" Did you mean {', '.join(rest)}, or {last}?"
    if known:
        message += f" Known: {' '.join(known)}"
    return message


def validate_project_tags_for_launch(
    text: str,
    projects_dir: Path | str | None = None,
) -> None:
    """Validate ``+<project>`` tags in *text* for launch (D3).

    Raises :class:`ProjectTagError` with the D3 launch-behavior messages.
    Unknown, unanchored tags are plain text and never raise. Alt fan-out
    branches (``%{a | b}``) and ``---`` segments are separate launch units.
    Prompt-start tag clusters are valid unless they repeat a project or conflict
    with another workspace target. Short-circuits when ``"+"`` is not in the text.
    """

    if "+" not in text:
        return
    from sase.project_tags.catalog import load_project_tag_catalog

    catalog = load_project_tag_catalog(projects_dir)
    validate_project_tags_with_catalog(text, catalog)


def check_submitted_project_tags(text: str) -> None:
    """Raise for a tag problem in a prompt as submitted, before it is planned.

    The same check as :func:`validate_project_tags_for_launch`, except that a
    catalog that cannot load passes. The unit guard still stops a cluster then.
    """

    try:
        validate_project_tags_for_launch(text)
    except ProjectTagError:
        raise
    except Exception:  # noqa: BLE001 - a cold catalog fails open at launch too.
        return


def _check_configured_tags(catalog: Any, tags: list[Any]) -> None:
    """Interim manual setup guard until launch preflight can onboard a tag."""
    for tag in tags:
        name = str(tag["name"])
        if message := getattr(catalog, "errors", {}).get(name.casefold()):
            raise ProjectTagError(message)
        resolution = tag["resolution"]
        if resolution["kind"] == "resolved":
            target = catalog.target(int(resolution["target_index"]))
            if target.state == "not_set_up":
                raise ProjectTagError(
                    f"`+{name}` is configured but not set up here. Run `sase project add {target.name}`."
                )


def validate_project_tags_with_catalog(
    text: str,
    catalog: Any,
) -> None:
    """Validate ``+<project>`` tags in *text* against a catalog (D3).

    Same policy as :func:`validate_project_tags_for_launch` but takes a
    previously loaded snapshot, so render and keystroke paths can validate
    with :func:`~sase.project_tags.catalog.peek_project_tag_catalog` and
    skip validation (never build) when the catalog is cold.
    """

    if "+" not in text:
        return
    wire_targets = catalog.wire_targets()
    expansion = _expand_binding()(text, wire_targets)
    tags = list(expansion["tags"])
    _check_configured_tags(catalog, tags)
    known = catalog.known_tags()

    for tag in tags:
        name = str(tag["name"])
        anchored = bool(tag["anchored"])
        resolution = dict(tag["resolution"])
        kind = str(resolution.get("kind"))
        if kind == "resolved":
            target = catalog.target(int(resolution["target_index"]))
            if target.state == "disabled":
                raise ProjectTagError(
                    f"`+{name}` is disabled — `sase project enable {target.name}`"
                )
            if target.workflow_type is None:
                workspace = target.workspace_dir or target.key
                raise ProjectTagError(
                    f"`+{name}` has no VCS provider — workspace "
                    f"'{workspace}' is not claimed by any provider plugin"
                )
        elif kind == "ambiguous":
            candidates = [catalog.target(i) for i in resolution["candidates"]]
            names = ", ".join(f"`+{c.name}`" for c in candidates)
            raise ProjectTagError(
                f"Project tag `+{name}` is ambiguous: {names}. "
                "Run `sase doctor` to resolve the collision"
            )
        else:  # unknown
            if not anchored:
                continue
            suggestions = [str(s) for s in resolution.get("suggestions", [])]
            raise ProjectTagError(
                _unknown_tag_message(text, name, int(tag["start"]), suggestions, known)
            )

    # Tags in alternate branches are independent launch units. Validate each
    # branch on its own so an unknown tag at the start of a branch stays
    # anchored even though it is not at the start of the full prompt.
    from sase.macro.alt_inspect import alternations

    for group in alternations(text):
        for value in group.values:
            if "+" in value.text:
                validate_project_tags_with_catalog(value.text, catalog)

    # Core owns the structural workspace-target rules: valid clusters,
    # duplicate projects, tags beside refs, and targets inside/outside groups.
    # The tag-specific checks above keep their established messages.
    errors = workspace_target_errors(spell_out_tag_branches(text), catalog)
    if errors:
        raise ProjectTagError(str(errors[0]["message"]))


def workspace_target_errors(text: str, catalog: Any) -> list[dict[str, object]]:
    """Return core's ``{code, start, end, message}`` for each target problem.

    Pass text through :func:`spell_out_tag_branches` first, or core misses the
    tags in named and parenthesized branches.
    """

    if "+" not in text:
        return []
    from sase.workspace_provider import get_ref_patterns

    errors = _errors_binding()(text, catalog.wire_targets(), list(get_ref_patterns()))
    return [dict(error) for error in errors]


def spell_out_tag_branches(text: str) -> str:
    """Write each alternation that holds a ``+`` as ``%{old= a | new= b}``.

    Core finds a tag at the start of the text or after whitespace, ``{``, or
    ``|``. ``%{old=+bob-cli | new=+sase}`` and ``%alt(+bob-cli, +sase)`` launch
    in those projects too, so their tags need a space in front to be seen. Use
    the result for checks only, never to launch or store.
    """

    if "+" not in text:
        return text
    from sase.macro.alt_inspect import alternations

    pieces: list[str] = []
    pos = 0
    for group in alternations(text):
        if "+" not in text[group.start : group.end]:
            continue
        branches = (
            ("" if value.name is None else f"{value.name}= ")
            + spell_out_tag_branches(value.text)
            for value in group.values
        )
        pieces += text[pos : group.start], f"%{{{' | '.join(branches)}}}"
        pos = group.end
    return "".join((*pieces, text[pos:]))


def project_tag_for(key_or_ref: str) -> str:
    """Return the ``+<project>`` spelling for *key_or_ref*.

    Falls back to the ``#<workflow>:<name>`` form when the project's name
    is not in the tag grammar, and to the input unchanged when the project
    is unknown. Accepts one leading ``+`` on the input.
    """

    from sase.project_tags.catalog import load_project_tag_catalog

    needle = key_or_ref.strip()
    if needle.startswith("+"):
        needle = needle[1:]
    if not needle:
        return key_or_ref
    try:
        catalog = load_project_tag_catalog()
    except Exception:  # noqa: BLE001 - generators degrade to the input.
        return key_or_ref
    folded = needle.casefold()
    for target in catalog.targets:
        candidates = [target.key, target.name, *target.aliases]
        if any(c.casefold() == folded for c in candidates):
            if target.tag is not None:
                return target.tag
            if target.vcs_ref is not None:
                return target.vcs_ref
            return key_or_ref
    return key_or_ref


def known_project_tag_for(catalog: Any, key_or_ref: str) -> str | None:
    """Return the tag/``#<workflow>:`` spelling for a known catalog target.

    Matches *key_or_ref* (one leading ``+`` tolerated) against the catalog's
    directory keys, display names, and aliases, case-insensitively. Returns
    the ``+<project>`` tag, or the ``#<workflow>:<name>`` ref when the name
    is not in the tag grammar, or ``None`` when no target matches. Unlike
    :func:`project_tag_for`, unknown names never gain a ``+`` spelling, so
    Patch names and typos fall through to the caller's ``#`` fallback.
    """

    needle = key_or_ref.strip()
    if needle.startswith("+"):
        needle = needle[1:]
    if not needle:
        return None
    folded = needle.casefold()
    for target in catalog.targets:
        candidates = [target.key, target.name, *target.aliases]
        if any(c.casefold() == folded for c in candidates):
            if target.tag is not None:
                return target.tag
            if target.vcs_ref is not None:
                return target.vcs_ref
            return None
    return None


def find_project_tag_trigger(text: str, cursor: int) -> VcsProjectTrigger | None:
    """Detect a live ``+query`` completion trigger at *cursor* (D1/D7).

    Delegates to the core ``project_tag_trigger`` binding, which owns the
    left-boundary rule (start of text, whitespace, ``{``, or ``|``). Offsets
    are Python code-point offsets. Returns the shared
    :class:`~sase.macro.vcs_project_completion.VcsProjectTrigger`, or
    ``None`` when no trigger applies.
    """

    if cursor < 0 or cursor > len(text):
        return None
    result = _trigger_binding()(text, cursor)
    if result is None:
        return None
    from sase.macro.vcs_project_completion import VcsProjectTrigger

    return VcsProjectTrigger(
        start=int(result["start"]),
        end=int(result["end"]),
        query=str(result["query"]),
    )


def apply_project_tag_selection(
    text: str,
    trigger_span: tuple[int, int],
    insertion: str,
    *,
    mode: CompletionAcceptMode = "replace",
    catalog: Any | None = None,
) -> ProjectTagSelection:
    """Apply an accepted completion row to *text* via the core binding (D7).

    *insertion* is the row's text verbatim — a project row passes
    ``+<name> `` (or ``#<workflow>:<name> `` when the name is not in the
    tag grammar) and a PR row passes ``#<workflow>:<patch> ``.

    ``replace`` removes the typed trigger and puts the row at the earliest
    existing workspace target in the trigger's ``---`` segment, or at that
    segment's leading project-tag position when it has no target; every
    other workspace target in the segment is removed, so picking a project
    always leaves exactly one.

    ``add`` puts the row's tag after the ones already at the start of the
    segment. It is the same as ``replace`` when there are none.

    The catalog is loaded unless *catalog* is given. Keystroke and render
    paths pass the warm snapshot from
    :func:`~sase.project_tags.catalog.peek_project_tag_catalog`.
    """

    from sase.workspace_provider import get_workflow_names

    if catalog is None:
        from sase.project_tags.catalog import load_project_tag_catalog

        catalog = load_project_tag_catalog()
    applied = _apply_selection_binding()(
        text,
        trigger_span,
        insertion,
        sorted(get_workflow_names()),
        catalog.wire_targets(),
        mode,
    )
    return ProjectTagSelection(
        text=str(applied["text"]),
        cursor=int(applied["cursor"]),
        status=applied["status"],
        message=applied.get("message"),
    )


def _catalog_for_reading(prompt: str) -> Any | None:
    """Load the catalog when *prompt* may hold tags; ``None`` when it cannot."""

    if "+" not in prompt:
        return None
    try:
        return _catalog_wire_targets(None)[0]
    except Exception:  # noqa: BLE001 - readers fall back to the raw prompt.
        return None


def _expand_primary_tags(prompt: str, catalog: Any | None) -> str:
    """Expand *prompt*'s tags for reading, keeping the first of a cluster."""

    if catalog is None or "+" not in prompt:
        return prompt
    from sase.project_tags.clusters import primary_project_tag_text

    try:
        return expand_project_tags_with_catalog(
            primary_project_tag_text(prompt), catalog
        )
    except Exception:  # noqa: BLE001 - fall back to the raw prompt.
        return prompt


def effective_vcs_workflow_tag(prompt: str) -> str | None:
    """Return the leading VCS tag for *prompt*, resolving tags first.

    When tags sit side by side, the first one is the prompt's project.
    """

    return effective_vcs_workflow_tag_with_catalog(prompt, _catalog_for_reading(prompt))


def effective_find_vcs_workflow_tag(prompt: str) -> str | None:
    """Return the first VCS tag in *prompt*, resolving tags first.

    When tags sit side by side, the first one is the prompt's project.
    """

    return effective_find_vcs_workflow_tag_with_catalog(
        prompt, _catalog_for_reading(prompt)
    )


def effective_vcs_workflow_tag_with_catalog(
    prompt: str, catalog: Any | None
) -> str | None:
    """Snapshot-only :func:`effective_vcs_workflow_tag` for UI-thread paths.

    Never loads or revalidates the catalog: a ``None`` (cold) catalog skips
    tag expansion and falls back to the raw ``#`` extraction.
    """

    from sase.macro import extract_vcs_workflow_tag
    from sase.project_tags.clusters import leading_project_tag_cluster

    if catalog is not None:
        # The core scanner also sees a cluster behind a ``%{...}`` group, which
        # the leading-tag pattern below stops at.
        cluster = leading_project_tag_cluster(prompt, catalog)
        if cluster is not None:
            ref = cluster.members[0].ref
            return None if ref is None else f"{ref} "
    return extract_vcs_workflow_tag(_expand_primary_tags(prompt, catalog))


def effective_find_vcs_workflow_tag_with_catalog(
    prompt: str, catalog: Any | None
) -> str | None:
    """Snapshot-only :func:`effective_find_vcs_workflow_tag` (never loads)."""

    from sase.macro import find_vcs_workflow_tag

    return find_vcs_workflow_tag(_expand_primary_tags(prompt, catalog))


__all__ = [
    "ProjectTagError",
    "ProjectTagSelection",
    "apply_project_tag_selection",
    "check_submitted_project_tags",
    "effective_find_vcs_workflow_tag",
    "effective_find_vcs_workflow_tag_with_catalog",
    "effective_vcs_workflow_tag",
    "effective_vcs_workflow_tag_with_catalog",
    "expand_project_tags",
    "expand_project_tags_report",
    "expand_project_tags_with_catalog",
    "find_project_tag_trigger",
    "find_project_tags",
    "known_project_tag_for",
    "project_tag_for",
    "scan_project_tags_with_catalog",
    "spell_out_tag_branches",
    "validate_project_tags_for_launch",
    "validate_project_tags_with_catalog",
    "workspace_target_errors",
]
