"""Plan and epic-plan side effects for notification gate adapters."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.notification_gates.model_results import effective_response_input
from sase.notification_gates.models import GateError

if TYPE_CHECKING:
    from sase.bead.epic_launch import EpicLaunchOrigin


def _preflight_plan_urgency(
    option_id: str, data: Mapping[str, Any], envelope: Mapping[str, Any] | None
) -> None:
    if data.get("urgency") is None:
        return
    from sase._plan_gate_shared import (
        PLAN_GATE_NO_URGENCY_MESSAGE,
        read_plan_gate_urgency,
    )
    from sase.macro.directives import DirectiveError
    from sase.macro.urgency_directive import require_urgency_level

    # Both schemas are pinned at creation, so an older gate has no place for it.
    for option in (envelope or {}).get("options", ()):
        if option["id"] == option_id and any(
            "urgency" not in option.get(key, {}).get("properties", {})
            for key in ("input_schema", "result_schema")
        ):
            raise GateError("invalid_request", "urgency", PLAN_GATE_NO_URGENCY_MESSAGE)
    level = read_plan_gate_urgency(data["urgency"])
    if level is None:
        raise GateError(
            "invalid_request", "urgency", "Urgency must be a level, such as 2."
        )
    try:
        require_urgency_level(level)
    except DirectiveError as exc:
        raise GateError("invalid_request", "urgency", str(exc)) from exc


def preflight_plan_queue(
    option_id: str,
    data: Mapping[str, Any],
    *,
    epic: bool,
    envelope: Mapping[str, Any] | None = None,
) -> None:
    """Reject invalid queue edits while the reviewer can still change them."""
    _preflight_plan_urgency(option_id, data, envelope)
    if "capacity" not in data and "weight" not in data:
        return
    from sase._plan_gate_shared import (
        PLAN_GATE_INTEGER_CAPACITY_MESSAGE,
        plan_gate_optional_capacity,
        plan_gate_optional_weight,
        plan_gate_optional_text,
    )
    from sase.macro.queue_directive import QueueCapacityMultiplier

    try:
        weight = plan_gate_optional_weight(data.get("weight"))
    except ValueError as exc:
        raise GateError("invalid_request", "weight", str(exc)) from exc

    # JSON Schema considers 1.0 an integer, but the queue parser does not.
    try:
        capacity = plan_gate_optional_capacity(data.get("capacity"))
    except ValueError as exc:
        raise GateError("invalid_request", "capacity", str(exc)) from exc
    if isinstance(capacity, QueueCapacityMultiplier) and envelope is not None:
        # Both schemas are pinned at creation. An incompatible result schema
        # would otherwise fail only after the decision was accepted.
        for option in envelope.get("options", []):
            if option["id"] != option_id:
                continue
            for key in ("input_schema", "result_schema"):
                properties = option.get(key, {}).get("properties", {})
                if properties.get("capacity", {}).get("type") == "integer":
                    raise GateError(
                        "invalid_request",
                        "capacity",
                        PLAN_GATE_INTEGER_CAPACITY_MESSAGE,
                    )
    if epic:
        return
    prompt = plan_gate_optional_text(data.get("coder_prompt"))
    if option_id == "approve":
        from sase.macro.directive_edit import set_prompt_queue_capacity
        from sase.macro.directives import DirectiveError

        try:
            set_prompt_queue_capacity(prompt or "", capacity, weight=weight)
        except DirectiveError as exc:
            raise GateError("invalid_request", "coder_prompt", str(exc)) from exc


def apply_plan_side_effects(
    *,
    kind: str,
    bundle_path: Path,
    response: Mapping[str, Any],
    epic_launch_origin: EpicLaunchOrigin | None = None,
) -> None:
    """Apply plan and epic-plan host effects after terminal persistence."""
    if kind not in {"plan", "epic_plan"}:
        return
    from sase.notification_gates.durability import read_json_object
    from sase.plan_approval_actions import apply_plan_post_terminal_side_effects
    from sase.plan_gate import (
        plan_context_from_envelope,
        translate_plan_gate_response,
    )

    import logging as _logging

    _adapter_log = _logging.getLogger(__name__)
    try:
        from sase.plan_gate_decisions import recover_plan_stamp_from_response

        recover_plan_stamp_from_response(bundle_path)
    except Exception as exc:
        # The durable record for this failure belongs to the side-effects
        # outcome recorder (``record_failure_outcome``), which writes one
        # ``errors/*.json`` plus its journal event. Recording here too wrote
        # a second file for the same failure, so only log and re-raise.
        _adapter_log.exception(
            "plan re-stamp failed for bundle %s: %s", bundle_path, exc
        )
        raise
    envelope = read_json_object(bundle_path / "request.json")
    selected_ids, result = _plan_response_selection_and_result(
        kind,
        bundle_path,
        response,
    )
    plan_action = _plan_action_for_selection(kind, selected_ids)
    context = plan_context_from_envelope(bundle_path, envelope)
    translated = translate_plan_gate_response(bundle_path, response)
    result.update(translated)
    apply_plan_post_terminal_side_effects(
        context,
        plan_action,
        source=str(response.get("source") or "plan_response"),
    )
    _post_plan_auto_receipt_best_effort(
        kind,
        bundle_path,
        envelope,
        response,
        selected_ids,
    )
    if plan_action == "epic" and result.get("epic_launch_owner") == "host":
        _publish_shell_terminal_before_epic_launch(
            bundle_path,
            envelope,
            response,
        )
        effective_input = effective_response_input(response, selected_ids[0])
        mode = effective_input.get("epic_launch_mode") or "launch"
        already_launched = isinstance(response, dict) and (
            response.get("epic_launch_monitor_id")
            or response.get("epic_launch_task_id")
        )
        if mode != "skip" and not already_launched:
            from sase.plan_approval_actions import (
                PlanApprovalActionError,
                durable_plan_file_for_context,
                prepare_epic_launch,
            )

            launch_plan = durable_plan_file_for_context(context) or (
                bundle_path / "plan.md"
            )
            from sase.bead.epic_launch import (
                epic_launch_origin_from_gate_source,
            )

            try:
                from sase._plan_gate_shared import (
                    plan_gate_optional_weight,
                    read_plan_gate_capacity,
                    read_plan_gate_urgency,
                )
                from sase.wait_spec import wait_spec_from_name_lists

                launch = prepare_epic_launch(
                    context,
                    launch_plan,
                    mode="launch",
                    response_dir=bundle_path,
                    origin=(
                        epic_launch_origin
                        if epic_launch_origin is not None
                        else epic_launch_origin_from_gate_source(
                            str(response.get("source") or "")
                        )
                    ),
                    wait_spec=wait_spec_from_name_lists(
                        result.get("wait_agents"),
                        result.get("wait_beads"),
                        result.get("wait_hoods"),
                        result.get("wait_turn_agents"),
                    ),
                    capacity=read_plan_gate_capacity(result.get("capacity")),
                    weight=plan_gate_optional_weight(result.get("weight")),
                    urgency=read_plan_gate_urgency(result.get("urgency")),
                )
            except PlanApprovalActionError as exc:
                raise GateError(exc.code, exc.target, str(exc)) from exc
            if launch is not None and isinstance(response, dict):
                from sase.notification_gates.durability import atomic_write_json

                monitor_id = getattr(launch, "monitor_id", None)
                task_id = getattr(launch, "proc_id", None)
                if monitor_id:
                    response["epic_launch_monitor_id"] = str(monitor_id)
                elif task_id:
                    response["epic_launch_task_id"] = str(task_id)
                atomic_write_json(bundle_path / "response.json", response)


def prepare_plan_terminal_response(
    *,
    kind: str,
    bundle_path: Path,
    response: dict[str, Any],
) -> None:
    """Populate plan response fields required before the terminal file exists."""
    if kind not in {"plan", "epic_plan"}:
        return
    from sase.notification_gates.durability import read_json_object
    from sase.plan_approval_actions import (
        PlanApprovalActionError,
        prepare_plan_terminal_response as prepare_response,
    )
    from sase.plan_gate import (
        plan_context_from_envelope,
        translate_plan_gate_response,
    )

    envelope = read_json_object(bundle_path / "request.json")
    selected_ids, result = _plan_response_selection_and_result(
        kind,
        bundle_path,
        response,
    )
    translated = translate_plan_gate_response(bundle_path, response)
    result.update(translated)
    try:
        prepare_response(
            plan_context_from_envelope(bundle_path, envelope),
            _plan_action_for_selection(kind, selected_ids),
            result,
            source=str(response.get("source") or "plan_response"),
            caller=str(response.get("caller") or "human"),
        )
    except PlanApprovalActionError as exc:
        raise GateError(exc.code, exc.target, str(exc)) from exc


def validate_plan_edited_resource(*, kind: str, path: Path) -> None:
    """Validate a plan editable target before advancing its review revision.

    The authored tier pins validation: legend edits cannot downgrade or
    drop ``research:`` or fall below two ``xlarge`` phases.
    """
    if kind not in {"plan", "epic_plan"}:
        return
    from sase.plan_approval_actions import (
        PlanApprovalValidationError,
        require_plan_approval_validation,
    )

    authored_tier = _authored_tier_for_bundle(kind, path.parent)
    if authored_tier == "legend":
        from sase.sdd.plan_validate import plan_frontmatter_schema, validate_plan_file

        # Launch mode treats too-few-xlarge as a warning so a draft can park
        # for human review. An ``e`` edit of an already-gated legend is the
        # archive floor: dropping ``research:`` or falling below two ``xlarge``
        # phases must fail the revision.
        validation = validate_plan_file(path, "legend", mode="archived")
        if not validation.ok:
            raise PlanApprovalValidationError(
                plan_path=path,
                tier="legend",
                validation=validation,
                schema=plan_frontmatter_schema("legend"),
            )
    else:
        validation = require_plan_approval_validation(path, authored_tier)
    try:
        from sase.notification_gates.durability import read_json_object

        bundle_path = path.parent
        envelope = read_json_object(bundle_path / "request.json")
        payload_decisions = envelope.get("payload", {}).get("decisions")
    except Exception:
        payload_decisions = None
    if not payload_decisions:
        return
    from sase.sdd.frontmatter import parse_frontmatter

    try:
        frontmatter, _body, had = parse_frontmatter(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError):
        frontmatter, had = {}, False
    if had and any(
        key in frontmatter for key in ("answer", "decided_by", "decided_via")
    ):
        raise GateError(
            "decision-frozen",
            str(path),
            "Decisions are fixed for this review. Change answers in the Decisions panel, or send feedback to change the questions.",
        )
    decisions_map = frontmatter.get("decisions") if had else None
    if isinstance(decisions_map, dict) and any(
        isinstance(value, dict) and "answer" in value
        for value in decisions_map.values()
    ):
        raise GateError(
            "decision-frozen",
            str(path),
            "Decisions are fixed for this review. Change answers in the Decisions panel, or send feedback to change the questions.",
        )
    try:
        from sase.sdd.plan_decisions import (
            digest_binding,
            payload_binding,
            validated_to_wire_dict,
        )

        frozen_by_id = {
            str(item.get("id")): item
            for item in payload_decisions
            if isinstance(item, dict) and item.get("id")
        }
        wired = validated_to_wire_dict(validation.plan)
        host_facts = {}
        for decision in getattr(validation.plan, "decisions", ()):
            frozen = frozen_by_id.get(decision.id, {})
            host_facts[decision.id] = {
                "requested_verified": bool(frozen.get("requested_verified", False)),
                "provenance": frozen.get("provenance", "not_asked"),
                "resolved": list(frozen.get("resolved", [])),
            }
        rebuilt = payload_binding(wired, host_facts)
        if digest_binding(rebuilt) != digest_binding(list(payload_decisions)):
            raise GateError(
                "decision-frozen",
                str(path),
                "Decisions are fixed for this review. Change answers in the Decisions panel, or send feedback to change the questions.",
            )
    except GateError:
        raise
    except Exception as exc:
        raise GateError("decision-frozen", str(path), str(exc)) from exc


def _authored_tier_for_bundle(kind: str, bundle_path: Path) -> str:
    """Return the authored plan tier pinned in a gate bundle envelope.

    ``e`` edits revalidate against the authored tier (never the transport
    kind), so a legend edit cannot silently downgrade the plan. Legacy
    bundles without an authored tier fall back to the transport kind.
    """
    from sase._plan_gate_shared import authored_tier_from_payload
    from sase.notification_gates.durability import read_json_object

    try:
        envelope = read_json_object(bundle_path / "request.json")
    except Exception:  # noqa: BLE001 - fall back to the transport kind.
        return "epic" if kind == "epic_plan" else "tale"
    payload = envelope.get("payload") if isinstance(envelope, dict) else None
    return authored_tier_from_payload(
        payload if isinstance(payload, dict) else None, kind
    )


def legend_child_epic_expansion_hold(spec: object) -> str | None:
    """Return the human-review policy note for legend supporting-phase expansion.

    When a non-``xlarge`` phase bead whose parent plan has ``tier: legend``
    proposes ``tier: epic``, the proposal is allowed — nested under that
    supporting phase, outside the legend's promised ``xlarge`` epic
    denominator — but auto-execution is declined so a human reviews the
    unplanned expansion, even under ``epic_phase: standard``.

    Returns the policy note when the hold applies, else ``None``. Every
    lookup is best-effort: unresolvable context fails open with no hold.
    """
    try:
        return _legend_expansion_hold_inner(spec)
    except Exception:  # noqa: BLE001 - expansion holds fail open.
        return None


def _legend_expansion_hold_inner(spec: object) -> str | None:
    """Implement :func:`legend_child_epic_expansion_hold` (may raise)."""
    from sase._plan_gate_shared import authored_tier_from_payload

    kind = spec.get("kind") if isinstance(spec, dict) else getattr(spec, "kind", None)
    if kind != "epic_plan":
        return None
    payload = (
        spec.get("payload")
        if isinstance(spec, dict)
        else getattr(spec, "payload", None)
    )
    payload_map = payload if isinstance(payload, dict) else {}
    if authored_tier_from_payload(payload_map or None, str(kind)) == "legend":
        # Legend proposals are human-only by autonomy, not by this hold.
        return None
    producer = (
        spec.get("producer")
        if isinstance(spec, dict)
        else getattr(spec, "producer", None)
    )
    producer_map = producer if isinstance(producer, dict) else {}
    artifacts_dir = producer_map.get("artifacts_dir")
    if not isinstance(artifacts_dir, str) or not artifacts_dir.strip():
        return None
    from sase.sdd.plan_tiers import cached_plan_tier

    proposed_path = payload_map.get("original_plan_file")
    if not isinstance(proposed_path, str) or not proposed_path.strip():
        return None
    if cached_plan_tier(proposed_path) != "epic":
        return None
    meta = _read_producer_agent_meta(artifacts_dir)
    phase_bead_id = meta.get("phase_bead_id")
    parent_plan_ref = meta.get("epic_plan_ref")
    if not phase_bead_id or not parent_plan_ref:
        return None
    phase = _read_bead_issue(phase_bead_id)
    if phase is None:
        return None
    issue_type = getattr(getattr(phase, "issue_type", ""), "value", "")
    if str(issue_type or "").lower() != "phase":
        return None
    size = getattr(phase, "size", None)
    size_value = getattr(size, "value", size)
    if not isinstance(size_value, str) or not size_value.strip():
        return None
    if size_value.strip().lower() == "xlarge":
        return None
    parent_plan_path = _resolve_parent_plan_path(parent_plan_ref)
    if parent_plan_path is None or cached_plan_tier(parent_plan_path) != "legend":
        return None
    return (
        "Epic proposal from supporting phase "
        f"{phase_bead_id} of legend plan {parent_plan_ref}: unplanned legend "
        "expansion requires human approval, even under epic_phase: standard; "
        "the gate parks for review"
    )


def _read_producer_agent_meta(artifacts_dir: str) -> dict[str, str]:
    """Return the string-valued bead associations for a producer run."""
    import json as _json
    from pathlib import Path as _Path

    try:
        raw = _json.loads(
            (_Path(artifacts_dir) / "agent_meta.json").read_text(encoding="utf-8")
        )
    except (OSError, UnicodeError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    meta: dict[str, str] = {}
    for key in ("phase_bead_id", "epic_plan_ref"):
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            meta[key] = value.strip()
    return meta


def _read_bead_issue(bead_id: str) -> object | None:
    """Return the bead issue for *bead_id* through a best-effort read view."""
    import os as _os
    from pathlib import Path as _Path

    candidates: list[_Path] = []
    gate_workspace = _os.environ.get("SASE_GATE_WORKSPACE_DIR")
    if gate_workspace:
        candidates.append(_Path(gate_workspace))
    try:
        from sase.env_contracts import provider_project_dir_from_env

        project_dir = provider_project_dir_from_env()
    except Exception:  # noqa: BLE001 - fall through to the process directory.
        project_dir = None
    if project_dir:
        candidates.append(_Path(project_dir))
    candidates.append(_Path.cwd())
    from sase.bead.cli_common import get_read_view

    for candidate in candidates:
        try:
            return get_read_view(cwd=candidate).show(bead_id)
        except Exception:  # noqa: BLE001 - try the next candidate root.
            continue
    return None


def _resolve_parent_plan_path(plan_ref: str) -> Path | None:
    """Resolve a parent plan reference to a filesystem path, if possible."""
    import os as _os
    from pathlib import Path as _Path

    workspace_dir = _os.environ.get("SASE_GATE_WORKSPACE_DIR")
    if not workspace_dir:
        try:
            from sase.env_contracts import provider_project_dir_from_env

            workspace_dir = provider_project_dir_from_env() or None
        except Exception:  # noqa: BLE001 - fall back to the process directory.
            workspace_dir = None
    workspace_num = 1
    try:
        workspace_num = int(_os.environ.get("SASE_AGENT_WORKSPACE_NUM") or 1)
    except ValueError:
        workspace_num = 1
    try:
        from sase.sdd.plan_refs import resolve_plan_reference

        resolution = resolve_plan_reference(
            plan_ref,
            workspace_dir=_Path(workspace_dir) if workspace_dir else _Path.cwd(),
            workspace_num=workspace_num,
        )
    except Exception:  # noqa: BLE001 - unresolvable references fail open.
        return None
    return resolution.resolved_path


def _publish_shell_terminal_before_epic_launch(
    bundle_path: Path,
    envelope: Mapping[str, Any],
    response: Mapping[str, Any],
) -> None:
    """Publish shell terminal state and the refresh pulse before epic launch.

    ``%auto`` keeps first-time ``creator_live`` settlement, which must not see
    an already-terminal shell.
    """
    if str(response.get("source") or "") == "auto_resolution":
        return
    if not (
        isinstance(envelope.get("turn"), dict)
        or isinstance(envelope.get("shell"), dict)
    ):
        return
    try:
        from sase.gate_turn.settlement import publish_gate_turn_terminal_state
        from sase.gate_turn.store import find_gate_turn_by_gate_id

        record = find_gate_turn_by_gate_id(
            None, str(envelope.get("request_id") or bundle_path.name)
        )
        if record is None:
            return
        publish_gate_turn_terminal_state(
            record,
            gate_state="answered",
            reason="gate answered",
        )
    except Exception:
        return


def _plan_response_selection_and_result(
    kind: str,
    bundle_path: Path,
    response: Mapping[str, Any],
) -> tuple[tuple[str, ...], dict[str, Any]]:
    selected = response.get("selected_option_ids")
    option_results = response.get("option_results")
    if (
        not isinstance(selected, list)
        or not selected
        or not all(isinstance(option_id, str) for option_id in selected)
        or not isinstance(option_results, list)
    ):
        raise GateError(
            "invalid_response",
            str(bundle_path / "response.json"),
            "plan response is missing its selected options or results",
        )
    selected_ids = tuple(selected)
    result = next(
        (
            entry.get("result")
            for entry in option_results
            if isinstance(entry, Mapping) and entry.get("id") == selected_ids[0]
        ),
        None,
    )
    if not isinstance(result, dict):
        raise GateError(
            "invalid_response",
            str(bundle_path / "response.json"),
            "plan response is missing the primary option result",
        )
    _plan_action_for_selection(kind, selected_ids)
    return selected_ids, result


def _plan_action_for_selection(kind: str, selected_ids: tuple[str, ...]) -> str:
    if kind == "epic_plan" and selected_ids == ("approve",):
        return "epic"
    if selected_ids == ("commit",):
        return "commit"
    return selected_ids[0]


def _post_plan_auto_receipt_best_effort(
    kind: str,
    bundle_path: Path,
    envelope: Mapping[str, Any],
    response: Mapping[str, Any],
    selected_ids: Sequence[str],
) -> None:
    """Post the quiet ``%auto`` receipt when a decision plan auto-resolves.

    Best effort: anything missing (non-auto source, no frozen definitions,
    disabled flag) silently posts nothing. Plans without decisions stay
    silent, as they are today.
    """
    try:
        if str(response.get("source") or "") != "auto_resolution":
            return
        payload = envelope.get("payload")
        definitions = payload.get("decisions") if isinstance(payload, dict) else None
        if not isinstance(definitions, list) or not definitions:
            return
        from sase.sdd.plan_decision_handoff import post_auto_approval_receipt
        from sase.sdd.plan_decisions import sheet_binding

        values: dict[str, Any] = {}
        for option_id in selected_ids:
            effective = effective_response_input(response, option_id)
            if not isinstance(effective, dict):
                continue
            for key, value in effective.items():
                if str(key).startswith("decision_"):
                    values[str(key).removeprefix("decision_")] = value
        sheet = sheet_binding(list(definitions), values)
        original = (
            payload.get("original_plan_file") if isinstance(payload, dict) else ""
        )
        name = (
            Path(str(original)).name
            if str(original or "").strip()
            else bundle_path.name
        )
        from sase._plan_gate_shared import authored_tier_from_payload

        payload = envelope.get("payload")
        tier = authored_tier_from_payload(
            payload if isinstance(payload, dict) else None, kind
        )
        post_auto_approval_receipt(
            request_id=bundle_path.name,
            plan_label=f"{tier} \u00b7 {name}",
            sheet=sheet,
        )
    except Exception:
        return
