"""``sase gate show`` -- print what a gate asks for and what it offers.

This is the author's check that the gate they wrote asks for what they
intended: it prints the branches, each option's declared input fields with
their types and defaults, and the declared repeatable actions, all read from
the same verified envelope every surface renders from.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, NoReturn

from rich.console import Console
from rich.text import Text

from sase.gate_turn.lifecycle import (
    DISPOSITION_ACCEPTED_FAILED,
    DISPOSITION_ACCEPTED_OWNER_LOST,
    DISPOSITION_ACCEPTED_UNFINISHED,
    classify_gate_lifecycle,
    collect_gate_lifecycle_facts,
)
from sase.gate_turn.models import GateTurnRefError
from sase.gate_turn.projection import gate_turn_runtime_json
from sase.gate_turn.store import (
    find_gate_turn_by_gate_id,
    list_gate_turns,
    resolve_gate_turn_ref,
)
from sase.notification_gates.branches import GateBranchData
from sase.notification_gates.cli_support import (
    EXIT_ERROR,
    EXIT_OK,
    GateCliError,
    emit_json,
    report_gate_error,
    resolve_gate_cli_bundle,
)
from sase.notification_gates.debug_artifacts import error_artifacts
from sase.notification_gates.gate_copy import declared_gate_copy
from sase.notification_gates.model_operations import GateOperation
from sase.notification_gates.model_options import GateOption
from sase.notification_gates.models import GateError
from sase.notification_gates.poller import poll_gate

#: Exit code for an unknown or ambiguous ``gate_ref`` positional argument,
#: mirroring ``sase monitor show``'s ref-resolution failure code.
EXIT_REF_ERROR = 2

_STATUS_PROJECTION = {
    "responded": "answered",
    "cancelled": "cancelled",
    "timed_out": "timeout",
    "failed": "failed",
}
_ACCEPTED_DISPOSITIONS = {
    DISPOSITION_ACCEPTED_FAILED,
    DISPOSITION_ACCEPTED_OWNER_LOST,
    DISPOSITION_ACCEPTED_UNFINISHED,
}


def handle_gate_show(args: argparse.Namespace) -> NoReturn:
    """Print one gate's declared decision surface."""
    try:
        kind, request_id = _resolve_kind_and_id(args)
        payload = show_gate(kind, request_id)
    except GateTurnRefError as exc:
        print(f"sase gate show: {exc}", file=sys.stderr)
        sys.exit(EXIT_REF_ERROR)
    except GateCliError as exc:
        print(f"sase gate show: {exc}", file=sys.stderr)
        sys.exit(EXIT_ERROR)
    except GateError as exc:
        sys.exit(report_gate_error("show", exc))
    except OSError as exc:
        print(f"sase gate show: cannot read gate: {exc}", file=sys.stderr)
        sys.exit(EXIT_ERROR)

    if bool(getattr(args, "json", False)):
        emit_json(payload)
    else:
        print_human_gate(payload)
    sys.exit(EXIT_OK)


def _resolve_kind_and_id(args: argparse.Namespace) -> tuple[str, str]:
    """Resolve the ``kind``/``request_id`` pair from ``--id``/``--kind`` or a ref.

    ``gate_ref`` is the only way to address a gate turn by its short id,
    member name, or owning agent name; ``--id`` plus ``--kind`` remain the
    exact, surface-neutral contract every other caller (Telegram, the mobile
    bridge, the conformance matrix) already uses.
    """
    request_id = getattr(args, "id", None)
    kind = getattr(args, "kind", None)
    gate_ref = getattr(args, "gate_ref", None)
    if request_id and kind:
        return str(kind), str(request_id)
    if request_id or kind:
        raise GateCliError("-i/--id and -k/--kind must be given together")
    if not gate_ref:
        raise GateCliError("pass a gate-turn reference, or -i/--id plus -k/--kind")
    record = resolve_gate_turn_ref(str(gate_ref), list_gate_turns())
    return record.kind, record.gate_id


def show_gate(kind: str, request_id: str) -> dict[str, Any]:
    """Return the verified, render-ready payload for one gate."""
    return _show(kind, request_id)


