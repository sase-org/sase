"""Fan-out child naming for ``%alt`` / ``%model`` launch plans."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ._directive_alt_project import project_fanout_suffixes, safe_fanout_suffix
from ._directive_types import _DIRECTIVE_ALIASES, _DIRECTIVE_PATTERN
from ._disabled_regions import (
    protect_disabled_regions,
    unprotect_disabled_regions,
)
from ._exceptions import DirectiveError
from ._fenced_blocks import protect_fenced_blocks, unprotect_fenced_blocks
from ._parsing import find_matching_paren_for_args, parse_args
from .effort import split_model_effort
from .read_only import active_read_only_expansion

if TYPE_CHECKING:
    from sase.core.agent_launch_wire import LaunchFanoutPlanWire, LaunchFanoutSlotWire

    from .models import Macro


@dataclass(frozen=True)
class _NamedFanoutPrompt:
    prompt: str
    name_generated: bool


def _strip_model_alias_prefix(value: str) -> str:
    from sase.llm_provider.config import strip_model_alias_prefix

    return strip_model_alias_prefix(value)


def _extract_first_model_value(prompt: str) -> str | None:
    """Return the value of the first ``%model`` / ``%m`` directive in *prompt*.

    Used to identify the model bound to each sub-prompt produced by alt
    splitting.  Returns ``None`` if no directive is present, ignores
    fenced/disabled regions, and returns the empty string for a bare
    directive. A trailing ``@<effort>`` suffix is stripped so the value names
    the clean model; backtick-literal values keep their ``@`` verbatim.
    """
    if "%" not in prompt:
        return None

    fenced: list[str] = []
    protected = protect_fenced_blocks(prompt, fenced)
    disabled: list[str] = []
    protected = protect_disabled_regions(protected, disabled)

    for match in re.finditer(_DIRECTIVE_PATTERN, protected, re.MULTILINE):
        raw_name = match.group(1)
        resolved = _DIRECTIVE_ALIASES.get(raw_name, raw_name)
        if resolved != "model":
            continue
        if match.group(2) is not None:
            paren_start = match.end() - 1
            paren_end = find_matching_paren_for_args(protected, paren_start)
            if paren_end is None:
                return None
            inner = protected[paren_start + 1 : paren_end]
            args, _ = parse_args(inner)
            if not args:
                return None
            clean_model, _ = split_model_effort(args[0])
            return _strip_model_alias_prefix(clean_model)
        colon_arg = match.group(3)
        if colon_arg is not None:
            if colon_arg.startswith("`") and colon_arg.endswith("`"):
                return colon_arg[1:-1]
            clean_model, _ = split_model_effort(colon_arg)
            return _strip_model_alias_prefix(clean_model)
        return None
    return None


def _extract_and_strip_name_directive(
    prompt: str,
) -> tuple[str, str | None, bool, dict[str, str]]:
    """Strip the first ``%id`` / ``%i`` directive from *prompt*.

    Returns ``(prompt_without_name, raw_value, was_bare, named_args)``.
    ``raw_value`` is ``None`` if no directive existed, an empty string if the
    directive was bare; ``was_bare`` is ``True`` only in the latter case.
    Keyword arguments are retained so child-name injection cannot discard
    identity metadata such as ``tribe=``.
    Trailing newline is absorbed when the directive owns its line.
    """
    if "%" not in prompt:
        return prompt, None, False, {}

    fenced: list[str] = []
    protected = protect_fenced_blocks(prompt, fenced)
    disabled: list[str] = []
    protected = protect_disabled_regions(protected, disabled)

    raw_value: str | None = None
    named_args: dict[str, str] = {}
    span: tuple[int, int] | None = None

    for match in re.finditer(_DIRECTIVE_PATTERN, protected, re.MULTILINE):
        raw_name = match.group(1)
        resolved = _DIRECTIVE_ALIASES.get(raw_name, raw_name)
        if resolved != "id":
            continue

        match_end = match.end()
        if match.group(2) is not None:
            paren_start = match.end() - 1
            paren_end = find_matching_paren_for_args(protected, paren_start)
            if paren_end is not None:
                inner = protected[paren_start + 1 : paren_end]
                args, named_args = parse_args(inner)
                raw_value = args[0] if args else ""
                match_end = paren_end + 1
            else:
                raw_value = ""
        elif match.group(3) is not None:
            colon_arg = match.group(3)
            if colon_arg.startswith("`") and colon_arg.endswith("`"):
                raw_value = colon_arg[1:-1]
            else:
                raw_value = colon_arg
        else:
            raw_value = ""

        span_start, span_end = match.start(), match_end
        if (
            span_end < len(protected)
            and protected[span_end] == "\n"
            and (span_start == 0 or protected[span_start - 1] == "\n")
        ):
            span_end += 1
        span = (span_start, span_end)
        break

    if span is None:
        result = unprotect_disabled_regions(protected, disabled)
        return unprotect_fenced_blocks(result, fenced), None, False, {}

    s, e = span
    stripped = protected[:s] + protected[e:]
    stripped = unprotect_disabled_regions(stripped, disabled)
    stripped = unprotect_fenced_blocks(stripped, fenced)
    return stripped, raw_value, not raw_value, named_args


def append_explicit_name_suffix(prompt: str, suffix: str, *, project_count: int) -> str:
    """Rename every explicitly named ``%id`` in *prompt* to ``<name>.<suffix>``.

    Each directive is rewritten where it stands and keeps its keyword
    arguments. A bare or keyword-only ``%id`` stays as typed: the agent names
    itself. *prompt* is the copy for one of *project_count* projects, so a
    ``session=`` in it raises.
    """
    if "%" not in prompt:
        return prompt

    fenced: list[str] = []
    protected = protect_fenced_blocks(prompt, fenced)
    disabled: list[str] = []
    protected = protect_disabled_regions(protected, disabled)

    replacements: list[tuple[int, int, str]] = []
    for match in re.finditer(_DIRECTIVE_PATTERN, protected, re.MULTILINE):
        if _DIRECTIVE_ALIASES.get(match.group(1), match.group(1)) != "id":
            continue
        end = match.end()
        named_args: dict[str, str] = {}
        if match.group(2) is not None:
            paren_end = find_matching_paren_for_args(protected, match.end() - 1)
            if paren_end is None:
                continue
            args, named_args = parse_args(protected[match.end() : paren_end])
            end = paren_end + 1
        else:
            args = [(match.group(3) or "").strip("`")]
        if not args or not args[0]:
            continue
        _reject_session_fanout(named_args, f"agents in {project_count} projects")
        directive = _id_directive([f"{args[0]}.{suffix}", *args[1:]], named_args)
        replacements.append((match.start(), end, directive))

    for start, end, directive in reversed(replacements):
        protected = protected[:start] + directive + protected[end:]
    protected = unprotect_disabled_regions(protected, disabled)
    return unprotect_fenced_blocks(protected, fenced)


def _reject_session_fanout(named_args: dict[str, str], started: str) -> None:
    """Raise if an ``%id`` about to be renamed for one of several agents joins a session."""
    session = named_args.get("session")
    if session is not None:
        raise DirectiveError(
            f"`%id(..., session={session})` continues one agent, but this prompt "
            f"would start {started}. Drop `session=`, or write a prompt that "
            "starts one agent."
        )


def runtime_label_for_model(model: str) -> str:
    """Resolve through the compatibility facade so existing patches keep working."""
    from ._directive_alt import (
        runtime_label_for_model as facade_runtime_label_for_model,
    )

    return facade_runtime_label_for_model(model)


def _model_value_for_naming(
    model: str,
    *,
    extra_macros: dict[str, Macro] | None = None,
) -> str:
    """Resolve macro shorthand and configured aliases for naming only."""
    from sase.llm_provider.config import resolve_model_alias

    model = _strip_model_alias_prefix(model)
    if "#" not in model:
        return resolve_model_alias(model)

    from .processor import process_macro_references

    expanded = process_macro_references(
        model,
        extra_macros=extra_macros or None,
    ).strip()
    if expanded == model:
        return resolve_model_alias(model)
    return resolve_model_alias(expanded)


def _model_disambiguator_for_naming(raw_model: str, label_model: str) -> str:
    """Return the model text used after ``<runtime>-`` in agent names."""
    if raw_model.startswith("#") and label_model == raw_model:
        return raw_model[1:]
    return label_model


def _model_suffix_value(model: str) -> str:
    """Return the provider-local model value used for alias/fallback suffixes."""
    from sase.llm_provider.registry import resolve_model_provider

    _, resolved_model = resolve_model_provider(_strip_model_alias_prefix(model))
    return resolved_model


def _inject_name_directive(
    prompt: str,
    name: str,
    named_args: dict[str, str],
) -> str:
    """Prepend a concrete ``%id`` line while preserving keyword arguments."""
    return f"{_id_directive([name], named_args)}\n{prompt}"


def _id_directive(positional_args: list[str], named_args: dict[str, str]) -> str:
    if not named_args and len(positional_args) == 1:
        return f"%id:{positional_args[0]}"
    parts = [_format_id_arg(value) for value in positional_args]
    parts.extend(f"{key}={_format_id_arg(value)}" for key, value in named_args.items())
    return f"%id({', '.join(parts)})"


def _format_id_arg(value: str) -> str:
    if value and not any(char.isspace() or char in ",()=" for char in value):
        return value
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def apply_fanout_naming(
    plan: LaunchFanoutPlanWire,
    *,
    extra_macros: dict[str, Macro] | None = None,
) -> list[str]:
    """Compatibility wrapper returning only per-slot fan-out prompt text."""
    return [
        named.prompt
        for named in apply_fanout_naming_with_metadata(
            plan,
            extra_macros=extra_macros,
        )
    ]


def apply_fanout_naming_with_metadata(
    plan: LaunchFanoutPlanWire,
    *,
    extra_macros: dict[str, Macro] | None = None,
) -> list[_NamedFanoutPrompt]:
    """Add ``%id:<base>.<id>`` to each named child of a fan-out plan.

    The base name is taken from the first explicit ``%id`` directive found
    across the slots; if none, a resume-derived or auto name is generated once
    and shared.  Multi-model fan-outs preserve the existing runtime/model
    suffixes unless a named ``%alt`` branch supplies the slot identity, and an
    alternation that picks the project names its children by project.
    """
    slots = list(plan.slots)
    sub_prompts = [slot.prompt for slot in slots]
    suffixes = fanout_slot_suffixes(slots, extra_macros=extra_macros)
    if all(suffix is None for suffix in suffixes):
        return [
            _NamedFanoutPrompt(prompt=sub, name_generated=False) for sub in sub_prompts
        ]

    base: str | None = None
    for sub in sub_prompts:
        _, value, was_bare, named_args = _extract_and_strip_name_directive(sub)
        _reject_session_fanout(named_args, f"{len(slots)} agents")
        if base is None and value and not was_bare:
            base = value

    name_generated = base is None
    if not base:
        from sase.agent.names import (
            agent_name_allocation_lock,
            allocate_resume_name,
            allocate_wait_name,
            resume_agent_name_template,
            single_wait_agent_name,
            sole_resume_agent_name,
            wait_agent_name_template,
        )

        resume_target = sole_resume_agent_name(sub_prompts[0])
        wait_target = None if resume_target else single_wait_agent_name(sub_prompts[0])
        if wait_target is not None:
            from sase.core.agent_tribe import parse_tribe_reference

            if parse_tribe_reference(wait_target) is not None:
                wait_target = None
        read_only = active_read_only_expansion() is not None
        if resume_target:
            if read_only:
                # Planning allocates no name, so show the template instead.
                base = resume_agent_name_template(resume_target)
            else:
                with agent_name_allocation_lock():
                    base = allocate_resume_name(resume_target)
        elif wait_target:
            if read_only:
                base = wait_agent_name_template(wait_target)
            else:
                with agent_name_allocation_lock():
                    base = allocate_wait_name(wait_target)
        else:
            # No explicit, resume-derived, or wait-derived base exists. Treat
            # the generated base as the generic auto-name template; parent-side
            # launch planning will allocate the concrete token, and grouped
            # fan-out slots can share that token atomically.
            base = "@"

    out: list[_NamedFanoutPrompt] = []
    for sub, suffix in zip(sub_prompts, suffixes, strict=True):
        if suffix is None:
            out.append(_NamedFanoutPrompt(prompt=sub, name_generated=False))
            continue
        stripped, _, _, named_args = _extract_and_strip_name_directive(sub)
        out.append(
            _NamedFanoutPrompt(
                prompt=_inject_name_directive(
                    stripped,
                    f"{base}.{suffix}",
                    named_args,
                ),
                name_generated=name_generated,
            )
        )
    return out


def fanout_slot_suffixes(
    slots: list[LaunchFanoutSlotWire],
    *,
    extra_macros: dict[str, Macro] | None = None,
) -> list[str | None]:
    """Return the name suffix a launch gives each of one fan-out's *slots*."""
    models_per_sub = [fanout_slot_model(slot) for slot in slots]
    label_models_per_sub = [
        _model_value_for_naming(model, extra_macros=extra_macros)
        if model is not None
        else None
        for model in models_per_sub
    ]
    return _fanout_suffixes(
        slots,
        models_per_sub=models_per_sub,
        label_models_per_sub=label_models_per_sub,
        distinct_label_models=[m for m in dict.fromkeys(label_models_per_sub) if m],
    )


