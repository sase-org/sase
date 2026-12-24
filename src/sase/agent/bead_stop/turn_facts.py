"""Read one exact turn's own markers.

Everything here comes from the turn's artifacts directory, the project's
workspace claims and the process table. The artifact index only says which
directories to read, because its rows can lag behind the files.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.agent.bead_stop.report import AgentState
from sase.agent.bead_stop.saved_work import ClaimKey, SavedWork, read_saved_work
from sase.agent.bead_stop.stop_intent import StopIntent, read_stop_intent

if TYPE_CHECKING:
    from sase.running_field import WorkspaceClaim

#: How long a runner may take to record its PID, or any metadata at all.
_BOOT_GRACE_SECONDS = 600.0

#: Where a monitor says that a canceled bead kept its follow-up from starting.
MONITOR_CANCELED_FIELD = "monitor_followup_canceled_reason"

_END_REASON_FIELDS: tuple[str, ...] = (
    "stop_reason",
    "gate_followup_canceled_reason",
    MONITOR_CANCELED_FIELD,
    "monitor_termination_reason",
)
_HIJACKED_OUTCOME = "hijacked"

#: Why an epic launch is not interrupted. Half an epic is worse than a whole one.
CREATING_AN_EPIC = "SASE is creating an epic for it"

_REREAD_DELAY_SECONDS = 0.05


class TurnUnreadableError(Exception):
    """A marker exists but cannot be read, so the turn cannot be judged."""


@dataclass(frozen=True, slots=True)
class TurnIdentity:
    """Which turn occupied this directory, so that no other one is acted on."""

    artifacts_dir: str
    project: str
    timestamp: str
    pid: int | None
    process_identity: str | None
    claim: ClaimKey | None

    gate_id: str | None = None
    monitor_id: str | None = None

    def still_holds(self, now: TurnIdentity) -> bool:
        """Return whether *now*, read later, is this same turn.

        A turn that ends gives its claim back, so losing the claim is no change
        of occupant. Any other difference is.
        """
        return now == self or now == replace(self, claim=None)


@dataclass(frozen=True, slots=True)
class TurnFacts:
    """One turn as its markers describe it right now."""

    identity: TurnIdentity
    name: str
    state: AgentState
    settled: bool
    """The turn is over. It may still have something to clean up."""

    alive: bool
    """The recorded process is running, checked by its identity."""

    hijacked: bool
    may_finish: str | None = None
    """Why this gate or monitor is left to finish, although the cancel covers
    it: somebody else already carries out what cannot be taken back."""

    cleanup: str | None = None
    """What a turn that is over still has to finish."""

    end_reason: str | None = None
    finishing: bool = False
    """The runner recorded that it finishes the turn, so nobody may stop it."""

    stop: StopIntent | None = None
    """The stop that already went out to this very process, if one did."""

    retained_workspace: int | None = None
    saved_work: SavedWork | None = field(default=None, repr=False)
    """What a stop saved of the turn's unfinished work so far."""

    meta: Mapping[str, Any] = field(default_factory=dict, repr=False)
    done: Mapping[str, Any] | None = field(default=None, repr=False)

    @property
    def clan(self) -> tuple[str, str] | None:
        """Return the clan and generation. A clan name alone is reused."""
        name = _clean(self.meta.get("agent_clan"))
        generation = _clean(self.meta.get("agent_clan_generation"))
        return (name, generation) if name and generation else None

    @property
    def stopping(self) -> bool:
        """Return whether the turn was told to stop and that is not done yet."""
        return self.stop is not None and not self.stop.confirmed

    @property
    def names_a_bead(self) -> bool:
        """Return whether the turn itself says which bead it works for."""
        return bool(_clean(self.meta.get("launch_bead_id")) or self._assigned_bead)

    @property
    def _assigned_bead(self) -> str | None:
        return _clean(self.meta.get("bead_id")) or _clean(
            self.meta.get("phase_bead_id")
        )

    def bead_facts(self) -> dict[str, Any]:
        """Return which bead the turn works for, as the core cancel rule asks."""
        return {
            "launch_bead_id": _clean(self.meta.get("launch_bead_id")),
            "launch_bead_close_event": _clean(self.meta.get("launch_bead_close_event")),
            "bead_id": self._assigned_bead,
            "epic_bead_id": _clean(self.meta.get("epic_bead_id")),
            "agent_clan": _clean(self.meta.get("agent_clan")),
            "agent_clan_generation": _clean(self.meta.get("agent_clan_generation")),
        }

    def for_core(self) -> dict[str, Any]:
        """Return the agent facts that the core cancel rule judges."""
        turn_phase, finalizer_phase = self._phases()
        return {
            "key": self.identity.artifacts_dir,
            **self.bead_facts(),
            "hijacked": self.hijacked,
            "settled": self.settled,
            "turn_phase": turn_phase,
            "finalizer_phase": finalizer_phase,
        }

    def _phases(self) -> tuple[str | None, str | None]:
        """Return the phases of the turn and its finalizers for the core rule.

        The phases in the metadata are breadcrumbs that can get lost. What the
        runner and a stop recorded under their common lock goes before them.
        """
        if self.finishing:
            return "finalizing", None
        if self.stopping:
            # On its way out the runner also passes through "finalizing".
            return None, None
        finalizer = self.meta.get("finalizer_status")
        return _clean(self.meta.get("lifecycle_phase")), (
            _clean(finalizer.get("phase")) if isinstance(finalizer, Mapping) else None
        )