def _show(kind: str, request_id: str) -> dict[str, Any]:
    bundle = resolve_gate_cli_bundle(kind, request_id)
    gate = GateBranchData.from_envelope(
        bundle.envelope, default_feedback=bundle.adapter.default_feedback
    )
    poll = poll_gate(bundle.root)
    payload: dict[str, Any] = {
        "actions": [
            _action_payload(operation) for operation in _operations(bundle.envelope)
        ],
        "branches": [list(branch) for branch in gate.branches],
        "copy": _copy_payload(bundle.envelope),
        "kind": bundle.kind,
        "options": [_option_payload(option) for option in gate.options],
        "policy": _policy_payload(bundle.envelope),
        "primary_branch": list(gate.primary_branch),
        "query": gate.query,
        "request_id": bundle.request_id,
        "turn": _turn_payload(bundle.envelope),
        "status": "pending" if poll is None else _STATUS_PROJECTION[poll.status],
    }
    decisions = _payload_decisions(bundle.envelope)
    if decisions is not None:
        payload["decisions"] = decisions
        payload["review_revision"] = int(bundle.envelope.get("review_revision", 1))
    if poll is None or poll.status == "failed":
        acceptance = _acceptance_payload(bundle.root, bundle.envelope)
        if acceptance is not None:
            payload["acceptance"] = acceptance
    if payload["turn"] is not None:
        gate_turn = find_gate_turn_by_gate_id(None, bundle.request_id)
        if gate_turn is not None:
            payload["gate_turn"] = gate_turn_runtime_json(gate_turn)
    return payload


def _acceptance_payload(
    bundle_root: Path, envelope: Mapping[str, Any]
) -> dict[str, Any] | None:
    """Return additive acceptance detail for a durably accepted decision.

    ``None`` unless the gate's decision is accepted but execution has not
    published a response yet -- a plain pending gate, or one whose bundle
    carries a malformed/contradictory receipt, is reported through
    ``invalid_receipt`` instead of silently looking pending, per the
    shared :mod:`sase.gate_turn.lifecycle` policy.
    """
    facts = collect_gate_lifecycle_facts(
        bundle_root, envelope, now=time.time(), deadline=None, grace_seconds=0.0
    )
    try:
        outcome = classify_gate_lifecycle(facts)
    except ValueError as exc:
        return {"invalid_receipt": str(exc)}
    disposition = str(outcome["disposition"])
    if disposition not in _ACCEPTED_DISPOSITIONS:
        return None
    receipt = dict(facts.receipt or {})
    errors, _count, _artifact = error_artifacts(bundle_root / "errors")
    latest_error = errors[0] if errors else None
    current_failure = None
    outcome_failure = outcome.get("failure")
    if isinstance(outcome_failure, Mapping):
        current_failure = dict(outcome_failure)
    if isinstance(facts.execution_facts, Mapping):
        for key in ("current_failure", "post_response_failure"):
            raw_failure = facts.execution_facts.get(key)
            if current_failure is None and isinstance(raw_failure, Mapping):
                current_failure = dict(raw_failure)
    return {
        "can_cancel": bool(outcome.get("can_cancel")),
        "can_supersede": bool(outcome.get("can_supersede")),
        "disposition": disposition,
        "execution_owner": receipt.get("execution_owner"),
        "reason": outcome.get("reason"),
        "owner_liveness": outcome.get("owner_liveness"),
        "owner_loss": outcome.get("owner_loss"),
        "selected_option_ids": receipt.get("selected_option_ids", []),
        "source": receipt.get("source"),
        "accepted_at_unix": receipt.get("accepted_at_unix"),
        "execution_failure": current_failure,
        "execution_error": (
            None
            if latest_error is None
            else {
                "code": latest_error.code,
                "message": latest_error.message,
                "source": latest_error.source,
            }
        ),
    }


