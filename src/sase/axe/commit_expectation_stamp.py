"""Host-stamped ``commit_expectation`` launch fact for the expected-commit policy.

With the ``expected_commit_policy`` beta flag on, the host stamps a
``commit_expectation`` object into ``agent_meta.json`` for every launch that is
expected to land a commit:

- role ``code`` tale coders (``source: role:code``);
- ``work_phase_bead`` launches (``source: tag:work_phase_bead``);
- ``work_task_bead`` launches (``source: tag:work_task_bead``).

The decision comes from launch identity only: the agent-session role the host
assigned, or a host-only launch request (:data:`SASE_COMMIT_EXPECTATION_ENV`)
that ``sase bead work`` and the direct-approval coder ladder put in the child
environment. Prompt text, size, and the finalizer plan never decide it.
Only an approved plan's ``expect_commit: false`` turns ``mode`` into
``optional`` (``source: plan:<ref>#<phase>`` or ``plan:<ref>``); see
:mod:`sase.axe.commit_expectation_plan`.

The stamp is always a non-empty object, never a bare boolean, so the
truthy-only metadata copy loops carry it even when ``mode`` is ``optional``.
Same-assignment follow-ups (monitor, gate, successor, and handoff members, and
host-composed session attaches) inherit it with ``inherited_from`` set to the
predecessor; a genuinely new assignment in an old session starts fresh. An
in-process retry archives and clears the failed attempt's
``NO_COMMIT_REASON`` so it can never satisfy the retry.

With the flag off nothing here writes anything.
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sase.macro.tags import MacroTag

_logger = logging.getLogger(__name__)

COMMIT_EXPECTATION_FIELD = "commit_expectation"
# Host-recorded launch request carried by an accepted-plan successor's
# relationships (and the plan gate turn's metadata) when an approved tale
# opts out with ``expect_commit: false``.
COMMIT_EXPECTATION_REQUEST_FIELD = "commit_expectation_request"
SASE_COMMIT_EXPECTATION_ENV = "SASE_COMMIT_EXPECTATION"
NO_COMMIT_REASON_VARIABLE = "NO_COMMIT_REASON"
NO_COMMIT_REASON_ARCHIVE_FILENAME = "no_commit_reason.json"
CODER_AGENT_SESSION_ROLE = "code"

MODE_REQUIRED = "required"
MODE_OPTIONAL = "optional"
_MODES = frozenset({MODE_REQUIRED, MODE_OPTIONAL})

SOURCE_ROLE_CODE = f"role:{CODER_AGENT_SESSION_ROLE}"
SOURCE_WORK_PHASE_BEAD = f"tag:{MacroTag.work_phase_bead.value}"
SOURCE_WORK_TASK_BEAD = f"tag:{MacroTag.work_task_bead.value}"
_SOURCE_PREFIXES = ("role:", "tag:", "plan:")

_OUTPUT_VARIABLES_FIELD = "output_variables"


@dataclass(frozen=True)
class CommitExpectationRequest:
    """A host-only launch request decoded from the child environment.

    ``assignment_id`` is set only when the request continues an existing
    assignment (spawn-on-retry); otherwise the stamp starts a new one.
    """

    source: str
    mode: str = MODE_REQUIRED
    assignment_id: str | None = None
    inherited_from: str | None = None


def commit_expectation_policy_enabled() -> bool:
    """Return whether the ``expected_commit_policy`` flag is on."""
    from sase.feature_flags import FeatureFlag, current_flags

    try:
        return bool(current_flags().enabled(FeatureFlag.expected_commit_policy))
    except Exception:
        _logger.warning("expected_commit_policy flag lookup failed", exc_info=True)
        return False


def _valid_source(value: object) -> bool:
    return (
        isinstance(value, str)
        and value.strip() == value
        and any(
            value.startswith(prefix) and len(value) > len(prefix)
            for prefix in _SOURCE_PREFIXES
        )
    )


def _clean_str(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _new_commit_expectation(
    source: str,
    *,
    mode: str = MODE_REQUIRED,
    assignment_id: str | None = None,
    inherited_from: str | None = None,
) -> dict[str, Any]:
    """Return a fresh stamp object, starting a new assignment by default."""
    if mode not in _MODES:
        raise ValueError(f"invalid commit expectation mode: {mode!r}")
    if not _valid_source(source):
        raise ValueError(f"invalid commit expectation source: {source!r}")
    return {
        "mode": mode,
        "source": source,
        "assignment_id": assignment_id or uuid.uuid4().hex,
        "inherited_from": inherited_from,
    }


def coerce_commit_expectation(value: object) -> dict[str, Any] | None:
    """Return a normalized stamp, or ``None`` when *value* is not one."""
    if not isinstance(value, Mapping):
        return None
    mode = value.get("mode")
    source = value.get("source")
    assignment_id = _clean_str(value.get("assignment_id"))
    if mode not in _MODES or not _valid_source(source) or assignment_id is None:
        return None
    inherited_from = value.get("inherited_from")
    return {
        "mode": mode,
        "source": source,
        "assignment_id": assignment_id,
        "inherited_from": _clean_str(inherited_from),
    }


def _inherit_commit_expectation(
    value: object,
    *,
    predecessor: str | None,
) -> dict[str, Any] | None:
    """Return the same-assignment stamp a follow-up of *value* carries."""
    stamp = coerce_commit_expectation(value)
    if stamp is None:
        return None
    stamp["inherited_from"] = _clean_str(predecessor) or stamp["inherited_from"]
    return stamp


def commit_expectation_launch_env(
    source: str,
    *,
    mode: str = MODE_REQUIRED,
    assignment_id: str | None = None,
    inherited_from: str | None = None,
) -> dict[str, str]:
    """Return the host-only child env that asks the runner to stamp a launch.

    Empty when the flag is off, so flag-off launches carry no new env.
    """
    if not commit_expectation_policy_enabled():
        return {}
    payload: dict[str, str] = {"mode": mode, "source": source}
    if assignment_id:
        payload["assignment_id"] = assignment_id
        if inherited_from:
            payload["inherited_from"] = inherited_from
    if _decode_commit_expectation_request(json.dumps(payload)) is None:
        raise ValueError(f"invalid commit expectation launch request: {payload!r}")
    return {
        SASE_COMMIT_EXPECTATION_ENV: json.dumps(
            payload, sort_keys=True, separators=(",", ":")
        )
    }


def _decode_commit_expectation_request(
    raw: str | None,
) -> CommitExpectationRequest | None:
    """Parse a launch request env value, or ``None`` when malformed."""
    if not raw:
        return None
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    source = payload.get("source")
    mode = payload.get("mode", MODE_REQUIRED)
    if not _valid_source(source) or mode not in _MODES:
        return None
    assert isinstance(source, str)
    assignment_id = _clean_str(payload.get("assignment_id"))
    return CommitExpectationRequest(
        source=source,
        mode=mode,
        assignment_id=assignment_id,
        inherited_from=(
            _clean_str(payload.get("inherited_from")) if assignment_id else None
        ),
    )


def recorded_commit_expectation_request(
    value: object,
) -> CommitExpectationRequest | None:
    """Decode a host-recorded ``{mode, source}`` request, or ``None``.

    A recorded request always starts a new assignment, so any recorded
    assignment fields are ignored.
    """
    if not isinstance(value, Mapping):
        return None
    payload = {key: value.get(key) for key in ("mode", "source")}
    return _decode_commit_expectation_request(json.dumps(payload))


def recorded_commit_expectation_env(value: object) -> dict[str, str]:
    """Return the launch env for a host-recorded request (empty when absent)."""
    request = recorded_commit_expectation_request(value)
    if request is None:
        return {}
    return commit_expectation_launch_env(request.source, mode=request.mode)


def consume_commit_expectation_request(
    environ: MutableMapping[str, str] | None = None,
) -> CommitExpectationRequest | None:
    """Pop and decode the host-only launch request.

    Popping keeps the request scoped to this one child: the agent's own nested
    launches never inherit it. A malformed value is dropped with a warning and
    the launch behaves as if it were unstamped.
    """
    env = os.environ if environ is None else environ
    raw = env.pop(SASE_COMMIT_EXPECTATION_ENV, None)
    request = _decode_commit_expectation_request(raw)
    if raw and request is None:
        _logger.warning("ignoring malformed %s launch request", raw)
    return request


def _stamp_from_request(request: CommitExpectationRequest) -> dict[str, Any]:
    return _new_commit_expectation(
        request.source,
        mode=request.mode,
        assignment_id=request.assignment_id,
        inherited_from=request.inherited_from,
    )


def apply_launch_commit_expectation(
    agent_meta: dict[str, Any],
    *,
    request: CommitExpectationRequest | None,
    agent_session_role: object,
    host_composed_predecessor_meta: Mapping[str, Any] | None = None,
) -> None:
    """Stamp a runner-launched agent's metadata in place.

    Precedence: a stamp already present (preserved across a runner re-exec)
    stays; a host-composed attach inherits its stamped predecessor's
    assignment; an explicit launch request stamps; a role ``code`` member
    stamps ``role:code``. Anything else stays unstamped.
    """
    if not commit_expectation_policy_enabled():
        return
    if coerce_commit_expectation(agent_meta.get(COMMIT_EXPECTATION_FIELD)):
        return
    if host_composed_predecessor_meta is not None:
        inherited = _inherit_commit_expectation(
            host_composed_predecessor_meta.get(COMMIT_EXPECTATION_FIELD),
            predecessor=_clean_str(host_composed_predecessor_meta.get("name")),
        )
        if inherited is not None:
            agent_meta[COMMIT_EXPECTATION_FIELD] = inherited
            return
    if request is not None:
        agent_meta[COMMIT_EXPECTATION_FIELD] = _stamp_from_request(request)
        return
    if agent_session_role == CODER_AGENT_SESSION_ROLE:
        agent_meta[COMMIT_EXPECTATION_FIELD] = _new_commit_expectation(SOURCE_ROLE_CODE)


def apply_followup_commit_expectation(
    followup_meta: dict[str, Any],
    base_meta: Mapping[str, Any],
    *,
    agent_session_role: object,
    predecessor: str | None,
    request: CommitExpectationRequest | None = None,
) -> None:
    """Stamp an in-process follow-up's metadata in place.

    In-process follow-ups always continue the predecessor's assignment, so a
    stamped predecessor wins; otherwise a host *request* (an approved tale's
    ``expect_commit: false`` opt-out) stamps, and a role ``code`` follow-up
    (the accepted-plan coder) starts a new ``role:code`` assignment.
    """
    if not commit_expectation_policy_enabled():
        return
    inherited = _inherit_commit_expectation(
        base_meta.get(COMMIT_EXPECTATION_FIELD),
        predecessor=predecessor,
    )
    if inherited is not None:
        followup_meta[COMMIT_EXPECTATION_FIELD] = inherited
        return
    if request is not None:
        followup_meta[COMMIT_EXPECTATION_FIELD] = _stamp_from_request(request)
        return
    if agent_session_role == CODER_AGENT_SESSION_ROLE:
        followup_meta[COMMIT_EXPECTATION_FIELD] = _new_commit_expectation(
            SOURCE_ROLE_CODE
        )


def preserved_commit_expectation(existing_meta: Mapping[str, Any]) -> dict[str, Any]:
    """Return the stamp a runner re-exec must keep, keyed for metadata merge."""
    if not commit_expectation_policy_enabled():
        return {}
    stamp = coerce_commit_expectation(existing_meta.get(COMMIT_EXPECTATION_FIELD))
    return {COMMIT_EXPECTATION_FIELD: stamp} if stamp is not None else {}


def relaunch_commit_expectation_env(meta: Mapping[str, Any]) -> dict[str, str]:
    """Return the launch request a relaunch of a stamped agent carries.

    A relaunch (``sase agent restart``, including a phase relaunched by its
    bead-ID name) is a new attempt: it keeps the source and mode but starts a
    new assignment, so nothing from the old run can satisfy it.
    """
    stamp = coerce_commit_expectation(meta.get(COMMIT_EXPECTATION_FIELD))
    if stamp is None:
        return {}
    return commit_expectation_launch_env(stamp["source"], mode=stamp["mode"])


def continuation_commit_expectation_env(
    meta: Mapping[str, Any],
    *,
    predecessor: str | None,
) -> dict[str, str]:
    """Return the launch request a spawn-on-retry child carries.

    The child continues the failing agent's assignment, so commits from
    earlier turns of the same assignment still count.
    """
    stamp = coerce_commit_expectation(meta.get(COMMIT_EXPECTATION_FIELD))
    if stamp is None:
        return {}
    return commit_expectation_launch_env(
        stamp["source"],
        mode=stamp["mode"],
        assignment_id=stamp["assignment_id"],
        inherited_from=_clean_str(predecessor) or stamp["inherited_from"],
    )


def _read_meta(artifacts_dir: Path) -> dict[str, Any]:
    try:
        data = json.loads((artifacts_dir / "agent_meta.json").read_text("utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def archive_and_clear_no_commit_reason(
    artifacts_dir: str | Path,
    archive_dir: str | Path,
) -> bool:
    """Move a failed attempt's ``NO_COMMIT_REASON`` into its attempt archive.

    Runs only for stamped agents with the flag on. The value is written to
    ``<archive_dir>/no_commit_reason.json`` before it is removed from the live
    output variables, so a crash between the two steps never loses it.
    Returns whether a value was archived. Never raises.
    """
    try:
        if not commit_expectation_policy_enabled():
            return False
        root = Path(artifacts_dir)
        meta = _read_meta(root)
        if coerce_commit_expectation(meta.get(COMMIT_EXPECTATION_FIELD)) is None:
            return False
        variables = meta.get(_OUTPUT_VARIABLES_FIELD)
        if (
            not isinstance(variables, dict)
            or NO_COMMIT_REASON_VARIABLE not in variables
        ):
            return False
        archive_path = Path(archive_dir) / NO_COMMIT_REASON_ARCHIVE_FILENAME
        archive_path.write_text(
            json.dumps(
                {NO_COMMIT_REASON_VARIABLE: variables[NO_COMMIT_REASON_VARIABLE]},
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

        from sase.core.agent_meta_update import update_agent_meta_locked

        def _clear(live: dict[str, Any]) -> None:
            live_variables = live.get(_OUTPUT_VARIABLES_FIELD)
            if not isinstance(live_variables, dict):
                return
            remaining = {
                key: value
                for key, value in live_variables.items()
                if key != NO_COMMIT_REASON_VARIABLE
            }
            if remaining:
                live[_OUTPUT_VARIABLES_FIELD] = remaining
            else:
                live.pop(_OUTPUT_VARIABLES_FIELD, None)

        update_agent_meta_locked(root, _clear)
        return True
    except Exception:
        _logger.warning(
            "Failed to archive NO_COMMIT_REASON for retry in %s",
            artifacts_dir,
            exc_info=True,
        )
        return False


__all__ = [
    "CODER_AGENT_SESSION_ROLE",
    "COMMIT_EXPECTATION_FIELD",
    "COMMIT_EXPECTATION_REQUEST_FIELD",
    "CommitExpectationRequest",
    "MODE_OPTIONAL",
    "MODE_REQUIRED",
    "NO_COMMIT_REASON_ARCHIVE_FILENAME",
    "NO_COMMIT_REASON_VARIABLE",
    "SASE_COMMIT_EXPECTATION_ENV",
    "SOURCE_ROLE_CODE",
    "SOURCE_WORK_PHASE_BEAD",
    "SOURCE_WORK_TASK_BEAD",
    "apply_followup_commit_expectation",
    "apply_launch_commit_expectation",
    "archive_and_clear_no_commit_reason",
    "coerce_commit_expectation",
    "commit_expectation_launch_env",
    "commit_expectation_policy_enabled",
    "consume_commit_expectation_request",
    "continuation_commit_expectation_env",
    "preserved_commit_expectation",
    "recorded_commit_expectation_env",
    "recorded_commit_expectation_request",
    "relaunch_commit_expectation_env",
]