class ProjectMarkers:
    """What one project records about its turns outside their directories."""

    def __init__(self, project: str) -> None:
        """Read the claims and hijacks. Raise ``OSError`` if the claims are unreadable."""
        from sase.agent.hijack.custody import ACTIVE_CUSTODY_STATES
        from sase.agent.hijack.ledger import list_active_records
        from sase.core.agent_launch_claims import list_workspace_claims_from_content
        from sase.workflows.utils import get_project_file_path

        self.project = project
        self.project_file = project_file = get_project_file_path(project)
        try:
            content = Path(project_file).read_text(encoding="utf-8")
        except FileNotFoundError:
            content = ""
        self.claims: tuple[WorkspaceClaim, ...] = tuple(
            list_workspace_claims_from_content(content)
        )
        self._hijacked_dirs: set[str] = set()
        self._hijacked_sessions: set[str] = set()
        for record in list_active_records():
            if record.get("state") not in ACTIVE_CUSTODY_STATES:
                continue
            self._hijacked_dirs.add(str(record.get("artifacts_dir") or ""))
            session = _clean(record.get("session"))
            if session and record.get("project_file") == project_file:
                self._hijacked_sessions.add(session)

    def claim_of(self, timestamp: str, pid: int | None) -> WorkspaceClaim | None:
        """Return the claim of the turn at *timestamp* that *pid* runs.

        A turn that its predecessor's process carries on keeps the claim, which
        still has the predecessor's timestamp.
        """
        by_pid = None
        for claim in self.claims:
            if claim.artifacts_timestamp == timestamp:
                return claim
            if pid is not None and claim.pid == pid:
                by_pid = claim
        return by_pid

    def claim_named(self, key: ClaimKey) -> WorkspaceClaim | None:
        """Return the claim that is exactly *key*, if it still exists."""
        return next((claim for claim in self.claims if _claim_key(claim) == key), None)

    def is_hijacked(self, artifacts_dir: str, meta: Mapping[str, Any]) -> bool:
        """Return whether a person took this turn, or its session, over."""
        from sase.agent.user_kill import has_hijack_intent

        session = _clean(meta.get("agent_session")) or _clean(meta.get("name"))
        return (
            artifacts_dir in self._hijacked_dirs
            or session in self._hijacked_sessions
            or has_hijack_intent(artifacts_dir)
        )


def read_turn(artifacts_dir: str | Path, markers: ProjectMarkers) -> TurnFacts | None:
    """Return the turn in *artifacts_dir*, or ``None`` before it wrote metadata."""
    from sase.agent.names import is_process_alive
    from sase.turns.finish_boundary import is_finishing

    directory = Path(artifacts_dir)
    meta = _read_marker(directory / "agent_meta.json")
    if meta is None:
        return None
    done = _read_marker(directory / "done.json")
    waiting = _read_marker(directory / "waiting.json")
    running = _read_marker(directory / "running.json") or {}
    member = _read_member(markers.project, str(directory), meta)
    pid = _pid(meta.get("pid")) or _pid(running.get("pid"))
    if member is not None and member.gate_id is not None:
        # A gate has no process. The recorded one belongs to whoever decides it.
        pid = None
    process_identity = _clean(meta.get("process_identity")) or _clean(
        running.get("process_identity")
    )
    if process_identity is None and member is not None and member.monitor_id:
        # A monitor's process is its supervisor, recorded under its own name.
        process_identity = _clean(meta.get("monitor_supervisor_identity"))
    # ``stopped_at`` is left out: it says that the turn ended, not that its
    # process did.
    alive = pid is not None and is_process_alive(
        {"pid": pid, "process_identity": process_identity}, directory
    )
    claim = markers.claim_of(directory.name, pid if alive else None)
    saved_work = read_saved_work(directory)
    if claim is None and saved_work is not None:
        # The process that tied the turn to an earlier turn's claim is gone.
        claim = markers.claim_named(saved_work.claim)
    if member is not None:
        state, settled = member.state, member.settled
    else:
        settled = (
            done is not None
            or (bool(meta.get("stopped_at")) and not alive)
            or (
                not alive
                and waiting is None
                and not (pid is None and _is_booting(directory))
            )
        )
        state = _agent_state(meta, waiting, alive=alive)
    turn = TurnFacts(
        identity=TurnIdentity(
            artifacts_dir=str(directory),
            project=markers.project,
            timestamp=directory.name,
            pid=pid,
            process_identity=process_identity,
            claim=None if claim is None else _claim_key(claim),
            gate_id=member.gate_id if member else None,
            monitor_id=member.monitor_id if member else None,
        ),
        name=_clean(meta.get("name")) or directory.name,
        state=state,
        settled=settled,
        alive=alive,
        hijacked=(done or {}).get("outcome") == _HIJACKED_OUTCOME
        or markers.is_hijacked(str(directory), meta),
        may_finish=None if member is None else member.may_finish,
        finishing=member is None and is_finishing(directory, pid, process_identity),
        stop=(
            read_stop_intent(directory, pid, process_identity)
            if member is None
            else None
        ),
        saved_work=saved_work,
        meta=meta,
        done=done,
    )
    return _with_cleanup(turn, claim, markers.project_file) if settled else turn