def _payload_decisions(envelope: Mapping[str, Any]) -> list[Any] | None:
    """Return frozen ``payload.decisions`` for plan gates, else ``None``."""
    payload = envelope.get("payload")
    if not isinstance(payload, dict):
        return None
    decisions = payload.get("decisions")
    if not isinstance(decisions, list) or not decisions:
        return None
    return [item for item in decisions if isinstance(item, dict)] or None


def _policy_payload(envelope: Mapping[str, Any]) -> dict[str, Any] | None:
    """Return the durable autonomy policy block, if this gate carries one.

    Plan, epic-plan, and question gates always carry the revision that
    decided them; every other kind carries no block and reports ``None``.
    """
    auto = envelope.get("auto")
    if not isinstance(auto, Mapping):
        return None
    policy = auto.get("policy")
    return dict(policy) if isinstance(policy, Mapping) and policy else None


def _copy_payload(envelope: Mapping[str, Any]) -> dict[str, Any]:
    """Return the snippets a custom gate declares for its reviewer to copy."""
    declared = declared_gate_copy(envelope)
    return {
        "items": [{"label": item.label, "text": item.text} for item in declared.items],
        "unavailable": declared.unavailable,
    }


def _operations(envelope: Mapping[str, Any]) -> tuple[GateOperation, ...]:
    raw_operations = envelope.get("operations")
    if not isinstance(raw_operations, list):
        return ()
    return tuple(
        GateOperation.from_mapping(raw, index)
        for index, raw in enumerate(raw_operations)
    )


def _option_payload(option: GateOption) -> dict[str, Any]:
    return {
        "default_selected": option.default_selected,
        "feedback": option.feedback,
        "icon": option.icon,
        "id": option.id,
        "input_schema": option.input_schema,
        "inputs": [field.to_dict() for field in option.inputs],
        "label": option.label,
        "requires_tty": option.requires_tty,
    }


def _action_payload(operation: GateOperation) -> dict[str, Any]:
    return operation.to_dict()


def _shell_payload(envelope: Mapping[str, Any]) -> dict[str, Any] | None:
    # Readers prefer the new spelling and fall back to all old spellings.
    turn = envelope.get("turn")
    if turn is None:
        # legacy sase-shell spelling
        turn = envelope.get("shell")
    return dict(turn) if isinstance(turn, Mapping) else None


def _turn_payload(envelope: Mapping[str, Any]) -> dict[str, Any] | None:
    """Return the turn block, preferring new then legacy spellings."""

    return _shell_payload(envelope)


def print_human_gate(payload: Mapping[str, Any]) -> None:
    """Print the human-readable gate show payload."""
    _print_human_gate(payload)


def _print_human_gate(payload: Mapping[str, Any]) -> None:
    console = Console()
    header = Text()
    header.append("Gate ", style="dim")
    header.append(f"{payload['kind']}/{payload['request_id']}", style="bold")
    header.append(" · ", style="dim")
    header.append(str(payload["status"]), style=_status_style(str(payload["status"])))
    console.print(header, soft_wrap=True)

    query = Text("Query: ", style="dim")
    query.append(str(payload["query"]))
    console.print(query, soft_wrap=True)

    policy = payload.get("policy")
    if isinstance(policy, Mapping) and policy:
        from sase.autonomy.cli_shared import policy_line_text

        console.print(policy_line_text(policy, str(payload["kind"])), soft_wrap=True)

    console.print(Text("Branches", style="bold"), soft_wrap=True)
    primary = list(payload["primary_branch"])
    for branch in payload["branches"]:
        line = Text("  ")
        line.append("★ " if list(branch) == primary else "  ", style="yellow")
        line.append(" AND ".join(str(option_id) for option_id in branch))
        console.print(line, soft_wrap=True)

    decisions = payload.get("decisions")
    if isinstance(decisions, list) and decisions:
        _print_decisions(console, decisions, payload.get("review_revision"))

    console.print(Text("Decision", style="bold"), soft_wrap=True)
    hide_decision_schema = isinstance(decisions, list) and bool(decisions)
    for option in payload["options"]:
        _print_option(console, option, hide_decision_schema=hide_decision_schema)

    actions = payload["actions"]
    if actions:
        console.print(Text("Actions", style="bold"), soft_wrap=True)
        for action in actions:
            _print_action(console, action)

    _print_copy(console, payload["copy"])

    acceptance = payload.get("acceptance")
    if isinstance(acceptance, Mapping):
        _print_acceptance(console, acceptance)

    # Readers prefer the new spelling and fall back to all old spellings.
    turn = payload.get("turn")
    if turn is None:
        turn = payload.get("shell")
    if isinstance(turn, Mapping):
        _print_shell(console, turn)

    gate_turn = payload.get("gate_turn")
    if gate_turn is None:
        # legacy sase-shell spelling
        gate_turn = payload.get("gate_shell")
    if isinstance(gate_turn, Mapping):
        _print_gate_turn_runtime(console, gate_turn)


