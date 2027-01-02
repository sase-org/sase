"""Agent directive persistence operation helpers."""

from __future__ import annotations

import argparse
from collections.abc import Mapping
from typing import Any

from sase.ops.cli import load_request
from sase.ops.names import AGENT_PERSIST_DIRECTIVE


def _persist_directive_with_clan_records(
    payload: Mapping[str, Any],
    *,
    artifacts_dir: str,
) -> tuple[Any, list[dict[str, Any]]]:
    """Apply one directive spec plus its durable clan-record edit.

    The clan-record write uses ``source=edited`` so a clan-level tribe edit
    sticks over member-derived values. This path is user-initiated, so record
    failures raise as directive errors instead of being swallowed.
    """
    from sase.ace.tui.actions.agents._directive_persistence import (
        persist_agent_directive_update,
        persist_autonomy_toggle,
    )

    autonomy = payload.get("autonomy")
    if isinstance(autonomy, dict) and isinstance(autonomy.get("selection"), str):
        selection = str(autonomy["selection"])
        expected = autonomy.get("expected_revision")
        outcome = persist_autonomy_toggle(
            artifacts_dir,
            selection,
            expected_revision=expected if isinstance(expected, int) else None,
            surface=str(autonomy.get("surface", "tui") or "tui"),
        )
        from sase.ace.tui.actions.agents._directive_persistence import (
            DirectivePersistenceResult,
        )

        status = str(outcome.get("status", "refused"))
        result = DirectivePersistenceResult(
            meta_updated=status in ("applied", "unchanged"),
            raw_prompt_updated=status in ("applied", "unchanged"),
        )
        # Attach the autonomy outcome for CLI/TUI callers that report it.
        try:
            object.__setattr__(result, "autonomy_outcome", outcome)  # type: ignore[attr-defined]
        except Exception:
            pass
        resolved = _resolve_tribe_payload(payload, artifacts_dir=artifacts_dir)
        applied = _apply_clan_record_updates(resolved)
        return result, applied
    spec = _spec_from_payload(payload, artifacts_dir=artifacts_dir)
    result = persist_agent_directive_update(spec)
    resolved = _resolve_tribe_payload(payload, artifacts_dir=artifacts_dir)
    applied = _apply_clan_record_updates(resolved)
    return result, applied


def persist_directive_from_payload(
    payload: Mapping[str, Any],
    *,
    artifacts_dir: str,
) -> Any:
    """Build and apply one persist-directive spec from JSON-shaped payload."""
    result, _applied = _persist_directive_with_clan_records(
        payload, artifacts_dir=artifacts_dir
    )
    return result


def run_persist_directive(
    args: argparse.Namespace,
) -> tuple[bool, str, Mapping[str, Any]]:
    request = load_request(AGENT_PERSIST_DIRECTIVE, args, required=True)
    payload = dict(request.payload)
    updates = payload.get("updates")
    if isinstance(updates, list) and updates:
        items: list[tuple[str, dict[str, Any]]] = []
        for item in updates:
            if not isinstance(item, dict):
                continue
            item_dir = str(item.get("artifacts_dir") or args.artifacts_dir)
            items.append((item_dir, dict(item)))
        results = []
        for item_dir, item in items:
            result, clan_records = _persist_directive_with_clan_records(
                item, artifacts_dir=item_dir
            )
            results.append(
                {
                    "artifacts_dir": item_dir,
                    "meta_updated": result.meta_updated,
                    "ready_updated": result.ready_updated,
                    "tribe_updated": result.tribe_updated,
                    "waiting_updated": result.waiting_updated,
                    "clan_record_updated": bool(clan_records),
                    "clan_records": clan_records,
                }
            )
        return (
            True,
            f"Persisted {len(results)} agent directive update(s)",
            {"updates": results},
        )
    artifacts_dir = str(payload.get("artifacts_dir") or args.artifacts_dir)
    result, clan_records = _persist_directive_with_clan_records(
        payload, artifacts_dir=artifacts_dir
    )
    return (
        True,
        f"Persisted agent directive in {artifacts_dir}",
        {
            "artifacts_dir": artifacts_dir,
            "meta_updated": result.meta_updated,
            "ready_updated": result.ready_updated,
            "tribe_updated": result.tribe_updated,
            "waiting_updated": result.waiting_updated,
            "clan_record_updated": bool(clan_records),
            "clan_records": clan_records,
        },
    )


