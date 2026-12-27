"""Epic re-arm fact collection, evaluation, and the execution-time guard.

A reboot kills every epic waiter of the old boot. This module reads one
project's epics and their agent slots from disk, builds the input for the
sase-core re-arm reducer (:mod:`sase.core.epic_rearm_facade`), and exposes
the guard that ``sase bead work`` runs before it re-arms an epic. The reducer
owns the eligibility contract; Python only collects facts.

Collection fails closed: an unreadable bead store, work plan, zombie report,
or agent index makes the epic ``epic_unknown``, never ``rearm``.

A restart brings the waiting agents of an epic back one by one. The re-arm is
only the fallback for those that were launched before SASE saved how to start
them again. So the facts include what the restart records say about the epic, and
the reducer leaves the whole epic alone while a restart is busy with it, and for
good once a restart dealt with any of its agents.

A slot is one of the epic's expected agent names (every phase agent, the
land agent, and the legacy land name ``<epic>``), resolved to its artifact
records through the agent owner view. Records whose metadata names a
different epic are not slots of this one.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.agent.bead_cancel import canceled_work
from sase.axe.run_agent_wait_ready import wait_is_withdrawn
from sase.bead.recovery_submit import RecoveryGuardError
from sase.core import process_identity
from sase.core.epic_rearm_facade import (
    EPIC_REARM_ACTION_REARM,
    EPIC_REARM_WIRE_SCHEMA_VERSION,
    EpicRearmReport,
    EpicRearmVerdict,
    evaluate_epic_rearm,
)

if TYPE_CHECKING:
    from sase.bead.cli_work_cleanup_targets import OwnerRecordLookup
    from sase.reboot.claims import RestartClaims

SLOT_ROLE_PHASE = "phase"
SLOT_ROLE_LAND = "land"
SLOT_ROLE_OTHER = "other"

_EPIC_TRIBE = "epic"
_STATUS_UNKNOWN = "unknown"
_STATUS_MISSING = "missing"
_ZOMBIE_STATE = "zombie"
_UNCOLLECTED_STATUSES = frozenset({"closed", _STATUS_UNKNOWN, _STATUS_MISSING})
_START_FIELDS = ("booted_at", "run_started_at", "launch_submitted_at")


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def epic_slot_identity(meta: object) -> tuple[str, str] | None:
    """Return ``(epic_id, role)`` for an epic clan member's metadata.

    The epic ID comes from ``epic_bead_id``, else from ``agent_clan`` when
    ``clan_tribe`` is ``epic``. The role is ``land`` for ``<epic>.land`` or
    the legacy ``<epic>``, ``phase`` for ``<epic>.<N>`` (or a name equal to
    ``phase_bead_id``), and ``other`` for any other clan member. Returns ``None`` when *meta* names no epic.
    """
    if not isinstance(meta, Mapping):
        return None
    epic_id = _text(meta.get("epic_bead_id"))
    if not epic_id and _text(meta.get("clan_tribe")) == _EPIC_TRIBE:
        epic_id = _text(meta.get("agent_clan"))
    if not epic_id:
        return None
    name = _text(meta.get("name"))
    if name in {f"{epic_id}.land", epic_id}:
        return epic_id, SLOT_ROLE_LAND
    prefix = f"{epic_id}."
    suffix = name[len(prefix) :] if name.startswith(prefix) else ""
    if suffix.isdecimal() or (name and name == _text(meta.get("phase_bead_id"))):
        return epic_id, SLOT_ROLE_PHASE
    return epic_id, SLOT_ROLE_OTHER


def _read_json(path: Path) -> object | None:
    try:
        with open(path, encoding="utf-8") as stream:
            return json.load(stream)
    except (OSError, json.JSONDecodeError):
        return None


def _pending_wait(artifact_dir: Path) -> bool:
    """Apply the ``wait_marker_scan`` pending rule plus the done check."""
    if not (artifact_dir / "waiting.json").exists():
        return False
    waiting = _read_json(artifact_dir / "waiting.json")
    if isinstance(waiting, Mapping) and wait_is_withdrawn(waiting):
        return False
    if (artifact_dir / "ready.json").exists():
        return False
    return not (artifact_dir / "done.json").exists()


def _is_remote(meta: Mapping[str, Any] | None, done: object) -> bool:
    for source in (meta, done):
        if isinstance(source, Mapping) and (
            _text(source.get("source_machine"))
            or _text(source.get("imported_source_owner"))
        ):
            return True
    return False


def _epoch(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str) or not value.strip():
        return None
    from sase.agent._running_listing_common import parse_iso_datetime

    parsed = parse_iso_datetime(value.strip())
    return parsed.timestamp() if parsed is not None else None


def slot_started_at(meta: Mapping[str, Any]) -> float | None:
    """Return when a slot's runner started, as epoch seconds.

    Reads ``booted_at``, then ``run_started_at``, then
    ``launch_submitted_at``; returns ``None`` when none parses.
    """
    for key in _START_FIELDS:
        started = _epoch(meta.get(key))
        if started is not None:
            return started
    return None


def _liveness(artifact_dir: Path, meta: dict[str, Any], *, pending: bool) -> str:
    """Return ``alive``, ``dead``, or ``unknown`` for one slot's runner."""
    if pending:
        from sase.axe.wait_marker_scan import waiting_runner_liveness

        return waiting_runner_liveness(artifact_dir, meta)
    from sase.agent.names import is_process_alive

    try:
        return "alive" if is_process_alive(meta, artifact_dir) else "dead"
    except Exception:  # noqa: BLE001 - uncertain liveness fails closed.
        return "unknown"