def _print_decisions(
    console: Console, decisions: list[Any], review_revision: Any
) -> None:
    """Render the frozen plan decisions table instead of raw schema rows."""
    try:
        from sase.sdd._plan_display_decisions import pending_decisions_text
        from sase.sdd.plan_decisions import sheet_binding
    except Exception:
        return
    try:
        definitions = [dict(item) for item in decisions if isinstance(item, dict)]
        if not definitions:
            return
        try:
            revision = int(review_revision)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            revision = 1
        values = {
            str(item.get("id", "")): item.get("effective_default", item.get("default"))
            for item in definitions
            if str(item.get("id", ""))
        }
        sheet = sheet_binding(definitions, values, revision)
        console.print(Text("Decisions", style="bold"), soft_wrap=True)
        console.print(pending_decisions_text(sheet), soft_wrap=True)
    except Exception:
        return


def _print_option(
    console: Console, option: Mapping[str, Any], *, hide_decision_schema: bool = False
) -> None:
    line = Text("  ")
    if option["icon"]:
        line.append(f"{option['icon']} ")
    line.append(str(option["id"]), style="bold")
    line.append(f" — {option['label']}", style="dim")
    if option["feedback"] != "disabled":
        line.append(f" · feedback {option['feedback']}", style="dim")
    if option.get("requires_tty"):
        line.append(" · requires TTY", style="bold yellow")
    if option.get("requires_tty") and str(option.get("id")) == "approve":
        line.append(" · use `sase sudo answer <id>`", style="dim")
    if not option["default_selected"]:
        line.append(" · off by default", style="dim")
    console.print(line, soft_wrap=True)

    fields = option["inputs"]
    if fields:
        for field in fields:
            console.print(_field_line(field), soft_wrap=True)
        return
    schema = option["input_schema"]
    if hide_decision_schema:
        remaining = _non_decision_schema(schema)
        if remaining is None:
            return
        schema = remaining
    console.print(
        Text(f"      input: {_raw_schema_summary(schema)}", style="dim"),
        soft_wrap=True,
    )


def _non_decision_schema(schema: object) -> object | None:
    """Strip ``decision_*`` properties; ``None`` when none remain."""
    if not isinstance(schema, Mapping) or not schema:
        return schema
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return schema
    kept = {
        name: spec
        for name, spec in properties.items()
        if not str(name).startswith("decision_")
    }
    if not kept:
        return None
    if len(kept) == len(properties):
        return schema
    reduced = dict(schema)
    reduced["properties"] = kept
    required = schema.get("required")
    if isinstance(required, list):
        reduced["required"] = [name for name in required if name in kept]
    return reduced


def _field_line(field: Mapping[str, Any]) -> Text:
    line = Text("      ")
    line.append(str(field["id"]), style="cyan")
    line.append(f" ({field['type']}", style="dim")
    if field["repeatable"]:
        line.append("[]", style="dim")
    line.append(", required)" if field["required"] else ", optional)", style="dim")
    line.append(f" {field['label']}")
    if field["choices"]:
        values = ", ".join(str(choice["value"]) for choice in field["choices"])
        line.append(f" · one of {values}", style="dim")
    if field["default"] is not None:
        line.append(f" · default {field['default']!r}", style="dim")
    if field["secret"]:
        line.append(" · secret", style="magenta")
    return line


