"""Presentation metadata extracted from stored prompt-history text."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
import re

from sase.macro import extract_project_from_vcs_tag
from sase.macro._directive_types import (
    _DEPRECATED_DIRECTIVES,
    _DIRECTIVE_ALIASES,
    _DIRECTIVE_PATTERN,
    _KNOWN_DIRECTIVES,
)
from sase.macro._exceptions import MacroError
from sase.macro._fenced_blocks import protect_fenced_blocks, unprotect_fenced_blocks
from sase.macro._parsing import find_matching_paren_for_args
from sase.macro._parsing_references import MacroReference, iter_macro_references
from sase.macro._parsing_vcs_refs import (
    _GENERIC_PROJECT_VCS_REF_PATTERN,
    _KNOWN_FALLBACK_VCS_PREFIXES,
)
from sase.macro._parsing_vcs_tags import _DIRECTIVE_PREFIX_RE
from sase.macro.directives import extract_prompt_directives


@dataclass(frozen=True)
class PromptListSummary:
    """Compact prompt metadata for a prompt-history list row."""

    project_prefix: str
    project_ref_display: str
    macros: tuple[str, ...]
    directive_token: str
    clean_preview: str
    project_tags: tuple[str, ...] = ()
    """The ``+<project>`` tags of a prompt that leads with several projects."""


@dataclass(frozen=True)
class PromptPreviewSummary:
    """Verbose prompt metadata for the highlighted prompt preview."""

    vcs_tag: str | None
    macros: tuple[str, ...]
    directives: tuple[str, ...]


@dataclass(frozen=True)
class _PromptSearchMetadata:
    """Lexical metadata needed by prompt search."""

    macros: tuple[str, ...]
    clean_preview: str


@dataclass(frozen=True)
class _DirectiveToken:
    """Known directive occurrence with enough span data for cleanup."""

    name: str
    start: int
    end: int
    suffix: str


@dataclass(frozen=True)
class _PromptControlScan:
    """One protected-text scan shared by prompt metadata projections."""

    protected: str
    fenced_blocks: list[str]
    directives: tuple[_DirectiveToken, ...]
    refs: list[MacroReference]


_DIRECTIVE_RE = re.compile(_DIRECTIVE_PATTERN, re.MULTILINE)
_ALIAS_BY_DIRECTIVE = {
    directive: alias for alias, directive in _DIRECTIVE_ALIASES.items()
}
_DIRECTIVE_SUMMARY_ALIAS_SORT_KEYS = {
    # Keep model/id/auto in their familiar compact-summary order.
    "i": "n",
    "a": "p",
}


@cache
def known_workflow_names() -> frozenset[str]:
    """Return cached VCS workflow names for metadata classification.

    Public so ``sase.workspace_provider.reset_workflow_metadata_caches()``
    can invalidate it alongside every other cache derived from
    ``get_all_workflow_metadata()``.
    """
    from sase.workspace_provider import get_workflow_names

    return frozenset(get_workflow_names()) | _KNOWN_FALLBACK_VCS_PREFIXES


def summarize_prompt_for_list(text: str) -> PromptListSummary:
    """Return compact metadata and cleaned preview text for a history row."""
    scan = _scan_prompt_controls(text)
    workflow_names = known_workflow_names()
    project_tags = _leading_cluster_tags(text)
    if project_tags:
        project_prefix, project_ref_display = "", " ".join(project_tags)
    else:
        project_prefix, project_ref_display = _project_columns(
            _extract_vcs_tag(text), workflow_names
        )

    return PromptListSummary(
        project_prefix=project_prefix,
        project_ref_display=project_ref_display,
        macros=_embedded_macro_chips(scan.refs, workflow_names),
        directive_token=_directive_summary_token(scan.directives),
        clean_preview=_clean_preview_from_scan(scan),
        project_tags=project_tags,
    )


def summarize_prompt_for_preview(text: str) -> PromptPreviewSummary:
    """Return detailed metadata for the highlighted prompt preview."""
    scan = _scan_prompt_controls(text)
    workflow_names = known_workflow_names()

    # Exercise the full directive extractor for preview-only metadata so any
    # current parser behavior stays represented here. Historical prompts can
    # contain stale or duplicate directives, so display falls back to the
    # side-effect-free token scan when extraction rejects them.
    try:
        extract_prompt_directives(text)
    except MacroError:
        pass

    return PromptPreviewSummary(
        vcs_tag=" ".join(_leading_cluster_tags(text)) or _extract_vcs_tag(text),
        macros=_embedded_macro_refs(scan.refs, workflow_names),
        directives=_preview_directive_tokens(scan.directives),
    )


def summarize_prompt_for_search(text: str) -> _PromptSearchMetadata:
    """Return search title/tag metadata from one lexical scan."""
    if not _search_needs_control_scan(text):
        return _PromptSearchMetadata(
            macros=(),
            clean_preview=_plain_clean_preview(text),
        )

    scan = _scan_prompt_controls(text)
    try:
        macros = _embedded_macro_chips(scan.refs, known_workflow_names())
    except Exception:
        macros = ()
    return _PromptSearchMetadata(
        macros=macros,
        clean_preview=_clean_preview_from_scan(scan),
    )


def clean_prompt_preview(text: str) -> str:
    """Strip prompt control tokens and return a collapsed first-line preview."""
    return _clean_preview_from_scan(_scan_prompt_controls(text))


def _scan_prompt_controls(text: str) -> _PromptControlScan:
    """Protect literal zones and scan prompt control tokens once."""
    fenced_blocks: list[str] = []
    protected = protect_fenced_blocks(text, fenced_blocks)
    directives = _scan_known_directives(protected)
    refs = iter_macro_references(protected)
    return _PromptControlScan(
        protected=protected,
        fenced_blocks=fenced_blocks,
        directives=directives,
        refs=refs,
    )


def _search_needs_control_scan(text: str) -> bool:
    """Return whether search metadata may need protected prompt-control parsing."""
    if "#" in text and iter_macro_references(text):
        return True
    if "%" in text and _scan_known_directives(text):
        return True
    return False


def _plain_clean_preview(text: str) -> str:
    stripped = text.strip()
    if not stripped:
        return ""
    return " ".join(stripped.splitlines()[0].split())


def _clean_preview_from_scan(scan: _PromptControlScan) -> str:
    intervals = [(directive.start, directive.end) for directive in scan.directives]
    intervals.extend((ref.start, ref.end) for ref in scan.refs)
    return _clean_preview_from_protected(
        scan.protected,
        scan.fenced_blocks,
        intervals,
    )


def _scan_known_directives(protected: str) -> tuple[_DirectiveToken, ...]:
    """Scan already fence-protected text for known directives."""
    if "%" not in protected:
        return ()

    tokens: list[_DirectiveToken] = []
    for match in _DIRECTIVE_RE.finditer(protected):
        raw_name = match.group(1)
        name = _DIRECTIVE_ALIASES.get(raw_name, raw_name)
        if name not in _KNOWN_DIRECTIVES and name not in _DEPRECATED_DIRECTIVES:
            continue

        end = match.end()
        if match.group(2) is not None:
            paren_end = find_matching_paren_for_args(protected, match.end() - 1)
            if paren_end is not None:
                end = paren_end + 1

        tokens.append(
            _DirectiveToken(
                name=name,
                start=match.start(),
                end=end,
                suffix=protected[match.end(1) : end],
            )
        )
    return tuple(tokens)


def _directive_summary_token(directives: tuple[_DirectiveToken, ...]) -> str:
    """Collapse directives into a compact list-row token."""
    names = {directive.name for directive in directives}
    aliases = sorted(
        (
            alias
            for name in names
            if (alias := _ALIAS_BY_DIRECTIVE.get(name)) is not None
        ),
        key=lambda alias: _DIRECTIVE_SUMMARY_ALIAS_SORT_KEYS.get(alias, alias),
    )
    full_names = sorted(name for name in names if name not in _ALIAS_BY_DIRECTIVE)

    tokens: list[str] = []
    if aliases:
        tokens.append(f"%{''.join(aliases)}")
    tokens.extend(f"%{name}" for name in full_names)
    return " ".join(tokens)


def _preview_directive_tokens(
    directives: tuple[_DirectiveToken, ...],
) -> tuple[str, ...]:
    """Return canonical directive tokens, including argument syntax."""
    return tuple(f"%{directive.name}{directive.suffix}" for directive in directives)


def _embedded_macro_chips(
    refs: list[MacroReference],
    workflow_names: frozenset[str],
) -> tuple[str, ...]:
    """Return deduplicated macro chips without arguments."""
    chips: list[str] = []
    seen: set[str] = set()
    for ref in refs:
        if _is_vcs_reference(ref, workflow_names):
            continue
        chip = f"{ref.marker.value}{ref.name}"
        if chip in seen:
            continue
        seen.add(chip)
        chips.append(chip)
    return tuple(chips)


def _embedded_macro_refs(
    refs: list[MacroReference],
    workflow_names: frozenset[str],
) -> tuple[str, ...]:
    """Return deduplicated macro references with arguments preserved."""
    values: list[str] = []
    seen: set[str] = set()
    for ref in refs:
        if _is_vcs_reference(ref, workflow_names):
            continue
        value = ref.raw.strip()
        if value in seen:
            continue
        seen.add(value)
        values.append(value)
    return tuple(values)


def _is_vcs_reference(
    ref: MacroReference,
    workflow_names: frozenset[str],
) -> bool:
    """Return True when a macro reference is actually a VCS workflow ref."""
    if ref.name in workflow_names:
        return True
    return any(ref.name.startswith(f"{workflow}_") for workflow in workflow_names)


def _project_columns(
    vcs_tag: str | None,
    workflow_names: frozenset[str],
) -> tuple[str, str]:
    """Return the list-row project prefix and basename display ref."""
    if not vcs_tag:
        return "", ""

    workflow = _workflow_from_vcs_tag(vcs_tag, workflow_names)
    if workflow is None:
        return "", ""

    project = extract_project_from_vcs_tag(vcs_tag) or _underscore_ref_from_vcs_tag(
        vcs_tag,
        workflow,
    )
    if project:
        return f"{workflow}:", _basename_ref(project)
    return workflow, ""


def _leading_cluster_tags(text: str) -> tuple[str, ...]:
    """Return the project tags *text* leads with when there are several."""
    from sase.project_tags import leading_project_tag_cluster, peek_project_tag_catalog

    cluster = leading_project_tag_cluster(text, peek_project_tag_catalog())
    return () if cluster is None else tuple(member.tag for member in cluster.members)


def _extract_vcs_tag(text: str) -> str | None:
    """Extract a leading VCS tag, including known fallback VCS prefixes.

    Project tags (``+<project>``) resolve through the tag-aware helper so
    tag-form prompts attribute to the right project.
    """
    from sase.project_display_names import humanize_vcs_refs_in_text
    from sase.project_tags import effective_vcs_workflow_tag

    tag = effective_vcs_workflow_tag(text)
    if tag is None:
        return _extract_fallback_vcs_tag(text)
    if "+" in text:
        # A tag resolves to a directory key, which no label may show. Callers
        # parse the result as a ``#`` ref, so it must not become a tag again.
        tag = humanize_vcs_refs_in_text(tag, project_tags=False)
    return tag


def _extract_fallback_vcs_tag(text: str) -> str | None:
    """Extract leading generic VCS tags like ``#gh:sase`` without a provider."""
    directive_match = _DIRECTIVE_PREFIX_RE.match(text)
    stripped = text[directive_match.end() :] if directive_match else text
    match = _GENERIC_PROJECT_VCS_REF_PATTERN.match(stripped)
    if match is None or match.group("workflow") not in _KNOWN_FALLBACK_VCS_PREFIXES:
        return None

    end = match.end()
    if end < len(stripped) and stripped[end].isspace():
        end += 1
    return stripped[:end]


