"""Read-only restart view shared by status and the resume target picker.

Turn directories index the snapshot locally. Only the display fields of each
agent belong in machine output. Eligibility is advisory until continue_turn
rechecks the exact snapshot under the restart and hijack locks.
"""

from __future__ import annotations

import re
import shlex
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.core.agent_identity_facade import AgentIdentitySnapshot, present_agent_name

if TYPE_CHECKING:
    from sase.reboot.state import RebootState, Turn

type _Json = dict[str, Any]

BEFORE_BOOT = frozenset({"preparing", "pausing", "rebooting"})
CALLED_OFF = frozenset({"canceling", "canceled"})


def diagnostic(value: str | None) -> str | None:
    """Keep one short line of an error, omitting credentials and payloads."""
    from sase.diagnostics.models import redact_string

    if not isinstance(value, str) or not value.strip():
        return None
    line = value.strip().splitlines()[0]
    if re.search(r"(?i)://[^/\s]+@|\b(bearer|authorization|prompt)\b|[{}]", line):
        return "Details withheld"
    return redact_string("".join(c for c in line if c.isprintable()))[:300]


def resume_command(name: str) -> str:
    return shlex.join(
        ["sase", "reboot", "resume", *(["--"] if name.startswith("-") else []), name]
    )


def pause_warnings(
    finishing: bool, save_state: str | None, reason: str | None
) -> list[str]:
    warnings = []
    if finishing:
        warnings.append("Check for an unfinished commit before repeating any work.")
    if save_state == "failed":
        warnings.append(f"Work not saved ({reason or 'no verified snapshot'}).")
    return warnings


@dataclass(frozen=True, slots=True)
class AgentStatus:
    name: str
    status: str
    reason: str
    text: str
    action: str | None
    command: str | None
    restart_id: str
    note: str | None = None
    save_state: str | None = None
    save_reason: str | None = None
    finishing: bool = False
    expires_at: float | None = None
    warning_error: str | None = None

    @property
    def warnings(self) -> list[str]:
        return pause_warnings(self.finishing, self.save_state, self.save_reason)

    @property
    def continues_in_bulk(self) -> bool:
        """Whether one key may continue it with all the others. With a warning, a
        person looks at it first."""
        return self.action == "resume" and not self.warnings

    def inspect(self, reason: str, text: str) -> AgentStatus:
        return replace(
            self,
            status="needs_you",
            reason=reason,
            text=text,
            action="inspect",
            command=f"sase agent show {shlex.quote(self.name)}",
        )


def next_step(state: RebootState) -> str | None:
    """Say what becomes of a planned restart that did not happen yet."""
    match state.record and state.record["state"]:
        case "preparing" | "pausing":
            return (
                "If the reboot command is gone, recovery calls the restart off and "
                "continues the paused agents."
            )
        case "rebooting":
            return (
                "If the machine stays up for a minute, recovery calls the restart "
                "off and continues the paused agents."
            )
        case "canceling":
            return (
                "Recovery keeps trying to continue the paused agents. Another "
                "reboot can start once they are all accounted for."
            )
    return None


def agent_statuses(state: RebootState) -> dict[str, AgentStatus]:
    """Project the latest restart plus still-outstanding rows from older ones."""
    if not state.record:
        return {}
    identity = AgentIdentitySnapshot.current()
    keys = dict.fromkeys((*state.record["agents"], *state.carried))
    agents = {key: _agent(state, state.turns[key], identity) for key in keys}
    names = Counter(
        agent.name
        for key, agent in agents.items()
        if state.agent_row(key).get("hold") and agent.status not in {"back", "stopped"}
    )
    return {
        key: agent.inspect("ambiguous_name", "More than one pause has this name.")
        if agent.action == "resume" and names[agent.name] > 1
        else agent
        for key, agent in sorted(agents.items(), key=lambda pair: pair[1].name)
    }


def _agent(
    state: RebootState, turn: Turn, identity: AgentIdentitySnapshot
) -> AgentStatus:
    from sase.reboot.records import UnreadableRecord, read_turn_records

    assert state.record
    key = turn.turn_dir
    row = state.agent_row(key)
    hold = row.get("hold")
    name = row.get("name") or read_turn_records(key).text("name")
    name = present_agent_name(name, identity) if name else Path(key).name
    carried = state.carried.get(key)
    restart_id = carried.restart_id if carried else state.record["restart_id"]
    if hold:
        restart_id = hold["restart_id"]
    agent = _from_row(row, name, restart_id)
    called_off = state.record["state"] in CALLED_OFF
    if called_off and row["state"] == "listed":
        return replace(agent, status="unchanged", text="The restart never stopped it.")
    if called_off and row["state"] in {"pausing", "paused"} and row.get("note"):
        # A later pass tries again, but it may take a person to get it unstuck.
        return agent.inspect("unfinished_pause", "Its pause could not be undone yet.")
    if not hold or row["state"] in {"back", "left_alone"}:
        return agent
    if row["state"] == "held" and state.record["state"] in BEFORE_BOOT:
        return replace(
            agent,
            status="paused",
            text="Can be continued once the planned restart is over.",
            action="wait",
            command=None,
        )
    try:
        return _pause(state, turn, agent, hold, identity)
    except (KeyError, OSError, TypeError, ValueError, UnreadableRecord):
        return agent.inspect(
            "unverified_hold", "Cannot verify the pause and workspace claim."
        )