def is_booting_dir(artifacts_dir: str | Path) -> bool:
    """Return whether a turn without metadata may still be about to write it."""
    directory = Path(artifacts_dir)
    return not (directory / "done.json").exists() and _is_booting(directory)


def hand_over_shared_processes(turns: Iterable[TurnFacts]) -> list[TurnFacts]:
    """Leave each process to the last turn it runs.

    A runner can carry its session on in the same process, so the turns before
    the last one look alive. They are over, and the claim belongs to the last.
    """
    listed = list(turns)
    last: dict[tuple[int | None, str | None], str] = {}
    for turn in listed:
        if turn.alive and not turn.settled:
            process = (turn.identity.pid, turn.identity.process_identity)
            last[process] = max(last.get(process, ""), turn.identity.timestamp)
    result = []
    for turn in listed:
        process = (turn.identity.pid, turn.identity.process_identity)
        if turn.alive and turn.identity.timestamp < last.get(process, ""):
            turn = replace(
                turn,
                identity=replace(turn.identity, claim=None),
                state="ended",
                settled=True,
                alive=False,
                cleanup=None,
                end_reason="a later turn carries it on",
                retained_workspace=None,
            )
        result.append(turn)
    return result


def _clean(value: object) -> str | None:
    """Return *value* as non-blank text, or ``None``."""
    return value.strip() if isinstance(value, str) and value.strip() else None


@dataclass(frozen=True, slots=True)
class _Member:
    """A gate or monitor, which has no provider process of its own."""

    state: AgentState
    settled: bool
    gate_id: str | None = None
    monitor_id: str | None = None
    may_finish: str | None = None


def _read_member(
    project: str, artifacts_dir: str, meta: Mapping[str, Any]
) -> _Member | None:
    from sase.gate_turn.lifecycle import answer_may_run
    from sase.gate_turn.store import read_gate_turn_marker
    from sase.monitor.marker_files import read_monitor_marker_files
    from sase.plan_chain import agent_session_role_value

    # Old rows claim a role without the durable ID of a real member. Reading
    # them returns nothing, and they count as ordinary turns.
    role = agent_session_role_value(meta)
    if role == "gate":
        gate = read_gate_turn_marker(project, artifacts_dir)
        if gate is not None:
            answered = gate.bundle_path is not None and answer_may_run(
                Path(gate.bundle_path)
            )
            return _Member(
                state="gate",
                settled=gate.is_terminal,
                gate_id=gate.gate_id,
                may_finish="its gate was already answered" if answered else None,
            )
    if role == "monitor":
        monitor = read_monitor_marker_files(project, artifacts_dir)
        if monitor is not None:
            state, may_finish = _monitor_state(meta)
            return _Member(
                state=state,
                settled=monitor.is_terminal,
                monitor_id=monitor.monitor_id,
                may_finish=may_finish,
            )
    return None


def _monitor_state(meta: Mapping[str, Any]) -> tuple[AgentState, str | None]:
    """Return a monitor's state, and why it may finish if it may."""
    from sase.bead.epic_launch import is_epic_launch_execution
    from sase.monitor.presentation import HOST_COMPLETION_FINALIZING_STATUS

    if is_epic_launch_execution(meta.get("monitor_execution_argv")):
        return "epic_launch", CREATING_AN_EPIC
    if meta.get("monitor_host_completion_status") == HOST_COMPLETION_FINALIZING_STATUS:
        return "finishing", "SASE is already committing its work"
    return "monitor", None