def _spec_from_payload(payload: Mapping[str, Any], *, artifacts_dir: str) -> Any:
    from sase.ace.tui.actions.agents._directive_persistence import (
        AgentDirectivePersistenceSpec,
        AgentMetaPatch,
        AgentTribeStorePatch,
        ReadyMarkerPatch,
        wait_meta_patch_for_token,
        waiting_marker_patch_for_token,
    )

    payload = _resolve_tribe_payload(payload, artifacts_dir=artifacts_dir)
    turn_target_agents: tuple[str, ...] | None = None
    meta_set = payload.get("meta_set")
    meta_remove = payload.get("meta_remove")
    meta_patch = None
    if isinstance(meta_set, dict) or isinstance(meta_remove, list):
        meta_patch = AgentMetaPatch(
            set_values=dict(meta_set) if isinstance(meta_set, dict) else {},
            remove_keys=tuple(str(item) for item in meta_remove)
            if isinstance(meta_remove, list)
            else (),
        )
    if payload.get("wait") and meta_patch is None:
        wait = payload["wait"] if isinstance(payload.get("wait"), dict) else {}
        wait_capacity, wait_multiplier = _capacity_pair_from_payload(wait)
        meta_patch = wait_meta_patch_for_token(
            wait_names=tuple(wait.get("names") or ()),
            wait_for_epics_of=tuple(wait.get("wait_for_epics_of") or ()),
            wait_beads=tuple(wait.get("beads") or ()),
            wait_hoods=tuple(wait.get("hoods") or ()),
            time_token=wait.get("time_token")
            if isinstance(wait.get("time_token"), str)
            else None,
            update_wait_runners=bool(
                wait.get(
                    "update_queue_capacity", wait.get("update_wait_runners", False)
                )
            ),
            wait_runners=wait_capacity,
            queue_capacity_multiplier=wait_multiplier,
            update_wait_priority=bool(wait.get("update_wait_priority", False)),
            wait_priority=wait.get("wait_priority"),
        )
        if "turn_target_agents" in wait:
            turn_target_agents = tuple(
                str(name)
                for name in (wait.get("turn_target_agents") or ())
                if isinstance(name, str)
            )
    waiting = None
    if isinstance(payload.get("waiting"), dict):
        waiting_payload = payload["waiting"]
        waiting_capacity, waiting_multiplier = _capacity_pair_from_payload(
            waiting_payload
        )
        waiting = waiting_marker_patch_for_token(
            wait_names=tuple(waiting_payload.get("names") or ()),
            wait_for_epics_of=tuple(waiting_payload.get("wait_for_epics_of") or ()),
            wait_beads=tuple(waiting_payload.get("beads") or ()),
            wait_hoods=tuple(waiting_payload.get("hoods") or ()),
            time_token=waiting_payload.get("time_token")
            if isinstance(waiting_payload.get("time_token"), str)
            else None,
            update_wait_runners=bool(
                waiting_payload.get(
                    "update_queue_capacity",
                    waiting_payload.get("update_wait_runners", False),
                )
            ),
            wait_runners=waiting_capacity,
            queue_capacity_multiplier=waiting_multiplier,
            update_wait_priority=bool(
                waiting_payload.get("update_wait_priority", False)
            ),
            wait_priority=waiting_payload.get("wait_priority"),
            turn_target_agents=(
                tuple(
                    str(name)
                    for name in (waiting_payload.get("turn_target_agents") or ())
                    if isinstance(name, str)
                )
                if "turn_target_agents" in waiting_payload
                else None
            ),
        )
        if waiting.turn_target_agents is not None:
            turn_target_agents = waiting.turn_target_agents
    ready = None
    if isinstance(payload.get("ready"), dict):
        ready = ReadyMarkerPatch(
            resolved_deps=tuple(payload["ready"].get("resolved_deps") or ()),
            unwait=bool(payload["ready"].get("unwait", False)),
        )
    tribe = None
    if isinstance(payload.get("tribe"), dict) and payload["tribe"].get("identity"):
        identity = payload["tribe"]["identity"]
        tribe = AgentTribeStorePatch(
            identity=tuple(identity),
            tribe=payload["tribe"].get("tribe"),
        )
    urgency = _urgency_patch_from_payload(payload.get("urgency"))
    return AgentDirectivePersistenceSpec(
        artifacts_dir=artifacts_dir,
        prompt_mutator=_with_urgency_edit(
            _prompt_mutator_from_spec(payload.get("prompt")), urgency
        ),
        meta_patch=meta_patch,
        tribe_patch=tribe,
        waiting_marker=waiting,
        ready_marker=ready,
        turn_target_agents=turn_target_agents,
        urgency_patch=urgency,
    )