def fanout_slot_model(slot: LaunchFanoutSlotWire) -> str | None:
    """Return the model *slot* names, or ``None`` when it uses the default."""
    if slot.model is not None:
        return _strip_model_alias_prefix(slot.model)
    return _extract_first_model_value(slot.prompt)


def project_slot_suffixes(
    slots: list[LaunchFanoutSlotWire],
) -> list[str | None]:
    """Return the suffix of each slot when slots differ only in their project.

    These are the suffixes the same branches get as an ordinary fan-out: an
    authored branch name, else the project's name, else the branch number.
    """
    no_models: list[str | None] = [None] * len(slots)
    return _fanout_suffixes(
        slots,
        models_per_sub=no_models,
        label_models_per_sub=no_models,
        distinct_label_models=[],
    )


def _fanout_suffixes(
    slots: list[LaunchFanoutSlotWire],
    *,
    models_per_sub: list[str | None],
    label_models_per_sub: list[str | None],
    distinct_label_models: list[str],
) -> list[str | None]:
    """Return each slot's suffix: its ``alt_id`` with model and project names.

    Each axis renames only its own ``alt_id`` component, so the two compose in
    source order. A renaming that leaves two slots with the same suffix is
    dropped for the whole group.
    """
    model_suffix_for = _model_suffixes(
        models_per_sub=models_per_sub,
        label_models_per_sub=label_models_per_sub,
        distinct_label_models=distinct_label_models,
    )
    component_lists = [slot.alt_id.split(".") if slot.alt_id else [] for slot in slots]
    model_axis = _detect_axis(component_lists, label_models_per_sub)

    by_model: list[list[str]] = []
    for slot, label_model, components in zip(
        slots,
        label_models_per_sub,
        component_lists,
        strict=True,
    ):
        renamed = list(components)
        if (
            model_axis is not None
            and label_model in model_suffix_for
            and not _alt_id_has_named_component(slot.alt_id)
        ):
            renamed[model_axis] = model_suffix_for[label_model]
        by_model.append(renamed)

    project_suffixes = project_fanout_suffixes([slot.prompt for slot in slots])
    project_axis = _detect_project_axis(component_lists, project_suffixes)
    # A component that sets both the project and the model is named by model.
    if project_axis is not None and project_axis != model_axis:
        by_project = [
            _rename_unnamed_component(components, project_axis, project_suffix)
            for components, project_suffix in zip(
                by_model, project_suffixes, strict=True
            )
        ]
        suffixes = _join_suffix_components(by_project)
        if not _has_duplicate_suffixes(suffixes):
            return suffixes

    suffixes = _join_suffix_components(by_model)
    if _has_duplicate_suffixes(suffixes):
        suffixes = _join_suffix_components(component_lists)
    return suffixes


