"""Gate-owned processes are immune to kills that do not target their gate.

A gate turn's decision run, the option command it executes, and a follow-up it
launched belong to the gate, not to whichever agent row a kill started from.
Every kill path goes through :func:`sase.agent.user_kill.request_user_kill` or
:func:`sase.agent.user_kill.terminate_agent_processes`, and both consult
:class:`GateKillGuard` before signalling anything.

A live process is gate-owned when any of these holds:

* its start environment carries ``SASE_GATE_RUN_ID=<gate_id>``
  (:data:`sase.env_contracts.SASE_GATE_RUN_ID_ENV`), which SASE sets on every
  decision-run proc and turn-backed option command it spawns;
* it is the live holder of an ``ace-gate`` RUNNING claim that is not the
  gate's recorded creator pid;
* it is a live gate's recorded decision run: ``gate_decision_pid`` whose
  ``gate_decision_identity`` still verifies.

Ownership is inherited down the ``ppid`` tree, which covers an option
command's children and a follow-up still parented to its decision run, but it
stops at a separately launched agent (a process whose launch scratch key
differs from its parent's). That keeps the follow-up's own explicit kill
working while the kill of the gate's creator can never reach it.

The guard does not apply to a kill whose target is the owning gate itself:
when the target artifacts dir is that gate's member, its processes are fair
game, which is how ``sase agent kill <session>--gate`` stops a live decision.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from sase.agent.process_tree import (
    ProcessEnvironCache,
    ProcessRow,
    descendants_of,
    read_process_row,
)

GATE_PROTECTED_STATUS = "gate_protected"

GateHoldersFn = Callable[[], Mapping[int, str]]

_LIVE_GATE_STATES = frozenset({"pending", "settling"})


class GateKillGuard:
    """Gate ownership for one kill, computed against one process table.

    *target_gate_id* names the gate the kill explicitly targets (its member
    artifacts dir); processes owned by that gate are not protected.
    *holders* maps recorded decision-run pids to their gate id. With
    ``table=None`` each pid's ancestry is read on demand, which keeps a
    single-pid check cheap on a host with many processes.
    """

    def __init__(
        self,
        table: Mapping[int, ProcessRow] | None,
        *,
        holders: Mapping[int, str],
        target_gate_id: str | None,
        environ: ProcessEnvironCache | None = None,
    ) -> None:
        self._table = table
        self.holders: Mapping[int, str] = dict(holders)
        self.target_gate_id = target_gate_id
        self._environ = environ or ProcessEnvironCache()
        self._owner: dict[int, str | None] = {}

    def owner(self, pid: int) -> str | None:
        """Return the gate id that owns *pid*, or ``None``."""
        chain: list[int] = []
        current = pid
        owner: str | None = None
        while True:
            if current in self._owner:
                owner = self._owner[current]
                break
            if current <= 1 or current in chain:
                break
            chain.append(current)
            direct = self._direct_owner(current)
            if direct is not None:
                owner = direct
                break
            row = self._row(current)
            if row is None or self._is_separate_launch(current, row.ppid):
                break
            current = row.ppid
        for member in chain:
            self._owner[member] = owner
        return owner

    def protects(self, pid: int) -> bool:
        """Whether a kill that targets something else must not signal *pid*."""
        owner = self.owner(pid)
        return owner is not None and owner != self.target_gate_id

    def protected_pids(self) -> frozenset[int]:
        """Every gate-owned pid in the table that this kill must not signal."""
        protected = {pid for pid in self._table or () if self.protects(pid)}
        protected.update(
            pid
            for pid, gate_id in self.holders.items()
            if gate_id != self.target_gate_id
        )
        return frozenset(protected)

    def separate_launches_below(self, root_pid: int) -> frozenset[int]:
        """Return separately launched agents other than *root_pid*.

        An explicit gate kill stops the decision run and its option command,
        never a follow-up agent the decision run launched: that agent is only
        stopped by selecting its own row.
        """
        if not self._table:
            return frozenset()
        return frozenset(
            pid
            for pid in descendants_of([root_pid], self._table)
            if self._is_separate_launch(pid, self._table[pid].ppid)
        )

    def _row(self, pid: int) -> ProcessRow | None:
        if self._table is None:
            return read_process_row(pid)
        return self._table.get(pid)

    def _direct_owner(self, pid: int) -> str | None:
        holder = self.holders.get(pid)
        if holder is not None:
            return holder
        return self._environ.facts(pid).gate_run_id

    def _is_separate_launch(self, pid: int, ppid: int) -> bool:
        key = self._environ.facts(pid).launch_scratch_key
        if not key:
            return False
        return key != self._environ.facts(ppid).launch_scratch_key


def load_gate_kill_guard(
    table: Mapping[int, ProcessRow] | None,
    *,
    artifacts_dir: str | Path | None,
    holders_fn: GateHoldersFn | None = None,
    environ: ProcessEnvironCache | None = None,
) -> GateKillGuard:
    """Build the guard for a kill whose target is *artifacts_dir*."""
    try:
        holders = (
            holders_fn()
            if holders_fn is not None
            else _load_gate_decision_holders(table)
        )
    except Exception:
        holders = {}
    return GateKillGuard(
        table,
        holders=holders,
        target_gate_id=gate_member_gate_id(artifacts_dir),
        environ=environ,
    )


def gate_member_gate_id(artifacts_dir: str | Path | None) -> str | None:
    """Return the gate id when *artifacts_dir* is a gate-turn member."""
    meta = _read_meta(artifacts_dir)
    if meta is None or not _is_gate_member(meta):
        return None
    gate_id = meta.get("gate_id")
    return gate_id if isinstance(gate_id, str) and gate_id else None


def _load_gate_decision_holders(
    table: Mapping[int, ProcessRow] | None = None,
) -> dict[int, str]:
    """Map every live recorded gate decision-run pid to its gate id.

    Reads each project's ``ace-gate`` RUNNING claims and the claimed gate
    member's meta for legacy claims. Current decisions also have one PID-keyed
    home record, so a release-policy gate is found without a RUNNING claim.
    PID records are checked only for processes in this snapshot and every hit
    is revalidated against its member and boot-aware identity.
    """
    from sase.core.agent_artifact_paths import ACE_RUN_WORKFLOW_DIR
    from sase.gate_turn.log import gate_decision_pid_record_path
    from sase.gate_turn.claims import GATE_WORKSPACE_CLAIM_WORKFLOW
    from sase.running_field import get_claimed_workspaces

    if table is None:
        from sase.agent.process_tree import read_process_table

        table = read_process_table()

    holders: dict[int, str] = {}
    record_dir = gate_decision_pid_record_path(0).parent
    try:
        record_paths = list(record_dir.glob("*.json"))
    except OSError:
        record_paths = []
    for record_path in record_paths:
        try:
            pid = int(record_path.stem)
        except ValueError:
            continue
        if pid not in table:
            try:
                record_path.unlink(missing_ok=True)
            except OSError:
                pass
            continue
        try:
            with open(record_path, encoding="utf-8") as handle:
                record = json.load(handle)
        except (OSError, ValueError):
            continue
        artifacts_dir = (
            record.get("artifacts_dir") if isinstance(record, dict) else None
        )
        meta = _read_meta(artifacts_dir) if isinstance(artifacts_dir, str) else None
        if (
            meta is not None
            and _is_live_gate_member(meta)
            and _optional_pid(record.get("pid")) == pid
            and record.get("gate_id") == meta.get("gate_id")
            and record.get("identity") == meta.get("gate_decision_identity")
            and live_gate_decision_pid(meta) == pid
        ):
            holders[pid] = str(meta["gate_id"])
        else:
            try:
                record_path.unlink(missing_ok=True)
            except OSError:
                pass

    from sase.core.agent_artifact_paths import resolve_agent_artifact_timestamp_path

    for project_name, project_file in _project_files():
        try:
            claims = get_claimed_workspaces(project_file)
        except Exception:
            continue
        for claim in claims:
            if claim.workflow != GATE_WORKSPACE_CLAIM_WORKFLOW:
                continue
            if not claim.artifacts_timestamp:
                continue
            try:
                artifacts_dir = resolve_agent_artifact_timestamp_path(
                    project_name, ACE_RUN_WORKFLOW_DIR, claim.artifacts_timestamp
                )
            except Exception:
                continue
            meta = _read_meta(artifacts_dir)
            if meta is None or not _is_live_gate_member(meta):
                continue
            gate_id = str(meta["gate_id"])
            for pid in _recorded_decision_pids(meta, claim_pid=claim.pid):
                holders[pid] = gate_id
    return holders


def live_gate_decision_pid(meta: Mapping[str, Any]) -> int | None:
    """Return the live decision-run pid recorded on a gate member's meta."""
    pid = _optional_pid(meta.get("gate_decision_pid"))
    if pid is None:
        return None
    if not _identity_verifies(pid, meta.get("gate_decision_identity")):
        return None
    return pid