def _raw_schema_summary(schema: object) -> str:
    """Describe a raw ``input_schema`` in the words an author needs."""
    if not isinstance(schema, Mapping) or not schema:
        return "any JSON object (permissive raw schema)"
    properties = schema.get("properties")
    required = schema.get("required")
    if not isinstance(properties, Mapping) or not properties:
        return "raw schema, no declared properties"
    required_names = set(required) if isinstance(required, Sequence) else set()
    rendered = ", ".join(
        f"{name}{'*' if name in required_names else ''}" for name in sorted(properties)
    )
    return f"raw schema: {rendered} (* required)"


def _print_action(console: Console, action: Mapping[str, Any]) -> None:
    line = Text("  ")
    if action.get("icon"):
        line.append(f"{action['icon']} ")
    if action.get("key"):
        line.append(f"[{action['key']}] ", style="yellow")
    line.append(str(action["id"]), style="bold")
    line.append(f" — {action['label']}", style="dim")
    line.append(f" · {action['kind']}", style="dim")
    if action["kind"] == "edit_file":
        line.append(f" · edits {action['edit_target']}", style="dim")
    else:
        line.append(f" · display {action['display']}", style="dim")
    console.print(line, soft_wrap=True)
    if action.get("description"):
        console.print(
            Text(f"      {action['description']}", style="dim"), soft_wrap=True
        )


def _print_copy(console: Console, declared: Mapping[str, Any]) -> None:
    """Print each snippet in full, in the order the reviewer will paste them."""
    items = declared["items"]
    unavailable = declared["unavailable"]
    if not items and not unavailable:
        return
    console.print(Text("Copy", style="bold"), soft_wrap=True)
    for index, item in enumerate(items, start=1):
        head = Text(f"  {index}. ", style="dim")
        lines = item["text"].split("\n")
        if item["label"]:
            head.append(item["label"], style="bold")
        else:
            head.append(lines.pop(0))
        console.print(head, soft_wrap=True)
        for line in lines:
            console.print(Text(f"     {line}"), soft_wrap=True)
    if unavailable:
        console.print(
            Text(f"  ⚑ {unavailable} unavailable: malformed", style="bold yellow"),
            soft_wrap=True,
        )


def _print_acceptance(console: Console, acceptance: Mapping[str, Any]) -> None:
    console.print(Text("Acceptance", style="bold"), soft_wrap=True)
    invalid_receipt = acceptance.get("invalid_receipt")
    if invalid_receipt:
        console.print(
            Text(f"  ⚑ invalid decision receipt: {invalid_receipt}", style="bold red"),
            soft_wrap=True,
        )
        return
    line = Text("  ")
    selected = acceptance.get("selected_option_ids") or []
    line.append(", ".join(str(option_id) for option_id in selected), style="bold")
    line.append(" accepted", style="dim")
    source = acceptance.get("source")
    if source:
        line.append(f" · source {source}", style="dim")
    console.print(line, soft_wrap=True)
    console.print(
        Text(
            f"  {acceptance.get('reason') or 'execution has not published a response yet'}",
            style="dim",
        ),
        soft_wrap=True,
    )
    owner_liveness = acceptance.get("owner_liveness")
    if owner_liveness:
        console.print(
            Text(f"  owner liveness: {owner_liveness}", style="dim"),
            soft_wrap=True,
        )
    failure = acceptance.get("execution_failure")
    if isinstance(failure, Mapping):
        console.print(
            Text(
                f"  ⚑ current failure ({failure.get('stage')}/{failure.get('code')}): "
                f"{failure.get('message')}",
                style="bold yellow",
            ),
            soft_wrap=True,
        )
    if acceptance.get("can_cancel") or acceptance.get("can_supersede"):
        console.print(
            Text("  recovery can cancel or accept a different decision", style="dim"),
            soft_wrap=True,
        )
    execution_error = acceptance.get("execution_error")
    if failure is None and isinstance(execution_error, Mapping):
        console.print(
            Text(
                f"  ⚑ recorded execution error ({execution_error.get('code')}): "
                f"{execution_error.get('message')}",
                style="bold yellow",
            ),
            soft_wrap=True,
        )
        console.print(
            Text(
                "  this is historical evidence, not proof a current retry is dead",
                style="dim",
            ),
            soft_wrap=True,
        )