def _join_suffix_components(component_lists: list[list[str]]) -> list[str | None]:
    return [safe_fanout_suffix(".".join(components)) for components in component_lists]


def _rename_unnamed_component(
    components: list[str],
    index: int,
    name: str | None,
) -> list[str]:
    """Replace the number at *index* with *name*; an authored branch id stays."""
    if name is None or _alt_id_has_named_component(components[index]):
        return components
    return [*components[:index], name, *components[index + 1 :]]


def _detect_axis(
    component_lists: list[list[str]],
    values: list[str | None],
) -> int | None:
    """Return the one ``alt_id`` component that alone decides each slot's value."""
    max_component_count = max(
        (len(components) for components in component_lists), default=0
    )
    candidates: list[int] = []
    for index in range(max_component_count):
        component_values: dict[str, str | None] = {}
        valid = True
        for components, value in zip(component_lists, values, strict=True):
            if index >= len(components) or not components[index]:
                valid = False
                break
            previous = component_values.setdefault(components[index], value)
            if previous != value:
                valid = False
                break
        if not valid:
            continue
        distinct = {value for value in component_values.values() if value is not None}
        if len(distinct) >= 2:
            candidates.append(index)
    if len(candidates) == 1:
        return candidates[0]
    return None


def _detect_project_axis(
    component_lists: list[list[str]],
    project_suffixes: list[str | None],
) -> int | None:
    """Return the project axis, or ``None`` if any slot has no known project."""
    if any(suffix is None for suffix in project_suffixes):
        return None
    return _detect_axis(component_lists, project_suffixes)