def environ_gate_run_id(pid: int) -> str | None:
    """Return the gate-run marker *pid* was started with, if any."""
    return ProcessEnvironCache().facts(pid).gate_run_id


def _recorded_decision_pids(meta: Mapping[str, Any], *, claim_pid: int) -> list[int]:
    pids: list[int] = []
    decision_pid = live_gate_decision_pid(meta)
    if decision_pid is not None:
        pids.append(decision_pid)
    if _claim_is_held_by_decision(meta, claim_pid) and _pid_is_live(claim_pid):
        pids.append(claim_pid)
    return pids


def _claim_is_held_by_decision(meta: Mapping[str, Any], claim_pid: int) -> bool:
    """A pending gate's claim pid is its creator; anything else is the holder."""
    creator_pid = _optional_pid(meta.get("gate_creator_claim_pid"))
    if creator_pid is not None:
        return claim_pid != creator_pid
    return claim_pid == _optional_pid(meta.get("gate_claim_holder_pid"))


def _is_gate_member(meta: Mapping[str, Any]) -> bool:
    from sase.plan_chain import agent_session_role_value

    gate_id = meta.get("gate_id")
    return (
        agent_session_role_value(meta) == "gate"
        and isinstance(gate_id, str)
        and bool(gate_id)
    )


def _is_live_gate_member(meta: Mapping[str, Any]) -> bool:
    return _is_gate_member(meta) and meta.get("gate_state") in _LIVE_GATE_STATES