def _from_row(row: _Json, name: str, restart_id: str) -> AgentStatus:
    status = row["state"]
    if status == "left_alone":
        status = "stopped" if row.get("after") == "stay_stopped" else "unchanged"
    if status == "held":
        status = "needs_you"
    action = "wait" if status in {"pending", "starting", "pausing", "paused"} else None
    hold = row.get("hold")
    agent = AgentStatus(
        name=name,
        status=status,
        reason=row["reason"],
        text=diagnostic(row.get("text")) or row["reason"].replace("_", " "),
        note=diagnostic(row.get("note")),
        action=action,
        command=None,
        restart_id=restart_id,
        finishing=bool(hold and hold["finishing"]) or row["reason"] == "finishing",
        save_state=("verified" if hold["work_saved"] else "failed") if hold else None,
    )
    return agent.inspect(agent.reason, agent.text) if status == "needs_you" else agent


def _pause(
    state: RebootState,
    turn: Turn,
    agent: AgentStatus,
    hold: _Json,
    identity: AgentIdentitySnapshot,
) -> AgentStatus:
    from sase.agent.hijack import ledger
    from sase.agent.hijack.core import agent_hijack_provenance
    from sase.config import load_merged_config
    from sase.core.machine_restart_facade import judge_restart_hold
    from sase.core.process_identity import current_boot_id
    from sase.reboot._pause_stop import hold_observation
    from sase.reboot.expiry import expiry_status
    from sase.workspace_provider.store import held_claim_ttl_days_from_config

    record = state.record
    assert record
    key = turn.turn_dir
    hijack = ledger.load_record(hold["hijack_id"])
    if (
        not hijack
        or hijack["hijack_id"] != hold["hijack_id"]
        or hijack["artifacts_dir"] != key
        or hijack["project_file"] != turn.project_file
        or agent_hijack_provenance(hijack)["restart_id"] != hold["restart_id"]
        or not isinstance(hijack.get("agent_name"), str)
        or present_agent_name(hijack["agent_name"], identity) != agent.name
    ):
        return agent.inspect("unverified_hold", "Cannot match the pause to this turn.")

    # Preview the same transitions the recovery job would apply. These return
    # new values only. Never settle a launch or repair a ledger during a read.
    if key not in record["agents"]:
        record = _preview(record, key, "agent_carried", agent=state.carried[key].agent)
    if hijack["state"] in {"resolved", "expired", "dismissed"}:
        ended = _preview(record, key, "agent_hold_ended", hijack=hijack)
        return _from_row(ended["agents"][key], agent.name, agent.restart_id)
    if hijack["state"] == "resolving" and record["agents"][key]["state"] != "needs_you":
        return replace(agent, status="starting", action="wait", command=None)
    if hijack["state"] != "held":
        return agent

    ttl = held_claim_ttl_days_from_config(load_merged_config())
    expiry = expiry_status(hijack, ttl)
    save = hijack.get("save_result") or {}
    agent = replace(
        agent,
        expires_at=expiry["expires_at"],
        warning_error=diagnostic(expiry.get("warning_error")),
        save_state=save.get("state", agent.save_state),
        save_reason=diagnostic(save.get("reason")),
    )
    if record["agents"][key]["state"] != "held":
        return agent
    if state.boot.boot_id != current_boot_id():
        return agent.inspect("boot_changed", "Wait for recovery to observe this boot.")
    observation = hold_observation(state, turn, hijack, preview=True)
    decision = judge_restart_hold(record, observation)
    if not decision["eligible"]:
        return agent.inspect(decision["reason"], decision["text"])
    return replace(
        agent, status="paused", action="resume", command=resume_command(agent.name)
    )


def _preview(record: Mapping[str, Any], key: str, event: str, **facts: Any) -> _Json:
    from sase.core.machine_restart_facade import advance_restart

    return advance_restart(
        record, [{"event": event, "key": key, **facts}], at=record["updated_at"]
    )