def _agent_state(
    meta: Mapping[str, Any], waiting: Mapping[str, Any] | None, *, alive: bool
) -> AgentState:
    if waiting is not None:
        return "queued" if waiting.get("slot_requested_at") else "waiting"
    if not alive or not (meta.get("run_started_at") or meta.get("wait_completed_at")):
        return "starting"
    return "working"


def _with_cleanup(
    turn: TurnFacts, claim: WorkspaceClaim | None, project_file: str
) -> TurnFacts:
    """Say how a turn ended, and what it still has to clean up."""
    from sase.turns._workspace_retention.pending import (
        pending_retention_matches_owner,
        read_pending_retention,
    )
    from sase.turns.stop_hold import claim_owner, read_stop_hold
    from sase.workspace_provider.retention_record import (
        read_workspace_retention_record,
    )

    ended = replace(turn, state="ended", end_reason=_end_reason(turn))
    if turn.alive:
        return replace(ended, state="cleanup", cleanup="its process has not exited yet")
    if turn.stopping and not turn.hijacked:
        return replace(
            ended, state="cleanup", cleanup="nobody confirmed yet that it stopped"
        )
    if claim is None:
        return ended
    cleanup = f"it still holds workspace {claim.workspace_num}"
    owner = claim_owner(project_file, claim)
    if owner is None:
        return replace(ended, state="cleanup", cleanup=cleanup)
    hold = read_stop_hold(owner)
    if (
        hold is not None
        and hold.turn_dir != turn.identity.artifacts_dir
        and Path(hold.turn_dir).is_dir()
    ):
        # A later turn of the same process has this claim, and finishes it.
        return ended
    record = read_workspace_retention_record(owner.artifacts_dir)
    kept = record is not None and record.unresolved
    # A later look at a workspace that was kept on purpose can leave a pending
    # fact behind. Only a stop's own hold still has to be finished then.
    if (hold is not None or not kept) and pending_retention_matches_owner(
        read_pending_retention(owner.artifacts_dir), owner
    ):
        cleanup = "saving its work was interrupted"
    elif claim.pinned or kept:
        return replace(ended, retained_workspace=claim.workspace_num)
    return replace(ended, state="cleanup", cleanup=cleanup)


def _end_reason(turn: TurnFacts) -> str | None:
    """Return why the turn ended, where its markers say so."""
    fields = _END_REASON_FIELDS
    if turn.identity.gate_id:
        fields = (*fields, "reason")
    if not _was_monitor_stopped(turn.meta):
        # A stop records this first, and the command can still end by itself.
        fields = tuple(name for name in fields if name != MONITOR_CANCELED_FIELD)
    for marker in (turn.done or {}, turn.meta):
        for name in fields:
            reason = _clean(marker.get(name))
            if reason:
                return reason
    if turn.stop is not None and (turn.done or {}).get("outcome") in (None, "killed"):
        return turn.stop.reason
    member = turn.identity.gate_id or turn.identity.monitor_id
    if turn.done is None and not member and not turn.meta.get("stopped_at"):
        return "its process is gone"
    return None


def _was_monitor_stopped(meta: Mapping[str, Any]) -> bool:
    """Return whether a monitor, or the agent it was to start, was held back."""
    return (
        meta.get("monitor_state") == "stopped"
        or meta.get("monitor_followup_outcome") == "suppressed"
    )


def _claim_key(claim: WorkspaceClaim) -> tuple[int, str, str, int, str]:
    return (
        claim.workspace_num,
        claim.workflow,
        claim.cl_name or "",
        claim.pid,
        claim.artifacts_timestamp or "",
    )


def _is_booting(directory: Path) -> bool:
    try:
        modified = directory.stat().st_mtime
    except OSError:
        return False
    return time.time() - modified < _BOOT_GRACE_SECONDS


def _read_marker(path: Path) -> dict[str, Any] | None:
    """Return *path*'s object, or ``None`` when there is no such file.

    A marker that is being rewritten in place reads as broken for a moment, so
    a failure is tried once more.
    """
    for attempt in (1, 2):
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            if attempt == 1:
                time.sleep(_REREAD_DELAY_SECONDS)
                continue
            raise TurnUnreadableError(f"{path} could not be read: {exc}") from exc
        if isinstance(loaded, dict):
            return loaded
        raise TurnUnreadableError(f"{path} is not a JSON object")
    raise AssertionError("unreachable")


def _pid(value: object) -> int | None:
    return (
        value
        if isinstance(value, int) and not isinstance(value, bool) and value > 1
        else None
    )


__all__ = [
    "CREATING_AN_EPIC",
    "MONITOR_CANCELED_FIELD",
    "ProjectMarkers",
    "TurnFacts",
    "TurnIdentity",
    "TurnUnreadableError",
    "hand_over_shared_processes",
    "is_booting_dir",
    "read_turn",
]