def _identity_verifies(pid: int, recorded: object) -> bool:
    """Strict check: the recorded identity exists and still names *pid*."""
    if not isinstance(recorded, str) or ":" not in recorded:
        return False
    from sase.core.process_identity import process_identity_token

    return process_identity_token(pid) == recorded


def _pid_is_live(pid: int) -> bool:
    from sase.agent.process_tree import process_is_running

    return process_is_running(pid)


def _optional_pid(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value > 1 else None


def _read_meta(artifacts_dir: str | Path | None) -> dict[str, Any] | None:
    if artifacts_dir is None:
        return None
    try:
        with open(Path(artifacts_dir) / "agent_meta.json", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _project_files() -> list[tuple[str, str]]:
    from sase.ace.patch.project_spec_path import preferred_project_spec_path
    from sase.core.paths import sase_projects_dir

    projects_dir = sase_projects_dir()
    try:
        entries = list(projects_dir.iterdir())
    except OSError:
        return []
    files: list[tuple[str, str]] = []
    for project_dir in entries:
        if not project_dir.is_dir():
            continue
        spec_path = preferred_project_spec_path(str(project_dir), project_dir.name)
        if Path(spec_path).exists():
            files.append((project_dir.name, spec_path))
    return files


__all__ = [
    "GATE_PROTECTED_STATUS",
    "GateHoldersFn",
    "GateKillGuard",
    "environ_gate_run_id",
    "gate_member_gate_id",
    "live_gate_decision_pid",
    "load_gate_kill_guard",
]