def _path_key(value: object) -> str:
    return str(Path(str(value)).expanduser().resolve(strict=False))


def _slot_facts(
    artifact_dir: Path,
    raw_meta: object,
    *,
    name: str,
    role: str,
    observed: Collection[str],
) -> dict[str, Any]:
    meta = dict(raw_meta) if isinstance(raw_meta, Mapping) else None
    done_path = artifact_dir / "done.json"
    done = done_path.exists()
    pending = meta is not None and _pending_wait(artifact_dir)
    if done:
        liveness = "dead"
    elif meta is None:
        liveness = "unknown"
    else:
        liveness = _liveness(artifact_dir, meta, pending=pending)
    from sase.agent._user_kill_intent import has_user_kill_intent

    return {
        "name": name,
        "artifact_dir": str(artifact_dir),
        "role": role,
        "pending_wait": pending,
        "done": done,
        "remote": _is_remote(meta, _read_json(done_path) if done else None),
        "liveness": liveness,
        "identity_boot_id": process_identity.identity_boot_id(
            (meta or {}).get("process_identity")
        ),
        "stopped": bool((meta or {}).get("stopped_at")),
        "user_kill_intent": has_user_kill_intent(artifact_dir),
        "started_at": slot_started_at(meta) if meta is not None else None,
        "observed_alive_after_cutoff": _path_key(artifact_dir) in observed,
    }


def _epic_slots(
    epic_id: str,
    slot_names: Iterable[str],
    view: OwnerRecordLookup,
    observed: Collection[str],
) -> list[dict[str, Any]]:
    """Return the slot facts for every artifact record under *slot_names*."""
    slots: list[dict[str, Any]] = []
    seen: set[str] = set()
    for name in sorted(set(slot_names)):
        for record in view.records_for_agent_name(name):
            key = _path_key(record.artifact_dir)
            if key in seen:
                continue
            artifact_dir = Path(record.artifact_dir)
            meta = _read_json(artifact_dir / "agent_meta.json")
            identity = epic_slot_identity(meta)
            if identity is not None and identity[0] != epic_id:
                continue
            seen.add(key)
            role = identity[1] if identity is not None else SLOT_ROLE_OTHER
            slots.append(
                _slot_facts(artifact_dir, meta, name=name, role=role, observed=observed)
            )
    return slots