def _urgency_patch_from_payload(payload: object) -> Any:
    from sase.ace.tui.actions.agents._directive_persistence import UrgencyPatch
    from sase.macro.urgency_directive import require_urgency_level

    if not isinstance(payload, dict):
        return None
    level = payload.get("level")
    if level is not None and (type(level) is not int or level < 0):
        raise ValueError("urgency level must be a non-negative integer or null")
    require_urgency_level(level)
    return UrgencyPatch(
        level=level,
        clear_capacity=payload.get("clear_capacity") is True,
        clear_priority=payload.get("clear_priority") is True,
    )


def _with_urgency_edit(mutator: Any, patch: Any) -> Any:
    """Also rewrite the prompt's ``%urgency``, so that a relaunch keeps the level."""
    if patch is None:
        return mutator
    from sase.macro.directive_edit import pick_prompt_urgency

    def _set_urgency(prompt: str) -> str:
        return pick_prompt_urgency(
            prompt if mutator is None else mutator(prompt),
            patch.level,
            clear_capacity=patch.clear_capacity,
            clear_priority=patch.clear_priority,
        )

    return _set_urgency


def _resolve_tribe_payload(
    payload: Mapping[str, Any],
    *,
    artifacts_dir: str,
) -> dict[str, Any]:
    """Resolve public tribe aliases before building any mutating spec."""
    result = dict(payload)
    raw_tribe = _payload_tribe_value(result)
    if raw_tribe is None:
        return result

    from sase.ace.agent_tribes import (
        resolve_agent_tribe_assignment,
    )
    from sase.config.inventory import discover_layer_inputs
    from sase.core.agent_tribe import canonicalize_public_tribe_name
    from sase.core.agent_tribe_evidence import stored_tribe_names_for_resolution

    layers = discover_layer_inputs()
    tribe_payload = result.get("tribe")
    if isinstance(tribe_payload, dict) and tribe_payload.get("identity"):
        identity = _coerce_agent_tribe_identity(tribe_payload["identity"])
        resolved = resolve_agent_tribe_assignment(
            identity,
            raw_tribe,
            layers=layers,
        )
        next_tribe_payload = dict(tribe_payload)
        next_tribe_payload["identity"] = list(identity)
        next_tribe_payload["tribe"] = resolved
        result["tribe"] = next_tribe_payload
    else:
        resolved = canonicalize_public_tribe_name(
            raw_tribe,
            layers=layers,
            stored_tribes=stored_tribe_names_for_resolution(),
            current_tribe=_current_meta_tribe(
                artifacts_dir,
                clan=_payload_sets_clan_tribe(result),
            ),
        )

    prompt = result.get("prompt")
    if isinstance(prompt, dict) and prompt.get("kind") in {
        "set_tribe",
        "set_clan_tribe",
    }:
        next_prompt = dict(prompt)
        next_prompt["tribe"] = resolved
        result["prompt"] = next_prompt

    meta_set = result.get("meta_set")
    if isinstance(meta_set, dict):
        next_meta_set = dict(meta_set)
        if "clan_tribe" in next_meta_set:
            next_meta_set["clan_tribe"] = resolved
        if "tribe" in next_meta_set:
            next_meta_set["tribe"] = resolved
        result["meta_set"] = next_meta_set

    clan_record = result.get("clan_record")
    if isinstance(clan_record, dict):
        result["clan_record"] = _resolve_clan_record_entry(
            clan_record,
            resolved=resolved,
            raw_tribe=raw_tribe,
            artifacts_dir=artifacts_dir,
        )
    clan_records = result.get("clan_records")
    if isinstance(clan_records, list):
        result["clan_records"] = [
            _resolve_clan_record_entry(
                entry,
                resolved=resolved,
                raw_tribe=raw_tribe,
                artifacts_dir=artifacts_dir,
            )
            if isinstance(entry, dict)
            else entry
            for entry in clan_records
        ]

    return result


