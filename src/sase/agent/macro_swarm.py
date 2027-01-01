"""Macro swarm expansion at dispatch time.

When a user-prompt segment references a macro whose body contains ``---``
segment separators, expand the macro body once (substituting the call-site's
arguments) and then split the substituted body on ``---``.

A sole reference becomes one prompt per body segment.  A single embedded
reference uses the first body segment as the embeddable prompt part and appends
the remaining body segments as follow-up agent prompts.  Multiple embedded
references fan out independently in document order.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from itertools import count

from sase.agent._macro_swarm_parsing import (
    build_macro_call,
    extract_top_level_macro_reference as _extract_top_level_macro_reference,
    first_invalid_standalone_macro_reference,
    invalid_explicit_macro_message,
    leading_vcs_ref_text,
    prepend_inherited_vcs_ref,
    macro_swarm_references,
)
from sase.agent._macro_swarm_rendering import render_macro_swarm
from sase.agent.project_axis import (
    reject_previous_agent_reference,
    split_segment_by_project,
)
from sase.macro._directive_scan import has_proc_directive
from sase.macro._parsing import MacroReference, MacroReferenceMarker
from sase.macro._processor_lexical import registered_project_namespaces
from sase.macro.loader import get_all_macros
from sase.macro.models import Macro
from sase.macro.queue_role_lines import (
    add_queue_role_lines,
    take_queue_role_lines,
)
from sase.macro.segment_separators import macro_has_segment_separators


class _MacroSwarmError(ValueError):
    """Base class for macro swarm expansion errors."""


class _MacroSwarmUsageError(_MacroSwarmError):
    """Raised when a macro swarm reference is ambiguous or invalid."""


class _MacroSwarmDepthError(_MacroSwarmError):
    """Raised when recursive macro swarm expansion exceeds the depth cap."""


@dataclass(frozen=True)
class _ExpandedMacroSwarmSegment:
    """Expanded segment plus dispatch metadata."""

    prompt: str
    template_group: str | None = None
    swarm_macros: tuple[str, ...] = ()
    project_split_path: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True)
class _SegmentMacros:
    """The macros one segment can call."""

    catalog: dict[str, Macro]
    swarm_names: set[str]


@dataclass
class _MacroCatalogs:
    """Find the macros each segment can call, loading each project's once.

    A segment starts in the project it names, so it calls that project's macros
    wherever it is launched from.
    """

    local_macros: dict[str, Macro]
    default_project: str | None = None
    _loaded: dict[tuple[str | None, ...], _SegmentMacros] = field(default_factory=dict)

    def for_segment(self, segment: str) -> _SegmentMacros:
        from sase.macro._directive_alt_project import launch_target

        _ref, target = launch_target(segment)
        project = target.key if target is not None else self.default_project
        projects = (project, *registered_project_namespaces(segment))
        if projects not in self._loaded:
            catalog: dict[str, Macro] = {}
            for name in dict.fromkeys(projects):
                macros = (
                    get_all_macros() if name is None else get_all_macros(project=name)
                )
                catalog = {**macros, **catalog}
            catalog.update(self.local_macros)
            self._loaded[projects] = _SegmentMacros(
                catalog,
                {
                    name
                    for name, xp in catalog.items()
                    if macro_has_segment_separators(xp)
                },
            )
        return self._loaded[projects]


def _expand_embedded_macro_swarm_reference(
    segment: str,
    ref: MacroReference,
    catalog: dict[str, Macro],
    catalogs: _MacroCatalogs,
    max_depth: int,
    template_group: str | None,
    swarm_macros: tuple[str, ...],
    group_counter: Iterator[int],
    qualification_counter: Iterator[int],
    project_split_counter: Iterator[int],
    project_split_path: tuple[tuple[str, int], ...],
) -> list[_ExpandedMacroSwarmSegment]:
    if max_depth <= 0:
        raise _MacroSwarmDepthError(
            f"macro swarm expansion exceeded max depth at "
            f"#{ref.name} (possible self-reference)"
        )

    call = build_macro_call(ref, [])
    group = template_group or _next_template_group(call.name, group_counter)
    current_swarm_macros = _append_swarm_macro(swarm_macros, call.name)
    sub_segments = render_macro_swarm(
        catalog[call.name],
        call.positional_args,
        call.named_args,
        qualification_counter,
    )
    if not sub_segments:
        reconstructed = segment[: ref.start] + segment[ref.end :]
        return (
            [
                _ExpandedMacroSwarmSegment(
                    reconstructed, group, current_swarm_macros, project_split_path
                )
            ]
            if reconstructed.strip()
            else []
        )

    first = _put_before(segment[: ref.start], sub_segments[0]) + segment[ref.end :]
    follow_ups = _copy_queue_role_lines(
        prepend_inherited_vcs_ref(sub_segments[1:], leading_vcs_ref_text(segment)),
        take_queue_role_lines(segment[: ref.start])[1],
    )
    return _expand_macro_swarms_with_metadata(
        [first, *follow_ups],
        catalogs=catalogs,
        max_depth=max_depth - 1,
        template_group=group,
        swarm_macros=current_swarm_macros,
        group_counter=group_counter,
        qualification_counter=qualification_counter,
        project_split_counter=project_split_counter,
        project_split_path=project_split_path,
    )


def _expand_multiple_embedded_macro_swarm_references(
    segment: str,
    refs: list[MacroReference],
    catalog: dict[str, Macro],
    catalogs: _MacroCatalogs,
    max_depth: int,
    strict_segment_check: bool,
    swarm_macros: tuple[str, ...],
    group_counter: Iterator[int],
    qualification_counter: Iterator[int],
    project_split_counter: Iterator[int],
    project_split_path: tuple[tuple[str, int], ...],
) -> list[_ExpandedMacroSwarmSegment]:
    """Expand multiple embedded macro swarm refs in document order.

    The leading prose before the first reference attaches to the first generated
    segment only.  Text between references and after the last reference is
    intentionally discarded, except that each swarm gets every queue role line
    before it.
    """
    if max_depth <= 0:
        raise _MacroSwarmDepthError(
            f"macro swarm expansion exceeded max depth at "
            f"#{refs[0].name} (possible self-reference)"
        )

    leading_prose = segment[: refs[0].start]
    inherited_vcs_ref = leading_vcs_ref_text(segment)
    expanded: list[_ExpandedMacroSwarmSegment] = []
    role_lines: tuple[str, ...] = ()
    previous_end = 0
    for index, ref in enumerate(refs):
        role_lines += take_queue_role_lines(segment[previous_end : ref.start])[1]
        previous_end = ref.end
        call = build_macro_call(ref, [])
        group = _next_template_group(call.name, group_counter)
        current_swarm_macros = _append_swarm_macro(swarm_macros, call.name)
        sub_segments = render_macro_swarm(
            catalog[call.name],
            call.positional_args,
            call.named_args,
            qualification_counter,
        )
        if not sub_segments:
            continue
        if index == 0:
            sub_segments[0] = _put_before(leading_prose, sub_segments[0])
            inherited_tail = _copy_queue_role_lines(
                prepend_inherited_vcs_ref(sub_segments[1:], inherited_vcs_ref),
                role_lines,
            )
            sub_segments = [sub_segments[0], *inherited_tail]
        else:
            sub_segments = _copy_queue_role_lines(
                prepend_inherited_vcs_ref(sub_segments, inherited_vcs_ref),
                role_lines,
            )
        expanded.extend(
            _expand_macro_swarms_with_metadata(
                sub_segments,
                catalogs=catalogs,
                max_depth=max_depth - 1,
                strict_segment_check=strict_segment_check,
                template_group=group,
                swarm_macros=current_swarm_macros,
                group_counter=group_counter,
                qualification_counter=qualification_counter,
                project_split_counter=project_split_counter,
                project_split_path=project_split_path,
            )
        )
    return expanded


def expand_macro_swarms_with_metadata(
    segments: list[str],
    local_macros: dict[str, Macro] | None = None,
    *,
    project: str | None = None,
    max_depth: int = 8,
    _strict_segment_check: bool = True,
    group_counter: Iterator[int] | None = None,
    qualification_counter: Iterator[int] | None = None,
    project_split_counter: Iterator[int] | None = None,
) -> list[_ExpandedMacroSwarmSegment]:
    """Expand any macro swarm references in *segments* into sub-segments.

    For each segment:
        * If the segment is a sole top-level reference (per
          :func:`extract_top_level_macro_reference`) to a macro whose body
          contains ``---`` separators, substitute the call's args into the
          macro body and split the result on ``---``.  The call site's
          leading directives (e.g. ``%id:custom``) attach to the *first*
          sub-segment only. ``%queue(..., role=...)`` lines reach every one.
        * If the segment contains multiple macro swarm references, each
          reference fans out in document order.  Leading prose attaches to the
          first generated segment; inter-reference and trailing prose is
          discarded.
        * If the segment starts with an alternation that picks the project
          (``%{+bob-cli | +sase}``), each project gets its own complete
          expansion, with its own template groups.
        * Otherwise, the segment is passed through unchanged.

    Recursion: each sub-segment is fed back through this function with
    ``max_depth - 1`` so a macro swarm can compose another macro swarm.
    When *max_depth* is exhausted on a still-qualifying reference,
    :class:`ValueError` is raised.

    A segment calls the macros of the project it names. *project* is the one for
    segments that name none; it defaults to the current directory's project.

    Raises:
        _MacroSwarmUsageError: A segment uses the standalone marker for
            an ordinary embeddable macro.
        ValueError: Recursive expansion exceeded *max_depth*.
        DirectiveError: A swarm that runs once per project starts with a bare
            ``%wait`` or ``#fork``.

    ``group_counter`` and ``qualification_counter`` let callers that expand
    segments one call at a time (e.g. per-segment ``segment_extra_env``
    launches) share independent invocation counters. Distinct invocations of
    the same macro then collide on neither template groups nor keyed-marker
    namespaces.
    """
    return _expand_macro_swarms_with_metadata(
        segments,
        catalogs=_MacroCatalogs(dict(local_macros or {}), project),
        max_depth=max_depth,
        strict_segment_check=_strict_segment_check,
        swarm_macros=(),
        group_counter=group_counter if group_counter is not None else count(),
        qualification_counter=(
            qualification_counter if qualification_counter is not None else count()
        ),
        project_split_counter=(
            project_split_counter if project_split_counter is not None else count()
        ),
        project_split_path=(),
    )


def _expand_macro_swarms_with_metadata(
    segments: list[str],
    *,
    catalogs: _MacroCatalogs,
    max_depth: int,
    strict_segment_check: bool = True,
    template_group: str | None = None,
    swarm_macros: tuple[str, ...],
    group_counter: Iterator[int],
    qualification_counter: Iterator[int],
    project_split_counter: Iterator[int],
    project_split_path: tuple[tuple[str, int], ...],
) -> list[_ExpandedMacroSwarmSegment]:
    from sase.project_tags import rewrite_project_tag_clusters_for_launch

    segments = [
        rewrite_project_tag_clusters_for_launch(segment) for segment in segments
    ]

    # Fast path: if no segment contains '#', no macro reference is possible.
    if not any("#" in seg for seg in segments):
        return [
            _ExpandedMacroSwarmSegment(
                seg, template_group, swarm_macros, project_split_path
            )
            for seg in segments
        ]

    expanded: list[_ExpandedMacroSwarmSegment] = []
    for segment in segments:
        if "#" not in segment:
            expanded.append(
                _ExpandedMacroSwarmSegment(
                    segment, template_group, swarm_macros, project_split_path
                )
            )
            continue
        macros = catalogs.for_segment(segment)
        catalog, swarm_names = macros.catalog, macros.swarm_names
        project_copies = (
            split_segment_by_project(segment)
            if macro_swarm_references(segment, swarm_names)
            else None
        )
        if project_copies is not None:
            split_group = f"project_split:{next(project_split_counter)}"
            for branch_index, copy in enumerate(project_copies):
                # No shared template group: each project's swarm allocates its
                # own names, and therefore its own clan.
                records = _expand_macro_swarms_with_metadata(
                    [copy],
                    catalogs=catalogs,
                    max_depth=max_depth,
                    strict_segment_check=strict_segment_check,
                    swarm_macros=swarm_macros,
                    group_counter=group_counter,
                    qualification_counter=qualification_counter,
                    project_split_counter=project_split_counter,
                    project_split_path=(
                        *project_split_path,
                        (split_group, branch_index),
                    ),
                )
                if records:
                    reject_previous_agent_reference(records[0].prompt)
                expanded.extend(records)
            continue
        call = _extract_top_level_macro_reference(segment, set(catalog))
        if call is not None and call.name in swarm_names:
            if max_depth <= 0:
                raise _MacroSwarmDepthError(
                    f"macro swarm expansion exceeded max depth at "
                    f"#{call.name} (possible self-reference)"
                )
            group = template_group or _next_template_group(call.name, group_counter)
            current_swarm_macros = _append_swarm_macro(swarm_macros, call.name)
            xp = catalog[call.name]
            sub_segments = render_macro_swarm(
                xp,
                call.positional_args,
                call.named_args,
                qualification_counter,
            )
            if not sub_segments:
                # A macro body that had separators but produces no content
                # after substitution (e.g. all-empty segments): drop entirely.
                continue
            sub_segments = prepend_inherited_vcs_ref(
                sub_segments, call.leading_vcs_ref_text
            )
            if call.leading_directive_prefix:
                sub_segments = [
                    _put_before(call.leading_directive_prefix, sub_segments[0]),
                    *_copy_queue_role_lines(
                        sub_segments[1:],
                        take_queue_role_lines(call.leading_directive_prefix)[1],
                    ),
                ]
            recursively_expanded = _expand_macro_swarms_with_metadata(
                sub_segments,
                catalogs=catalogs,
                max_depth=max_depth - 1,
                strict_segment_check=strict_segment_check,
                template_group=group,
                swarm_macros=current_swarm_macros,
                group_counter=group_counter,
                qualification_counter=qualification_counter,
                project_split_counter=project_split_counter,
                project_split_path=project_split_path,
            )
            expanded.extend(recursively_expanded)
        elif call is not None and call.marker is MacroReferenceMarker.STANDALONE:
            raise _MacroSwarmUsageError(
                invalid_explicit_macro_message(
                    MacroReference(
                        marker=call.marker,
                        name=call.name,
                        start=0,
                        end=0,
                        raw=call.raw,
                    )
                )
            )
        else:
            invalid_standalone = first_invalid_standalone_macro_reference(
                segment, catalog, swarm_names
            )
            if invalid_standalone is not None:
                raise _MacroSwarmUsageError(
                    invalid_explicit_macro_message(invalid_standalone)
                )

            if strict_segment_check:
                macro_swarm_refs = macro_swarm_references(segment, swarm_names)
                if len(macro_swarm_refs) == 1:
                    expanded.extend(
                        _expand_embedded_macro_swarm_reference(
                            segment,
                            macro_swarm_refs[0],
                            catalog,
                            catalogs,
                            max_depth,
                            template_group,
                            swarm_macros,
                            group_counter,
                            qualification_counter,
                            project_split_counter,
                            project_split_path,
                        )
                    )
                    continue
                if len(macro_swarm_refs) > 1:
                    expanded.extend(
                        _expand_multiple_embedded_macro_swarm_references(
                            segment,
                            macro_swarm_refs,
                            catalog,
                            catalogs,
                            max_depth,
                            strict_segment_check,
                            swarm_macros,
                            group_counter,
                            qualification_counter,
                            project_split_counter,
                            project_split_path,
                        )
                    )
                    continue
            expanded.append(
                _ExpandedMacroSwarmSegment(
                    segment, template_group, swarm_macros, project_split_path
                )
            )

    return expanded


def _put_before(text: str, member: str) -> str:
    """Attach the call site's leading *text* to a swarm's first *member*."""
    if has_proc_directive(member):
        # A proc has no role. The line is for the members that do.
        text, _role_lines = take_queue_role_lines(text)
    return f"{text}{member}"


def _copy_queue_role_lines(members: list[str], lines: tuple[str, ...]) -> list[str]:
    """Give each of *members* that is an agent the role lines of its swarm.

    A swarm inside a member passes them on, because they then precede its call.
    """
    return [
        member if has_proc_directive(member) else add_queue_role_lines(member, lines)
        for member in members
    ]


def _next_template_group(name: str, group_counter: Iterator[int]) -> str:
    return f"macro:{name}:{next(group_counter)}"


def _append_swarm_macro(swarm_macros: tuple[str, ...], name: str) -> tuple[str, ...]:
    if name in swarm_macros:
        return swarm_macros
    return (*swarm_macros, name)


__all__ = [
    "expand_macro_swarms_with_metadata",
    "_extract_top_level_macro_reference",
    "macro_has_segment_separators",
]