@dataclass
class _SlotReader:
    """Lazily loads the bead store and agent owner view for one collection.

    Each source loads at most once. A failed load raises on every later use,
    so each epic that needs it fails closed on its own.
    """

    project: str
    owner_view: OwnerRecordLookup | None = None
    _beads_dir: Path | None = None
    _failures: dict[str, str] = field(default_factory=dict)

    def _beads(self) -> Path:
        if self._beads_dir is None and "store" not in self._failures:
            from sase.bead.store_locator import canonical_beads_dir_for_project

            self._beads_dir = canonical_beads_dir_for_project(self.project)
            if self._beads_dir is None:
                self._failures["store"] = f"no readable bead store for {self.project!r}"
        if self._beads_dir is None:
            raise RuntimeError(self._failures["store"])
        return self._beads_dir

    def _view(self) -> OwnerRecordLookup:
        if self.owner_view is None and "view" not in self._failures:
            from sase.bead.cli_work_cleanup_targets import load_agent_owner_view

            try:
                self.owner_view = load_agent_owner_view()
            except Exception as exc:  # noqa: BLE001 - recorded, then fail closed.
                self._failures["view"] = f"agent owner view failed: {exc}"
        if self.owner_view is None:
            raise RuntimeError(self._failures["view"])
        return self.owner_view

    def slots(self, epic_id: str, observed: Collection[str]) -> list[dict[str, Any]]:
        """Return *epic_id*'s slot facts; raises when a source is unreadable."""
        from sase.bead.cli_work_plan import expected_agent_names
        from sase.bead.work import build_epic_work_plan_from_beads_dir

        plan = build_epic_work_plan_from_beads_dir(self._beads(), epic_id)
        names = expected_agent_names(plan) | {plan.epic_id}
        return _epic_slots(epic_id, names, self._view(), observed)


def _zombie_states(project: str) -> dict[str, str] | None:
    """Return each plan's zombie state, or ``None`` when collection failed."""
    from sase.bead.zombie import load_zombie_report

    report = load_zombie_report(project)
    if report.collection_failed:
        return None
    return {row.plan_id: row.state for row in report.report.rows}


def _epic_statuses(project: str, epic_ids: list[str]) -> dict[str, str]:
    from sase.bead.store_locator import bead_statuses_for_project

    statuses = bead_statuses_for_project(project, epic_ids)
    if statuses is None:
        return dict.fromkeys(epic_ids, _STATUS_UNKNOWN)
    return {
        epic_id: _text(statuses.get(epic_id)) or _STATUS_MISSING for epic_id in epic_ids
    }


def _add_restart_keys(epic: dict[str, Any], restart: RestartClaims) -> None:
    """Name the agents of *epic* that the restart records know."""
    for slot in epic["slots"]:
        slot["restart_key"] = restart.key(slot["artifact_dir"])
    keys = restart.epic_keys(epic["project_id"], epic["epic_id"])
    keys += [slot["restart_key"] for slot in epic["slots"] if slot["restart_key"]]
    epic["restart_keys"] = list(dict.fromkeys(keys))


def _collect_epic_rearm_facts(
    project: str,
    epic_ids: Iterable[str],
    *,
    current_boot_id: str,
    cutoff: float | None,
    observed_dirs: Collection[str] = (),
    already_rearmed: Collection[str] = (),
    include_zombie: bool,
    guard: bool = False,
    owner_view: OwnerRecordLookup | None = None,
) -> dict[str, Any]:
    """Build the re-arm reducer input for *epic_ids* of *project*.

    *observed_dirs* are artifact dirs a post-cutoff pass saw alive, and
    *already_rearmed* are epic IDs already re-armed in the current boot.
    *include_zombie* reads the project's zombie report once; the guard skips
    it. *owner_view* reuses an already loaded agent owner view.
    """
    wanted = list(dict.fromkeys(_text(epic_id) for epic_id in epic_ids))
    wanted = [epic_id for epic_id in wanted if epic_id]
    statuses = _epic_statuses(project, wanted)
    zombie_states: dict[str, str] | None = {}
    if include_zombie and wanted:
        zombie_states = _zombie_states(project)
    from sase.reboot.claims import RestartClaims

    # Read before the slots, so that an agent that comes back in between is
    # still seen as one that the restart is busy with.
    restart = RestartClaims()
    restarts = restart.history()
    observed = {_path_key(path) for path in observed_dirs}
    rearmed = set(already_rearmed)
    reader = _SlotReader(project, owner_view=owner_view)
    epics: list[dict[str, Any]] = []
    for epic_id in wanted:
        status = statuses[epic_id]
        if status != "closed" and canceled_work(project, epic_id) is not None:
            # Still open under a canceled bead: its waiters must stay down.
            status = "closed"
        zombie_state = None if zombie_states is None else zombie_states.get(epic_id)
        if zombie_states is None and status != "closed":
            status = _STATUS_UNKNOWN
        slots: list[dict[str, Any]] = []
        if status not in _UNCOLLECTED_STATUSES and zombie_state != _ZOMBIE_STATE:
            try:
                slots = reader.slots(epic_id, observed)
            except Exception:  # noqa: BLE001 - unreadable facts fail closed.
                status = _STATUS_UNKNOWN
                slots = []
        epics.append(
            {
                "project_id": project,
                "epic_id": epic_id,
                "epic_status": status,
                "zombie_state": zombie_state,
                "already_rearmed": epic_id in rearmed,
                "slots": slots,
            }
        )
        _add_restart_keys(epics[-1], restart)
    return {
        "schema_version": EPIC_REARM_WIRE_SCHEMA_VERSION,
        "current_boot_id": current_boot_id,
        "cutoff": cutoff,
        "guard": guard,
        "restarts": restarts,
        "epics": epics,
    }