def _resolve_clan_record_entry(
    entry: Mapping[str, Any],
    *,
    resolved: str,
    raw_tribe: str | None,
    artifacts_dir: str,
) -> dict[str, Any]:
    """Resolve one clan-record tribe through public-tribe canonicalization."""
    next_entry = dict(entry)
    tribe = next_entry.get("tribe")
    if not isinstance(tribe, str) or not tribe:
        return next_entry
    if raw_tribe is not None and tribe == raw_tribe:
        next_entry["tribe"] = resolved
        return next_entry
    from sase.config.inventory import discover_layer_inputs
    from sase.core.agent_tribe import canonicalize_public_tribe_name
    from sase.core.agent_tribe_evidence import stored_tribe_names_for_resolution

    next_entry["tribe"] = canonicalize_public_tribe_name(
        tribe,
        layers=discover_layer_inputs(),
        stored_tribes=stored_tribe_names_for_resolution(),
        current_tribe=_current_meta_tribe(artifacts_dir, clan=True),
    )
    return next_entry


def _clan_record_entries(payload: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Return every clan-record edit carried by a directive payload."""
    entries: list[Mapping[str, Any]] = []
    single = payload.get("clan_record")
    if isinstance(single, Mapping):
        entries.append(single)
    multiple = payload.get("clan_records")
    if isinstance(multiple, list):
        entries.extend(item for item in multiple if isinstance(item, Mapping))
    return entries


def _apply_clan_record_updates(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Write resolved clan-record tribe edits with ``edited`` provenance.

    Raises on invalid payloads or record failures so user-initiated edits
    surface as directive errors instead of being silently swallowed.
    """
    from sase.core.agent_clan_record import (
        clan_attribute_update,
        record_clan_attributes,
    )

    applied: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for entry in _clan_record_entries(payload):
        clan = entry.get("clan")
        generation = entry.get("generation")
        tribe = entry.get("tribe")
        if not isinstance(clan, str) or not clan:
            raise ValueError("clan_record update requires a non-empty clan")
        if not isinstance(generation, str) or not generation:
            raise ValueError("clan_record update requires a non-empty generation")
        if tribe is not None and not isinstance(tribe, str):
            raise ValueError("clan_record tribe must be a string or null")
        if isinstance(tribe, str) and not tribe:
            raise ValueError("clan_record tribe must be a non-empty string or null")
        key = (clan, generation)
        if key in seen:
            continue
        seen.add(key)
        outcome = record_clan_attributes(
            {
                "clan": clan,
                "generation": generation,
                "tribe": clan_attribute_update(
                    tribe,
                    "edited",
                    source_identity="tui",
                ),
            },
            strict=True,
        )
        applied.append(
            {
                "clan": clan,
                "generation": generation,
                "changed": bool(outcome is not None and outcome.get("changed")),
            }
        )
    return applied


def _payload_tribe_value(payload: Mapping[str, Any]) -> str | None:
    tribe_payload = payload.get("tribe")
    if isinstance(tribe_payload, dict):
        tribe = tribe_payload.get("tribe")
        if isinstance(tribe, str) and tribe:
            return tribe
    prompt = payload.get("prompt")
    if isinstance(prompt, dict) and prompt.get("kind") in {
        "set_tribe",
        "set_clan_tribe",
    }:
        tribe = prompt.get("tribe")
        if isinstance(tribe, str) and tribe:
            return tribe
    meta_set = payload.get("meta_set")
    if isinstance(meta_set, dict):
        for key in ("clan_tribe", "tribe"):
            tribe = meta_set.get(key)
            if isinstance(tribe, str) and tribe:
                return tribe
    for entry in _clan_record_entries(payload):
        tribe = entry.get("tribe")
        if isinstance(tribe, str) and tribe:
            return tribe
    return None


def _payload_sets_clan_tribe(payload: Mapping[str, Any]) -> bool:
    prompt = payload.get("prompt")
    if isinstance(prompt, dict) and prompt.get("kind") == "set_clan_tribe":
        return True
    meta_set = payload.get("meta_set")
    return isinstance(meta_set, dict) and "clan_tribe" in meta_set


def _current_meta_tribe(artifacts_dir: str, *, clan: bool) -> str | None:
    import json
    from pathlib import Path

    meta_path = Path(artifacts_dir).expanduser() / "agent_meta.json"
    try:
        with open(meta_path, encoding="utf-8") as meta_file:
            meta = json.load(meta_file)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None
    if not isinstance(meta, dict):
        return None
    key = "clan_tribe" if clan else "tribe"
    value = meta.get(key)
    return value if isinstance(value, str) and value else None


def _coerce_agent_tribe_identity(raw_identity: object) -> tuple[Any, str, str | None]:
    from sase.core.agent_types import AgentType

    if not isinstance(raw_identity, (list, tuple)) or len(raw_identity) != 3:
        raise ValueError("agent tribe identity must have three fields")
    raw_agent_type, raw_cl_name, raw_suffix = raw_identity
    agent_type = (
        raw_agent_type
        if isinstance(raw_agent_type, AgentType)
        else AgentType(str(raw_agent_type))
    )
    if not isinstance(raw_cl_name, str) or not raw_cl_name:
        raise ValueError("agent tribe identity requires a non-empty name")
    if raw_suffix is not None and not isinstance(raw_suffix, str):
        raise ValueError("agent tribe identity suffix must be a string or null")
    return agent_type, raw_cl_name, raw_suffix


def _capacity_from_payload(payload: Mapping[str, Any]) -> int | None:
    """Read canonical `capacity` or persisted `runners` from a mutator spec."""
    capacity, _multiplier = _capacity_pair_from_payload(payload)
    return capacity


def _capacity_multiplier_from_payload(payload: Mapping[str, Any]) -> float | None:
    """Read the authored multiplier or fraction from a mutator spec."""
    _capacity, multiplier = _capacity_pair_from_payload(payload)
    return multiplier


def _capacity_pair_from_payload(
    payload: Mapping[str, Any],
) -> tuple[int | None, float | None]:
    """Return the mutually exclusive integer/multiplier capacity in *payload*."""
    from sase.macro.queue_directive import (
        CAPACITY_INPUT_HINT,
        QueueCapacityMultiplier,
        format_queue_capacity_multiplier,
        validate_queue_capacity_or_multiplier,
    )

    multiplier_keys = ("queue_capacity_multiplier", "capacity_multiplier", "multiplier")
    for key in (
        *multiplier_keys,
        "capacity",
        "runners",
        "queue_capacity",
        "wait_runners",
    ):
        raw = payload.get(key)
        if raw is None:
            continue
        # Bare numbers under multiplier keys are stored ratios. Authored
        # strings must retain their suffix so 0.625x still fails validation.
        if key in multiplier_keys and not (
            isinstance(raw, str) and ("/" in raw or raw.rstrip().endswith(("x", "X")))
        ):
            if format_queue_capacity_multiplier(raw) is None:
                raise ValueError(CAPACITY_INPUT_HINT)
            return None, float(str(raw))
        capacity = validate_queue_capacity_or_multiplier(raw)
        if isinstance(capacity, QueueCapacityMultiplier):
            return None, capacity.value
        return capacity, None
    return None, None


def _prompt_mutator_from_spec(spec: object) -> Any:
    if not isinstance(spec, dict):
        return None
    kind = spec.get("kind")
    if kind == "set_name":
        from sase.macro.directive_edit import set_prompt_name

        name = str(spec.get("name") or "")
        return lambda prompt: set_prompt_name(prompt, name)
    if kind == "set_auto_mode":
        from sase.macro.directive_edit import set_prompt_auto_mode

        mode = spec.get("mode")
        return lambda prompt: set_prompt_auto_mode(prompt, mode)
    if kind == "set_wait":
        from sase.macro.directive_edit import (
            PromptWaitDirective,
            set_prompt_wait_and_queue,
        )

        wait = spec.get("wait")
        if not isinstance(wait, dict):
            return lambda prompt: set_prompt_wait_and_queue(prompt, None)
        directive = PromptWaitDirective(
            agents=tuple(wait.get("agents") or ()),
            time_token=wait.get("time_token"),
            capacity=_capacity_from_payload(wait),
            priority=wait.get("priority"),
            weight=wait.get("weight"),
            beads=tuple(wait.get("beads") or ()),
            hoods=tuple(wait.get("hoods") or ()),
            capacity_multiplier=_capacity_multiplier_from_payload(wait),
            epic_follow_agents=(
                tuple(wait.get("epic_follow_agents") or ())
                if wait.get("epic_follow_agents") is not None
                else None
            ),
            turn_target_agents=tuple(wait.get("turn_target_agents") or ()),
            clear_capacity=wait.get("clear_capacity") is True,
            clear_priority=wait.get("clear_priority") is True,
        )
        return lambda prompt: set_prompt_wait_and_queue(prompt, directive)
    if kind == "set_queue":
        from sase.macro.directive_edit import set_prompt_queue

        return lambda prompt: set_prompt_queue(
            prompt,
            capacity=_capacity_from_payload(spec),
            priority=spec.get("priority"),
            weight=spec.get("weight"),
            capacity_multiplier=_capacity_multiplier_from_payload(spec),
        )
    if kind == "set_tribe":
        from sase.macro.directive_edit import set_prompt_tribe

        tribe = spec.get("tribe")

        def _set_tribe(prompt: str) -> str:
            return set_prompt_tribe(prompt, tribe)

        return _with_optional_tab_mutator(_set_tribe, spec)
    if kind == "set_clan_tribe":
        from sase.macro.directive_edit import set_prompt_clan_tribe

        tribe = spec.get("tribe")

        def _set_clan_tribe(prompt: str) -> str:
            return set_prompt_clan_tribe(prompt, tribe)

        return _with_optional_tab_mutator(_set_clan_tribe, spec)
    if kind == "set_tab":
        from sase.macro.directive_edit import set_agent_tab_directive

        tab = spec.get("tab")
        if tab is not None and not isinstance(tab, str):
            raise ValueError("prompt tab must be a string or null")
        return lambda prompt: set_agent_tab_directive(prompt, tab)
    return None


def _with_optional_tab_mutator(base: Any, spec: object) -> Any:
    """Compose an optional ``tab`` prompt edit onto a tribe mutator.

    The ``tab`` key is meaningful only when present: a string sets (or
    replaces) the leading ``%tab`` directive, ``None`` strips it, and an
    absent key leaves tab directives untouched so tribe-only callers keep
    their current behavior.
    """
    if not isinstance(spec, dict) or "tab" not in spec:
        return base
    from sase.macro.directive_edit import set_agent_tab_directive

    tab = spec.get("tab")
    if tab is not None and not isinstance(tab, str):
        raise ValueError("prompt tab must be a string or null")

    def _mutate(prompt: str) -> str:
        return set_agent_tab_directive(base(prompt), tab)

    return _mutate


__all__ = ["persist_directive_from_payload", "run_persist_directive"]