def _workflow_from_vcs_tag(
    vcs_tag: str,
    workflow_names: frozenset[str],
) -> str | None:
    """Extract the workflow name from a VCS tag."""
    body = vcs_tag.strip()[1:]
    for workflow in sorted(workflow_names, key=len, reverse=True):
        if body == workflow or body.startswith(workflow):
            return workflow
    return None


def _underscore_ref_from_vcs_tag(vcs_tag: str, workflow: str) -> str | None:
    """Extract legacy underscore-style refs like ``#gh_sase``."""
    body = vcs_tag.strip()[1:]
    suffix = body[len(workflow) :]
    for hitl_suffix in ("!!", "??"):
        if suffix.startswith(hitl_suffix):
            suffix = suffix[len(hitl_suffix) :]
            break
    if suffix.startswith("_") and len(suffix) > 1:
        return suffix[1:]
    return None


def _basename_ref(ref: str) -> str:
    """Return the basename part of a project ref."""
    stripped = ref.rstrip("/")
    return stripped.rsplit("/", 1)[-1] if "/" in stripped else stripped


def _clean_preview_from_protected(
    protected: str,
    fenced_blocks: list[str],
    intervals: list[tuple[int, int]],
) -> str:
    """Remove protected-text spans, restore fences, and collapse the preview."""
    cleaned = protected
    for start, end in reversed(_merge_intervals(intervals)):
        cleaned = cleaned[:start] + cleaned[end:]

    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    cleaned = re.sub(r"(?m)^[ \t]+", "", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)

    restored = unprotect_fenced_blocks(cleaned, fenced_blocks).strip()
    if not restored:
        return ""
    first_line = restored.splitlines()[0]
    return " ".join(first_line.split())


def _merge_intervals(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Merge overlapping text spans."""
    normalized = sorted((start, end) for start, end in intervals if start < end)
    if not normalized:
        return []

    merged: list[tuple[int, int]] = [normalized[0]]
    for start, end in normalized[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged
