"""Python facade for the sase-core rule that lets one agent take another's bead.

The Rust binding owns the rule. Callers gather the facts, and
:mod:`sase.bead.takeover` is the one place that does so for a real bead.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any, Literal

from sase.core.rust import require_rust_binding

if TYPE_CHECKING:
    from sase.bead.model import BeadCompletionFailure
    from sase.core.stranded_work_facade import StrandedWorkVerdict

_WIRE_SCHEMA_VERSION = 1

TakeoverAction = Literal["takeover", "ordinary_claim", "refuse"]


@dataclass(frozen=True, slots=True)
class BeadTakeoverDecision:
    """What the rule says about one agent that wants one bead."""

    action: TakeoverAction
    reason: str
    earlier_owner: str | None = None
    holder: str | None = None
    holder_kind: str | None = None
    delegates: tuple[str, ...] = ()
    blocked_by: tuple[str, ...] = ()
    verdict_reason: str | None = None
    settle_remaining_seconds: float | None = None


def evaluate_bead_takeover(
    *,
    status: str,
    assignee: str | None,
    completion_failure: BeadCompletionFailure | None,
    verdict: StrandedWorkVerdict | None,
    claiming_agent: str | None,
    claiming_session: str | None,
    now: float,
    settle_grace_seconds: float,
    owner_remote: bool = False,
    owner_machine: str | None = None,
) -> BeadTakeoverDecision:
    """Ask the core rule whether the claiming agent may have the bead.

    The rule compares names exactly, so pass the assignee's own spelling for a
    claimer that is the same agent.
    """
    from sase.bead.completion_failure_codec import completion_failure_to_dict

    raw = require_rust_binding("bead_takeover_evaluate")(
        {
            "schema_version": _WIRE_SCHEMA_VERSION,
            "status": status,
            "assignee": assignee,
            "completion_failure": (
                None
                if completion_failure is None
                else completion_failure_to_dict(completion_failure)
            ),
            "verdict": None if verdict is None else _verdict_to_wire(verdict),
            "claiming_agent": claiming_agent,
            "claiming_session": claiming_session,
            "now": now,
            "settle_grace_seconds": settle_grace_seconds,
            "owner_remote": owner_remote,
            "owner_machine": owner_machine,
        }
    )
    if not isinstance(raw, Mapping):
        raise RuntimeError(
            "sase_core_rs bead_takeover_evaluate returned a non-mapping decision"
        )
    action = raw.get("action")
    if action not in ("takeover", "ordinary_claim", "refuse"):
        raise RuntimeError(
            f"sase_core_rs bead_takeover_evaluate returned the action {action!r}"
        )
    return BeadTakeoverDecision(
        action=action,
        reason=str(raw.get("reason") or ""),
        earlier_owner=raw.get("earlier_owner"),
        holder=raw.get("holder"),
        holder_kind=raw.get("holder_kind"),
        delegates=tuple(raw.get("delegates") or ()),
        blocked_by=tuple(raw.get("blocked_by") or ()),
        verdict_reason=raw.get("verdict_reason"),
        settle_remaining_seconds=raw.get("settle_remaining_seconds"),
    )


def _verdict_to_wire(verdict: StrandedWorkVerdict) -> dict[str, Any]:
    from sase.bead.completion_failure_codec import completion_failure_to_dict

    wire = asdict(verdict)
    for name in ("delegates", "blocked_by", "blocks"):
        wire[name] = list(wire[name])
    failure = verdict.completion_failure
    wire["completion_failure"] = (
        None if failure is None else completion_failure_to_dict(failure)
    )
    return wire


__all__ = ["BeadTakeoverDecision", "TakeoverAction", "evaluate_bead_takeover"]