def _print_shell(console: Console, shell: Mapping[str, Any]) -> None:
    console.print(Text("Gate Turn", style="bold"), soft_wrap=True)
    line = Text("  ")
    line.append(str(shell.get("pending_status") or "GATE"), style="bold")
    line.append(" → ", style="dim")
    line.append(str(shell.get("settled_status") or "GATED"), style="bold")
    workspace = shell.get("workspace")
    if workspace:
        line.append(f" · workspace {workspace}", style="dim")
    suffix = shell.get("suffix")
    if suffix:
        line.append(f" · suffix {suffix}", style="dim")
    console.print(line, soft_wrap=True)
    next_policy = shell.get("next")
    if isinstance(next_policy, Mapping):
        output = next_policy.get("output")
        if isinstance(output, list):
            output_text = ", ".join(str(item) for item in output)
        else:
            output_text = str(output or "")
        followup = Text("      next: ", style="dim")
        followup.append(str(next_policy.get("fork") or "session"))
        if output_text:
            followup.append(f" · output {output_text}", style="dim")
        if next_policy.get("model"):
            followup.append(f" · model {next_policy['model']}", style="dim")
        console.print(followup, soft_wrap=True)


def _print_gate_turn_runtime(console: Console, gate_turn: Mapping[str, Any]) -> None:
    """Print the live gate-turn state ``sase gate show`` extends onto §5."""
    console.print(Text("Gate Turn Runtime", style="bold"), soft_wrap=True)
    line = Text("  ")
    line.append(str(gate_turn["gate_state"]), style="bold")
    line.append(f" · {gate_turn['status_label']}", style="dim")
    line.append(f" · member {gate_turn['member_agent_name']}", style="dim")
    console.print(line, soft_wrap=True)
    if gate_turn.get("holds_workspace_claim"):
        console.print(
            Text("  holds a workspace claim", style="bold yellow"), soft_wrap=True
        )
    if gate_turn.get("followup_agent"):
        line = Text("  follow-up: ", style="dim")
        line.append(str(gate_turn["followup_agent"]), style="bold")
        if gate_turn.get("followup_outcome"):
            line.append(f" ({gate_turn['followup_outcome']})", style="dim")
        console.print(line, soft_wrap=True)
    if gate_turn.get("followup_needs_attention"):
        reason = gate_turn.get("followup_error") or gate_turn.get(
            "followup_degraded_reason"
        )
        console.print(
            Text(f"  ⚑ follow-up needs attention: {reason}", style="bold yellow"),
            soft_wrap=True,
        )
        resume = gate_turn.get("followup_resume_command")
        if resume:
            console.print(Text(f"  resume with: {resume}", style="dim"), soft_wrap=True)
    failure = gate_turn.get("execution_failure")
    if isinstance(failure, dict):
        stage = failure.get("stage") or "execution"
        code = failure.get("code") or "failed"
        message = failure.get("message") or ""
        console.print(
            Text(
                f"  ✗ execution failed ({stage}/{code}): {message}".rstrip(),
                style="bold #FF5F5F",
            ),
            soft_wrap=True,
        )
        report = failure.get("error_report_path")
        if isinstance(report, str) and report:
            console.print(
                Text(f"  error report: {report}", style="dim"), soft_wrap=True
            )
        recovery = gate_turn.get("recovery_commands")
        if isinstance(recovery, dict):
            for key in ("resume_command", "restart_command", "cancel_command"):
                command = recovery.get(key)
                if isinstance(command, str) and command:
                    label = key.removesuffix("_command")
                    console.print(
                        Text(f"  {label} with: {command}", style="dim"),
                        soft_wrap=True,
                    )


def _status_style(status: str) -> str:
    return {
        "pending": "bold cyan",
        "answered": "bold green",
        "cancelled": "bold yellow",
        "timeout": "bold yellow",
        "failed": "bold red",
    }[status]


__all__ = ["handle_gate_show"]
