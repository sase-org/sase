"""Which launch values a start file keeps, and what each of them may hold.

A launch hands its runner values through the environment. Only the ones named
here are written down, so an ambient variable or a credential never is. A value
that nobody sorted into one of the two groups makes the launch unsafe to repeat:
the reader refuses it instead of starting an agent that lacks an input.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Literal

ValueKind = Literal["text", "flag", "integer", "object", "array", "path"]

#: Values that a runner still reads after its boot.
SAVED_LAUNCH_VALUES: Mapping[str, ValueKind] = {
    "SASE_AGENT_AUTO_DISMISS": "text",
    # The claim checks this permission again, so a second boot may bring it along.
    "SASE_AGENT_BEAD_TAKEOVER": "object",
    "SASE_AGENT_DEFERRED_TARGET_WORKSPACE_DIR": "path",
    "SASE_AGENT_DEFERRED_TARGET_WORKSPACE_NUM": "integer",
    "SASE_AGENT_PINNED_WORKSPACE_FALLBACK": "text",
    "SASE_AGENT_RETRY_ATTEMPT": "integer",
    "SASE_AGENT_RETRY_CHAIN_ROOT_TIMESTAMP": "text",
    "SASE_AGENT_RETRY_HANDOFF": "path",
    "SASE_AGENT_RETRY_OF_TIMESTAMP": "text",
    "SASE_AGENT_SESSION_ATTACH": "object",
    "SASE_AGENT_VAR_UPSTREAMS_JSON": "array",
    "SASE_BEAD_ID": "text",
    # Which job proposed the launch. These come from the launch itself, never
    # from the job that happens to run around it.
    "SASE_CHOP_ADMISSION_FINGERPRINT": "text",
    "SASE_CHOP_ADMISSION_LOGICAL_ID": "text",
    "SASE_CHOP_LUMBERJACK": "text",
    "SASE_CHOP_NAME": "text",
    "SASE_CHOP_PROMPT_HASH": "text",
    "SASE_CHOP_PROPOSAL_ID": "text",
    "SASE_CHOP_PROPOSAL_INDEX": "integer",
    "SASE_CHOP_RUN_ID": "text",
    "SASE_JOB_ADMISSION_FINGERPRINT": "text",
    "SASE_JOB_ADMISSION_LOGICAL_ID": "text",
    "SASE_JOB_NAME": "text",
    "SASE_JOB_PROMPT_HASH": "text",
    "SASE_JOB_PROPOSAL_ID": "text",
    "SASE_JOB_PROPOSAL_INDEX": "integer",
    "SASE_JOB_ROUTINE": "text",
    "SASE_JOB_RUN_ID": "text",
    "SASE_HIJACK_LAUNCH_IDENTITY": "text",
    "SASE_HIJACK_RECOVERY_DESCRIPTOR": "object",
    "SASE_HIJACK_RECOVERY_LINEAGE": "object",
    "SASE_HIJACK_RECOVERY_STRICT": "flag",
    # Lets a session member claim its ``--`` name, on every boot.
    "SASE_INTERNAL_AGENT_NAME_BYPASS": "flag",
    "SASE_LAUNCH_SUBMITTED_AT": "text",
    "SASE_LAUNCH_SWARM_MACROS": "array",
    "SASE_MODEL_ALIAS_OVERRIDES": "object",
    "SASE_MODEL_OVERRIDE": "text",
    "SASE_MONITOR_CONTINUATION": "flag",
    "SASE_MONITOR_DELIVERY_ARTIFACTS_DIR": "path",
    "SASE_MONITOR_DELIVERY_IDENTITY": "text",
    "SASE_MONITOR_DELIVERY_KEY": "object",
    "SASE_MULTI_AGENT_PROMPT_FILE": "path",
    # A path or a ``plan:`` reference.
    "SASE_PLAN": "text",
    "SASE_PROMPT_AUTHORSHIP": "text",
    "SASE_PROMPT_ORIGIN": "text",
    "SASE_PROMPT_SOURCE_SURFACE": "text",
    "SASE_REPEAT_ITERATION": "integer",
    "SASE_REPEAT_NAME": "text",
    "SASE_REPEAT_PREV_NAME": "text",
    "SASE_REPEAT_TOTAL": "integer",
    "SASE_STAGED_SUCCESSOR_ID": "text",
    "SASE_STAGED_SUCCESSOR_ORIGIN_DIR": "path",
}

#: Values that are used up by the time a start file is complete. The launcher
#: alone reads some of them. The runner's boot moves the rest into
#: ``agent_meta.json``, where a runner that boots again finds them, or has their
#: effect behind it.
SETTLED_LAUNCH_VALUES: frozenset[str] = frozenset(
    {
        "SASE_AGENT_CLAN_MEMBERSHIP",
        "SASE_AGENT_CLAN_TRIBE_HANDOFF",
        "SASE_AGENT_FORCE_REUSE_BEAD",
        "SASE_AGENT_GENERATED_NAME",
        "SASE_AGENT_LOCAL_MACROS",
        "SASE_AGENT_PLANNED_NAME",
        "SASE_AGENT_PREDECESSOR_CONTEXT",
        "SASE_AUTO_RESTART_PROVENANCE",
        "SASE_COMMIT_EXPECTATION",
        "SASE_EPIC_BEAD_ID",
        "SASE_EPIC_CLAN_SUMMARY_SCRIPT",
        "SASE_EPIC_CLAN_TRIBE",
        "SASE_EPIC_PLAN_REF",
        "SASE_EPIC_PLAN_SNAPSHOT",
        "SASE_ESCALATION_LINEAGE_JSON",
        "SASE_LAUNCH_BEAD_CLOSE_EVENT",
        "SASE_LAUNCH_BEAD_ID",
        "SASE_LAUNCH_DISPATCH_FINGERPRINT",
        "SASE_LAUNCH_FOLLOWS",
        "SASE_LAUNCH_HOLD_KEY",
        "SASE_LAUNCH_LOGICAL_ID",
        "SASE_LAUNCH_UNIT",
        "SASE_PHASE_BEAD_ID",
        "SASE_QUEUE_ROLES",
        "SASE_QUEUE_WEIGHT_ROLE",
        "SASE_ROLE_GRANT",
        "SASE_SWARM_OWNER",
        "SASE_URGENCY",
    }
)

LAUNCH_VALUE_NAMES: frozenset[str] = SETTLED_LAUNCH_VALUES | set(SAVED_LAUNCH_VALUES)

#: Saved values that can name a file, which may be in temporary storage.
FILE_LAUNCH_VALUES: tuple[str, ...] = (
    "SASE_AGENT_RETRY_HANDOFF",
    "SASE_MULTI_AGENT_PROMPT_FILE",
    "SASE_PLAN",
)


def launch_value_fits(name: str, value: object) -> bool:
    """Return whether *value* is what the saved launch value *name* may hold."""
    kind = SAVED_LAUNCH_VALUES.get(name)
    if kind is None or not isinstance(value, str) or not value or "\0" in value:
        return False
    if kind == "flag":
        return value == "1"
    if kind == "integer":
        return value.isascii() and value.isdigit()
    if kind == "path":
        return value.startswith(("/", "~/"))
    if kind in ("object", "array"):
        try:
            parsed = json.loads(value)
        except ValueError:
            return False
        return isinstance(parsed, dict if kind == "object" else list)
    return True


__all__ = [
    "FILE_LAUNCH_VALUES",
    "LAUNCH_VALUE_NAMES",
    "SAVED_LAUNCH_VALUES",
    "SETTLED_LAUNCH_VALUES",
    "launch_value_fits",
]