def evaluate_rearm(
    project: str,
    epic_ids: Iterable[str],
    *,
    current_boot_id: str,
    cutoff: float | None,
    observed_dirs: Collection[str] = (),
    already_rearmed: Collection[str] = (),
    include_zombie: bool,
    guard: bool = False,
    owner_view: OwnerRecordLookup | None = None,
) -> EpicRearmReport:
    """Collect *project*'s facts for *epic_ids* and run the re-arm reducer.

    Raises what :func:`evaluate_epic_rearm` raises when the installed core
    lacks the reducer or returns a malformed report.
    """
    return evaluate_epic_rearm(
        _collect_epic_rearm_facts(
            project,
            epic_ids,
            current_boot_id=current_boot_id,
            cutoff=cutoff,
            observed_dirs=observed_dirs,
            already_rearmed=already_rearmed,
            include_zombie=include_zombie,
            guard=guard,
            owner_view=owner_view,
        )
    )


def check_rearm_guard(project: str, epic_id: str, boot_id: str) -> EpicRearmVerdict:
    """Re-verify that *epic_id* is still eligible for the *boot_id* re-arm.

    Returns the ``rearm`` verdict. Raises :class:`RecoveryGuardError` when
    the current boot is not *boot_id*, when the facts cannot be collected or
    evaluated, or when the guard-mode verdict is anything but ``rearm`` (a
    live owner, a closed or unknown epic, no dead previous-boot waiter left, or
    a restart that is busy with the epic or dealt with it).
    Guard mode ignores the cutoff and the already-rearmed mark, and does not
    read the zombie report.
    """
    expected = _text(boot_id)
    current = process_identity.current_boot_id()
    if not expected or not current or current != expected:
        raise RecoveryGuardError(
            f"re-arm guard refused {epic_id}: the re-arm was claimed for boot "
            f"{expected or '<none>'!r} but the current boot is "
            f"{current or '<unknown>'!r}"
        )
    try:
        report = evaluate_rearm(
            project,
            [epic_id],
            current_boot_id=current,
            cutoff=None,
            include_zombie=False,
            guard=True,
        )
    except Exception as exc:  # noqa: BLE001 - an unverifiable epic cannot launch.
        raise RecoveryGuardError(
            f"re-arm guard cannot verify {epic_id}: {exc}"
        ) from exc
    verdict = next((item for item in report.verdicts if item.epic_id == epic_id), None)
    if verdict is None:
        raise RecoveryGuardError(
            f"re-arm guard refused {epic_id}: the reducer returned no verdict"
        )
    if verdict.action != EPIC_REARM_ACTION_REARM:
        raise RecoveryGuardError(
            f"re-arm guard refused {epic_id}: epic is no longer eligible for "
            f"re-arm ({verdict.reason})"
        )
    return verdict


__all__ = [
    "SLOT_ROLE_LAND",
    "SLOT_ROLE_OTHER",
    "SLOT_ROLE_PHASE",
    "check_rearm_guard",
    "epic_slot_identity",
    "evaluate_rearm",
    "slot_started_at",
]
