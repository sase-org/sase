"""Public prompt directive extraction implementation."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from sase.macro.code_value import CodeDirectiveScan, CodeValue

    from ._directive_collect_state import CollectedDirectives


from ._directive_collect import collect_prompt_directive_matches
from ._directive_shorthand import preprocess_directive_double_colon_shorthand
from ._directive_types import PromptDirectives
from ._directive_values import (
    expand_multi_directive_args,
    expand_single_directive_args,
    normalize_model_directive,
    parse_repeat_count,
    parse_tribe_name,
    resolve_agent_tab,
    resolve_clan_tribe,
    resolve_clan_summary,
    resolve_clan_summary_script,
    resolve_clan_membership,
    resolve_launch_bead_id,
    resolve_auto_argument,
    resolve_auto_mode,
    resolve_dispatch_target,
    resolve_name_template,
    resolve_model_alias_overrides,
    resolve_reasoning_effort,
    resolve_wait_agent_args,
    resolve_wait_bead_args,
    resolve_wait_identifier_args,
    resolve_wait_templates,
    resolve_wait_time_args,
)
from ._disabled_regions import (
    protect_disabled_regions,
    strip_disabled_region_markers,
    unprotect_disabled_regions,
)
from ._exceptions import DirectiveError
from ._fenced_blocks import protect_fenced_blocks, unprotect_fenced_blocks
from ._parsing_args import process_text_block


def _reveal_value(value: Any, reveal: Callable[[str], str]) -> Any:
    """Restore guard-hidden text inside one collected directive value."""
    if isinstance(value, str):
        return reveal(value)
    if isinstance(value, list):
        return [_reveal_value(item, reveal) for item in value]
    if isinstance(value, tuple):
        return tuple(_reveal_value(item, reveal) for item in value)
    if isinstance(value, dict):
        return {key: _reveal_value(item, reveal) for key, item in value.items()}
    return value


def _reveal_collected_values(
    collected: CollectedDirectives,
    reveal: Callable[[str], str],
) -> None:
    """Reveal guard-hidden text in collected directive values.

    Directive structure is collected while generated spans stay hidden so
    interpolated data lines never parse as directives; values are revealed
    here, before validation, so macro-expanded arguments validate as the
    real text. Removal spans, literal directive names, and owned code
    blocks stay exactly as collected.
    """
    collected.seen = {key: reveal(arg) for key, arg in collected.seen.items()}
    collected.seen_source = {
        key: reveal(arg) for key, arg in collected.seen_source.items()
    }
    collected.seen_multi = {
        key: [reveal(arg) for arg in args] for key, args in collected.seen_multi.items()
    }
    collected.wait_unit_args = [reveal(arg) for arg in collected.wait_unit_args]
    collected.wait_proc_args = [reveal(arg) for arg in collected.wait_proc_args]
    collected.wait_bead_args = [reveal(arg) for arg in collected.wait_bead_args]
    collected.wait_hood_args = [reveal(arg) for arg in collected.wait_hood_args]
    collected.wait_time_args = [reveal(arg) for arg in collected.wait_time_args]
    collected.wait_occurrences = [
        {key: _reveal_value(arg, reveal) for key, arg in occurrence.items()}
        for occurrence in collected.wait_occurrences
    ]
    collected.queue_occurrences = [
        {key: _reveal_value(arg, reveal) for key, arg in occurrence.items()}
        for occurrence in collected.queue_occurrences
    ]
    collected.hold_occurrences = [
        {key: _reveal_value(arg, reveal) for key, arg in occurrence.items()}
        for occurrence in collected.hold_occurrences
    ]
    collected.model_alias_overrides = {
        key: reveal(arg) for key, arg in collected.model_alias_overrides.items()
    }
    if collected.clan_tribe_arg is not None:
        collected.clan_tribe_arg = reveal(collected.clan_tribe_arg)
    if collected.clan_summary_arg is not None:
        collected.clan_summary_arg = reveal(collected.clan_summary_arg)
    if collected.clan_summary_script_arg is not None:
        collected.clan_summary_script_arg = reveal(collected.clan_summary_script_arg)
    if collected.name_clan_arg is not None:
        collected.name_clan_arg = reveal(collected.name_clan_arg)
    if collected.name_agent_session_args is not None:
        first, second = collected.name_agent_session_args
        collected.name_agent_session_args = (reveal(first), reveal(second))
    collected.proc_options = {
        key: reveal(arg) for key, arg in collected.proc_options.items()
    }


def extract_prompt_directives(
    prompt: str,
    *,
    strip_disabled_markers: bool = True,
    process_references: Callable[[str], str],
    reveal_values: Callable[[str], str] | None = None,
) -> tuple[str, PromptDirectives]:
    """Extract ``%id`` directives from a prompt.

    Args:
        reveal_values: Optional hook restoring guard-hidden text inside
            collected directive values before validation. The prompt itself
            stays protected so interpolated data lines never parse as
            directives; pass a guard's unwrap when the prompt carries
            guard tokens from macro expansion or source rendering.
    """
    original_prompt = prompt
    if "%" not in prompt:
        return prompt, PromptDirectives()

    from sase.core.agent_launch_facade import filter_conditional_prompt_text
    from sase.macro.code_value import (
        raise_if_code_directive_scan_failed,
        scan_directive_owned_fences,
        strip_owned_code_spans,
    )

    prompt = filter_conditional_prompt_text(prompt)
    if not prompt.strip():
        return "", PromptDirectives()
    original_prompt = prompt
    owned_scan = scan_directive_owned_fences(prompt)
    raise_if_code_directive_scan_failed(owned_scan)
    prompt = strip_owned_code_spans(prompt, owned_scan)

    prompt = preprocess_directive_double_colon_shorthand(prompt)

    fenced_blocks: list[str] = []
    prompt = protect_fenced_blocks(prompt, fenced_blocks)

    disabled_regions: list[str] = []
    prompt = protect_disabled_regions(prompt, disabled_regions)

    collected = collect_prompt_directive_matches(prompt)
    if reveal_values is not None:
        _reveal_collected_values(collected, reveal_values)
    if_code, proc_code, proc_options = _owned_code_values(
        original_prompt, owned_scan, collected, reveal_values=reveal_values
    )
    if not collected.regions_to_remove and if_code is None and proc_code is None:
        prompt = unprotect_disabled_regions(prompt, disabled_regions)
        if strip_disabled_markers:
            prompt = strip_disabled_region_markers(prompt)
        return unprotect_fenced_blocks(prompt, fenced_blocks), PromptDirectives()

    name_explicit = collected.name_agent_session_args is None and bool(
        collected.seen.get("id")
    )
    name_force_reuse = collected.name_force_reuse
    if name_explicit and collected.seen.get("id", "").startswith("!"):
        name_force_reuse = True
        collected.seen["id"] = collected.seen["id"][1:]

    if (
        collected.name_agent_session_args is None
        and "id" in collected.seen
        and not collected.seen["id"]
    ):
        from sase.agent.names import get_next_auto_name

        collected.seen["id"] = get_next_auto_name()

    resolve_wait_agent_args(collected.seen_multi)
    _wait_for_epic_explicit = _resolve_wait_for_epic_explicit(
        collected.wait_occurrences, process_references=process_references
    )
    _wait_targets_explicit = _resolve_wait_targets(
        collected.wait_occurrences,
        process_references=process_references,
        for_epic_explicit=_wait_for_epic_explicit,
    )
    wait_units = resolve_wait_identifier_args(
        "unit", [process_references(arg) for arg in collected.wait_unit_args]
    )
    wait_procs = resolve_wait_identifier_args(
        "proc", [process_references(arg) for arg in collected.wait_proc_args]
    )
    wait_beads = resolve_wait_bead_args(collected.wait_bead_args)
    wait_hoods = resolve_wait_identifier_args(
        "hood", [process_references(arg) for arg in collected.wait_hood_args]
    )
    wait_duration, wait_until = resolve_wait_time_args(collected.wait_time_args)
    wait_runners: int | None = None
    queue_capacity_multiplier: float | None = None
    wait_priority: int | None = None
    queue_weight: float | None = None
    queue_roles: dict[str, dict[str, Any]] = {}
    hold_fields: dict[str, object] | None = None
    if collected.queue_occurrences:
        from sase.macro.queue_directive import collect_queue_fields

        queue_payload = collect_queue_fields(collected.queue_occurrences)
        queue_errors = queue_payload.get("errors")
        if isinstance(queue_errors, list) and queue_errors:
            first = queue_errors[0]
            if isinstance(first, dict):
                message = str(first.get("message") or "Invalid %queue directive.")
            else:
                message = "Invalid %queue directive."
            raise DirectiveError(message)
        queue_roles = dict(queue_payload.get("roles") or {})
        fields = queue_payload.get("fields")
        if isinstance(fields, dict):
            capacity = fields.get(
                "capacity",
                fields.get("queue_capacity", fields.get("runners")),
            )
            priority = fields.get("priority")
            wait_runners = int(capacity) if capacity is not None else None
            multiplier = fields.get("queue_capacity_multiplier")
            queue_capacity_multiplier = (
                float(multiplier) if multiplier is not None else None
            )
            wait_priority = int(priority) if priority is not None else None
            weight = fields.get("weight")
            queue_weight = float(weight) if weight is not None else None
    if collected.hold_occurrences:
        from sase.macro.hold_directive import collect_hold_fields

        hold_payload = collect_hold_fields(collected.hold_occurrences)
        hold_errors = hold_payload.get("errors")
        if isinstance(hold_errors, list) and hold_errors:
            first = hold_errors[0]
            if isinstance(first, dict):
                message = str(first.get("message") or "Invalid %hold directive.")
            else:
                message = "Invalid %hold directive."
            raise DirectiveError(message)
        raw_hold_fields = hold_payload.get("fields")
        if isinstance(raw_hold_fields, dict):
            hold_fields = dict(raw_hold_fields)

    cleaned = _remove_directive_regions(prompt, collected.regions_to_remove)

    model_effort, model_had_alias_prefix = normalize_model_directive(
        collected.seen,
        collected.literal_directives,
    )
    expanded_args = expand_single_directive_args(
        collected.seen,
        literal_directives=collected.literal_directives,
        model_had_alias_prefix=model_had_alias_prefix,
        process_references=process_references,
    )
    expanded_multi = expand_multi_directive_args(
        collected.seen_multi,
        process_references=process_references,
    )

    joined_clan: str | None = None
    if collected.name_clan_arg is not None:
        expanded_join = expand_single_directive_args(
            {"clan": collected.name_clan_arg},
            literal_directives=set(),
            model_had_alias_prefix=False,
            process_references=process_references,
        )
        joined_clan = resolve_clan_membership(expanded_join)
        assert joined_clan is not None
        expanded_args["id"] = f"{joined_clan}.{expanded_args['id']}"

    name_info = resolve_name_template(
        expanded_args.get("id"),
        force_reuse=name_force_reuse,
    )
    resolve_wait_templates(expanded_multi)
    wait_for_epics_of = _effective_wait_for_epics_of(
        expanded_multi.get("wait", []),
        _wait_for_epic_explicit,
        wait_targets_by_name=_wait_targets_explicit,
    )

    repeat_count = parse_repeat_count(expanded_args)
    if hold_fields is not None and repeat_count is not None:
        raise DirectiveError(
            "Cannot combine %hold with %repeat; launch held agents separately."
        )
    tribe = parse_tribe_name(expanded_args)
    declared_clan = resolve_clan_membership(expanded_args)
    clan = joined_clan or declared_clan
    clan_tribe = resolve_clan_tribe(
        collected.clan_tribe_arg,
        present=collected.clan_tribe_present,
        process_references=process_references,
    )
    clan_summary = resolve_clan_summary(
        collected.clan_summary_arg,
        present=collected.clan_summary_present,
    )
    clan_summary_script = resolve_clan_summary_script(
        collected.clan_summary_script_arg,
        present=collected.clan_summary_script_present,
    )
    if clan_summary is not None:
        clan_summary = unprotect_disabled_regions(clan_summary, disabled_regions)
        clan_summary = unprotect_fenced_blocks(clan_summary, fenced_blocks)
        if collected.clan_summary_text_block:
            clan_summary = process_text_block(f"[[{clan_summary}]]")
        else:
            clan_summary = clan_summary.strip()
    if clan_summary_script is not None:
        clan_summary_script = unprotect_disabled_regions(
            clan_summary_script,
            disabled_regions,
        )
        clan_summary_script = unprotect_fenced_blocks(
            clan_summary_script,
            fenced_blocks,
        ).strip()
    reasoning_effort = resolve_reasoning_effort(
        effort_directive=expanded_args.get("effort"),
        effort_present="effort" in expanded_args,
        model_effort=model_effort,
    )
    auto_mode = resolve_auto_mode(expanded_args)
    auto_enabled, auto_argument = resolve_auto_argument(expanded_args)
    auto_present = "auto" in expanded_args
    model_alias_overrides = resolve_model_alias_overrides(
        collected.model_alias_overrides,
        process_references=process_references,
    )
    agent_tab, agent_tab_explicit_default = resolve_agent_tab(expanded_args)
    if (agent_tab is not None or agent_tab_explicit_default) and proc_code is not None:
        raise DirectiveError("%tab cannot be used on a stand-alone %proc unit")
    if collected.agent_role is not None and proc_code is not None:
        raise DirectiveError("%role cannot be used on a stand-alone %proc unit")
    if collected.urgency_level is not None and proc_code is not None:
        raise DirectiveError("%urgency cannot be used on a stand-alone %proc unit")
    if queue_roles and proc_code is not None:
        raise DirectiveError(
            "%queue(role=...) cannot be used on a stand-alone %proc unit, "
            "because a proc has no role"
        )

    directives = PromptDirectives(
        auto_mode=auto_mode,
        auto_enabled=auto_enabled,
        auto_argument=auto_argument,
        auto_present=auto_present,
        hide="hide" in expanded_args,
        model=expanded_args.get("model") or None,
        model_alias=(
            (expanded_args.get("model") or None) if model_had_alias_prefix else None
        ),
        model_alias_overrides=model_alias_overrides,
        reasoning_effort=reasoning_effort,
        name=expanded_args.get("id") or None,
        bead_id=resolve_launch_bead_id(expanded_args),
        name_explicit=name_explicit,
        name_force_reuse=name_force_reuse,
        clan=clan,
        clan_declared=declared_clan is not None,
        clan_tribe=clan_tribe,
        clan_summary=clan_summary,
        clan_summary_script=clan_summary_script,
        agent_session_attach_parent=(
            collected.name_agent_session_args[0]
            if collected.name_agent_session_args is not None
            else None
        ),
        agent_session_attach_suffix=(
            collected.name_agent_session_args[1]
            if collected.name_agent_session_args is not None
            else None
        ),
        name_template=name_info.name_template,
        name_template_base=name_info.name_template_base,
        name_indexed_template=name_info.name_indexed_template,
        name_indexed_base=name_info.name_indexed_base,
        repeat_count=repeat_count,
        tribe=tribe,
        wait=expanded_multi.get("wait", []),
        wait_for_epics_of=wait_for_epics_of,
        wait_targets=_wait_targets_explicit,
        wait_units=wait_units,
        wait_procs=wait_procs,
        wait_beads=wait_beads,
        wait_hoods=wait_hoods,
        wait_duration=wait_duration,
        wait_until=wait_until,
        queue_capacity=wait_runners,
        queue_capacity_multiplier=queue_capacity_multiplier,
        wait_runners=wait_runners,
        wait_priority=wait_priority,
        queue_weight=queue_weight,
        queue_weight_explicit=queue_weight is not None,
        queue_roles=queue_roles,
        hold=hold_fields,
        dispatch=resolve_dispatch_target(expanded_args),
        agent_tab=agent_tab,
        agent_tab_explicit_default=agent_tab_explicit_default,
        agent_role=collected.agent_role,
        urgency_level=collected.urgency_level,
        final=expanded_multi.get("final", []),
        if_code=if_code,
        proc_code=proc_code,
        proc_options=proc_options,
    )

    cleaned = unprotect_disabled_regions(cleaned, disabled_regions)
    if strip_disabled_markers:
        cleaned = strip_disabled_region_markers(cleaned)
    cleaned = unprotect_fenced_blocks(cleaned, fenced_blocks)
    return cleaned, directives


def _owned_code_values(
    prompt: str,
    owned_scan: CodeDirectiveScan,
    collected: object,
    reveal_values: Callable[[str], str] | None = None,
) -> tuple[CodeValue | None, CodeValue | None, dict[str, str]]:
    from sase.macro._exceptions import DirectiveError

    if_spans = [item for item in owned_scan.directives if item.name == "if"]
    proc_spans = [item for item in owned_scan.directives if item.name == "proc"]
    if len(if_spans) > 1:
        raise DirectiveError("Only one %if is allowed per launch unit.")
    collected_proc = getattr(collected, "proc_code", None)
    if len(proc_spans) > 1 or (proc_spans and collected_proc is not None):
        raise DirectiveError("Only one %proc is allowed per launch unit.")
    if_code = if_spans[0].code if if_spans else None
    proc_code = proc_spans[0].code if proc_spans else collected_proc
    proc_options = dict(getattr(collected, "proc_options", {}))
    if proc_spans:
        proc_options.update(_owned_proc_options(prompt, proc_spans[0].span))
    if reveal_values is not None:
        proc_options = {key: reveal_values(arg) for key, arg in proc_options.items()}
    return if_code, proc_code, proc_options


def _owned_proc_options(prompt: str, span: tuple[int, int]) -> dict[str, str]:
    from sase.macro._exceptions import DirectiveError

    from ._parsing import find_matching_paren_for_args, parse_args

    start, end = span
    header_end = prompt.find("::", start, end)
    if header_end < 0:
        return {}
    header = prompt[start:header_end].strip()
    if not header.startswith("%proc("):
        return {}
    paren_start = prompt.find("(", start, header_end)
    paren_end = find_matching_paren_for_args(prompt, paren_start)
    if paren_start < 0 or paren_end is None or paren_end > header_end:
        return {}
    try:
        positional_args, named_args = parse_args(
            prompt[paren_start + 1 : paren_end],
            reject_duplicate_named_args=True,
        )
    except ValueError as exc:
        raise DirectiveError(str(exc)) from exc
    supported_keys = {"timeout", "idle_timeout", "cwd", "workspace", "label"}
    body_keys = {"bash", "python"}
    unknown = sorted(key for key in named_args if key not in supported_keys | body_keys)
    if unknown:
        keys = ", ".join(f"{key}=" for key in unknown)
        raise DirectiveError(
            f"Unsupported keyword on %proc: {keys}. Only bash=, python=, "
            "timeout=, idle_timeout=, cwd=, workspace=, and label= are supported."
        )
    if any(arg for arg in positional_args) or body_keys & named_args.keys():
        raise DirectiveError(
            "%proc cannot combine a parenthesized body with a fenced body."
        )
    return {key: value for key, value in named_args.items() if key in supported_keys}


def _resolve_wait_for_epic_explicit(
    occurrences: list[dict[str, object]],
    *,
    process_references: Callable[[str], str],
) -> dict[str, bool]:
    """Validate per-occurrence ``for_epic=`` and return explicit values.

    Mirrors the Rust ``typed_units`` and editor diagnostics with identical
    messages. Per-occurrence ``for_epic=`` applies to every agent target in
    its own occurrence.
    """
    explicit: dict[str, bool] = {}
    for occurrence in occurrences:
        agents = occurrence.get("agents")
        raw_agents = list(agents) if isinstance(agents, list) else []
        has_for_epic = occurrence.get("has_for_epic") is True
        if not has_for_epic:
            continue
        raw_value = occurrence.get("for_epic_raw")
        raw_text = str(raw_value) if raw_value is not None else ""
        targets: list[str] = []
        for raw_arg in raw_agents:
            if not isinstance(raw_arg, str) or not raw_arg:
                continue
            expanded = (
                process_references(raw_arg).strip() if "#" in raw_arg else raw_arg
            )
            if expanded:
                targets.append(expanded)
        if not targets:
            raise DirectiveError(
                "%wait(for_epic=...) needs an agent target in the same %wait, "
                "e.g. %wait(planner, for_epic=false). bead=, hood=, proc=, "
                "unit=, and time= waits never launch epics."
            )
        lowered = raw_text.strip().lower()
        if lowered not in ("true", "false"):
            raise DirectiveError(
                f"Invalid %wait for_epic= value '{raw_text}': use true or false."
            )
        value = lowered == "true"
        for target in targets:
            if target.endswith("--plan") and value:
                raise DirectiveError(
                    f"%wait target '{target}' cannot use for_epic=true: --plan rows "
                    "release when the plan is submitted. Use %wait:planner to wait "
                    "through approval and into its epic."
                )
            if target in explicit:
                if explicit[target] != value:
                    raise DirectiveError(
                        f"Conflicting for_epic= values for %wait target '{target}'."
                    )
                continue
            explicit[target] = value
    return explicit


def _occurrence_agent_targets(
    occurrence: dict[str, object],
    *,
    process_references: Callable[[str], str],
) -> list[str]:
    """Return expanded agent names from one collected ``%wait`` occurrence."""
    agents = occurrence.get("agents")
    raw_agents = list(agents) if isinstance(agents, list) else []
    targets: list[str] = []
    for raw_arg in raw_agents:
        if not isinstance(raw_arg, str) or not raw_arg:
            continue
        expanded = process_references(raw_arg).strip() if "#" in raw_arg else raw_arg
        if expanded:
            targets.append(expanded)
    return targets


def _resolve_wait_targets(
    occurrences: list[dict[str, object]],
    *,
    process_references: Callable[[str], str],
    for_epic_explicit: dict[str, bool],
) -> dict[str, str]:
    """Validate per-occurrence ``target=`` and return explicit values.

    Mirrors the Rust ``typed_units`` and editor diagnostics with identical
    messages. Per-occurrence ``target=`` applies to every agent target in
    its own occurrence. ``target=turn`` never arms epic-follow; combining
    it with explicit ``for_epic=true`` is an error.
    """
    from sase.core.agent_tribe import parse_tribe_reference
    from sase.core.wait_target_facade import effective_wait_target, parse_wait_target

    explicit: dict[str, str] = {}
    for occurrence in occurrences:
        has_target = occurrence.get("has_target") is True
        if not has_target:
            continue
        raw_value = occurrence.get("target_raw")
        raw_text = str(raw_value) if raw_value is not None else ""
        targets = _occurrence_agent_targets(
            occurrence, process_references=process_references
        )
        if not targets:
            raise DirectiveError(
                "%wait(target=...) needs an agent target in the same %wait, "
                "e.g. %wait(planner, target=turn). bead=, hood=, proc=, "
                "unit=, and time= waits have no session/turn."
            )
        try:
            parsed = parse_wait_target(raw_text)
        except RuntimeError as exc:
            raise DirectiveError(str(exc)) from exc
        for target in targets:
            if parsed == "turn" and for_epic_explicit.get(target) is True:
                raise DirectiveError(
                    "`target=turn` cannot combine with for_epic=true. "
                    "A turn wait is never armed for epic-follow."
                )
            tribe = parse_tribe_reference(target)
            if tribe is not None and parsed == "turn":
                try:
                    effective_wait_target(
                        requested="turn",
                        kind="tribe",
                        reference=target,
                    )
                except RuntimeError as exc:
                    raise DirectiveError(str(exc)) from exc
            if target in explicit:
                if explicit[target] != parsed:
                    raise DirectiveError(
                        f"Conflicting target= values for %wait target '{target}'."
                    )
                continue
            explicit[target] = parsed
    return explicit


def _effective_wait_for_epics_of(
    wait_targets: list[str],
    explicit: dict[str, bool],
    *,
    wait_targets_by_name: dict[str, str] | None = None,
) -> list[str]:
    """Compute the effective positive armed-target list.

    An explicit value overrides the default; ``--plan`` targets and
    ``target=turn`` agents are never armed. With the current default
    (true) every user-authored agent target is armed unless explicitly
    opted out.
    """
    from ._directive_types import WAIT_FOR_EPIC_DEFAULT

    turn_names = {
        name
        for name, target in (wait_targets_by_name or {}).items()
        if target == "turn"
    }
    armed: list[str] = []
    for target in wait_targets:
        if target.endswith("--plan") or target in turn_names:
            continue
        value = explicit.get(target, WAIT_FOR_EPIC_DEFAULT)
        if value and target not in armed:
            armed.append(target)
    return armed


def _remove_directive_regions(
    prompt: str, regions_to_remove: list[tuple[int, int]]
) -> str:
    cleaned = prompt
    for start, end in reversed(regions_to_remove):
        cleaned = cleaned[:start] + cleaned[end:]
    return re.sub(r"^\s*\n", "", cleaned)