def _has_duplicate_suffixes(suffixes: list[str | None]) -> bool:
    concrete_suffixes = [suffix for suffix in suffixes if suffix is not None]
    return len(set(concrete_suffixes)) != len(concrete_suffixes)


def _model_suffixes(
    *,
    models_per_sub: list[str | None],
    label_models_per_sub: list[str | None],
    distinct_label_models: list[str],
) -> dict[str, str]:
    if len(distinct_label_models) < 2:
        return {}

    from sase.llm_provider.registry import model_short_alias_map

    aliases = model_short_alias_map()
    runtime_for = {m: runtime_label_for_model(m) for m in distinct_label_models}
    runtime_count: dict[str, int] = {}
    for r in runtime_for.values():
        runtime_count[r] = runtime_count.get(r, 0) + 1
    suffix_for: dict[str, str] = {}
    raw_for_label = {
        label: raw
        for raw, label in zip(models_per_sub, label_models_per_sub, strict=True)
        if raw is not None and label is not None
    }
    for m in distinct_label_models:
        r = runtime_for[m]
        if runtime_count[r] > 1:
            suffix_value = _model_suffix_value(m)
            short = aliases.get(m) or aliases.get(suffix_value)
            if short is None:
                short = _model_disambiguator_for_naming(
                    raw_for_label[m],
                    suffix_value,
                )
            suffix_for[m] = safe_fanout_suffix(f"{r}-{short}") or r
        else:
            suffix_for[m] = r
    # Aliases can collide (two distinct models mapped to the same short
    # form); fall back to raw model names for the colliding runtime so
    # spawned agent names stay distinct.
    if len(set(suffix_for.values())) != len(suffix_for):
        for m in distinct_label_models:
            r = runtime_for[m]
            if runtime_count[r] > 1:
                suffix_value = _model_suffix_value(m)
                disambiguator = _model_disambiguator_for_naming(
                    raw_for_label[m],
                    suffix_value,
                )
                suffix_for[m] = safe_fanout_suffix(f"{r}-{disambiguator}") or r
    return suffix_for


def _alt_id_has_named_component(alt_id: str | None) -> bool:
    if not alt_id:
        return False
    return any(not part.isdigit() for part in alt_id.split(".") if part)
