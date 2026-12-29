"""One fresh look at local work, without any of the recovery scan's writes."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path

from sase.config import get_reboot_recover_agents
from sase.config._sources import load_merged_config_for_local_path, provider_config
from sase.core.agent_artifact_paths import (
    ACE_RUN_WORKFLOW_DIR,
    iter_agent_artifact_dirs,
    resolve_agent_artifact_timestamp_path,
)
from sase.core.paths import sase_projects_dir
from sase.core.process_identity import identity_boot_id
from sase.monitor_state import MONITOR_PROC_ORIGIN
from sase.procs.models import ACTIVE_PROC_STATUSES, Proc
from sase.procs.paths import proc_store_path
from sase.procs.runtime import proc_request_sidecar_path
from sase.reboot.facts import judge_live_turns, read_claims
from sase.reboot.preview_models import LiveInventory
from sase.reboot.records import (
    TurnRecords,
    UnreadableRecord,
    read_record,
    read_turn_records,
)
from sase.reboot.search import group_by_process, indexed_turns
from sase.reboot.state import RebootState
from sase.running_field import WorkspaceClaim
from sase.workflows.utils import get_project_file_path


def live_inventory(state: RebootState) -> LiveInventory:
    """Rebuild the engine's inventory for a poll, independently of boot probes."""
    # Recovery runs for the machine, regardless of the caller's checkout.
    # Evaluating checkout-local trust would also create a feature flag lock.
    with provider_config(load_merged_config_for_local_path(None)):
        return _read_inventory(state)


def _read_inventory(state: RebootState) -> LiveInventory:
    problems: list[str] = []
    claims: dict[str, list[WorkspaceClaim] | None] = {}
    roots = sase_projects_dir()
    try:
        projects = sorted(p.name for p in roots.iterdir() if p.is_dir())
    except FileNotFoundError:
        projects = []
    except OSError:
        projects = []
        problems.append("Cannot list local projects. Check access to the SASE home.")

    index = indexed_turns()
    paths = {Path(path) for path, done in index.items() if not done}
    for project in projects:
        spec = get_project_file_path(project)
        try:
            rows = read_claims(spec)
            claims[spec] = rows
            for claim in rows:
                stamp = claim.artifacts_timestamp
                if stamp:
                    paths.add(
                        resolve_agent_artifact_timestamp_path(
                            project, ACE_RUN_WORKFLOW_DIR, stamp
                        )
                    )
        except (OSError, ValueError):
            claims[spec] = None
            problems.append("Cannot read workspace claims. Check the project files.")
        try:
            paths.update(_candidates(project, index))
        except (OSError, ValueError):
            problems.append(
                "Cannot list local turns. Check access to the project artifacts."
            )

    try:
        procs = _monitor_procs()
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        procs = {}
        problems.append("Cannot read watched commands. Check the local proc store.")
    active_monitors = set()
    for proc in procs.values():
        if (
            proc.status not in ACTIVE_PROC_STATUSES
            or identity_boot_id(proc.supervisor_id) != state.boot.boot_id
        ):
            continue
        active_monitors.add(proc.proc_id)
        try:
            request = read_record(proc_request_sidecar_path(proc.proc_id))
            directory = request.get("artifacts_dir")
            if isinstance(directory, str) and Path(directory).is_relative_to(roots):
                paths.add(Path(directory))
        except UnreadableRecord:
            problems.append(
                "Cannot read a watched command's request. Check sase monitor list."
            )

    groups = _live_groups(paths, state)
    for group in groups:
        current = group[-1]
        if current.is_command or current.is_settling_command:
            active_monitors.discard(current.text("monitor_id") or "")
    if active_monitors:
        from sase.reboot.facts import liveness_in_this_boot

        for monitor_id in active_monitors:
            proc = procs[monitor_id]
            if (
                proc.pid is None
                or liveness_in_this_boot(proc.pid, proc.supervisor_id or "") != "dead"
            ):
                problems.append(
                    "Cannot match a watched command to its turn. Check sase monitor list."
                )
                break
    turns = judge_live_turns(state, groups, claims, procs)
    return LiveInventory(
        tuple(turns), tuple(dict.fromkeys(problems)), get_reboot_recover_agents()
    )


def _monitor_procs() -> dict[str, Proc]:
    """Read one atomic JSONL generation, without migrating or creating a lock.

    Even read_proc_snapshot can migrate legacy state and create a lock file.
    The store replaces the file atomically. An invalid row makes the source
    incomplete instead of silently hiding a supervisor.
    """
    try:
        stream = proc_store_path().open(encoding="utf-8")
    except FileNotFoundError:
        return {}
    result = {}
    with stream:
        for line in stream:
            if not line.strip():
                continue
            row = json.loads(line)
            if not isinstance(row, dict) or "origin" not in row:
                raise ValueError("invalid proc")
            if row["origin"] == MONITOR_PROC_ORIGIN:
                proc = Proc.from_dict(row)
                result[proc.proc_id] = proc
    return result


def _candidates(project: str, index: Mapping[str, bool]) -> set[Path]:
    # The layout iterator skips unavailable roots. Distinguish those from
    # projects that have never launched an agent.
    root = sase_projects_dir() / project / "artifacts" / ACE_RUN_WORKFLOW_DIR
    try:
        with os.scandir(root):
            pass
    except FileNotFoundError:
        return set()
    # Indexed active turns are already in the inventory. Only add missing
    # launches and stale completions. Never resolve or parse settled history.
    return {
        path
        for path in iter_agent_artifact_dirs(project)
        if index.get(str(path)) is not False and not (path / "done.json").is_file()
    }


def _live_groups(paths: set[Path], state: RebootState) -> list[list[TurnRecords]]:
    from sase.core.agent_artifact_paths import parse_agent_artifact_path

    root = sase_projects_dir().resolve()
    agents: dict[str, TurnRecords] = {}
    separate: list[list[TurnRecords]] = []
    seen = set()
    for path in paths:
        directory = path.resolve()
        if directory in seen or not directory.is_relative_to(root):
            continue
        seen.add(directory)
        place = parse_agent_artifact_path(directory, projects_root=root)
        if place is None or place.workflow_dir_name != ACE_RUN_WORKFLOW_DIR:
            continue
        if (directory / "done.json").is_file():
            continue
        records = read_turn_records(directory)
        if records.ended or records.is_remote:
            continue
        if records.is_question:
            separate.append([records])
            continue
        if records.is_settling_command:
            if records.boot_id == state.boot.boot_id:
                separate.append([records])
            continue
        if records.has_other_owner or records.boot_id not in (None, state.boot.boot_id):
            continue
        if not records.boot_id and not _recent_evidence(
            directory, state.boot.booted_at
        ):
            continue
        if records.is_command:
            if records.text("monitor_state") == "running":
                separate.append([records])
            continue
        agents[records.directory] = records
        # A completed original launch still owns the workspace. A separately
        # spawned child may also name it, so require an exact process match.
        parent = records.text("parent_timestamp")
        if parent and parent.isdigit() and len(parent) == 14:
            launch = resolve_agent_artifact_timestamp_path(
                place.project_name, ACE_RUN_WORKFLOW_DIR, parent
            ).resolve()
            if launch.is_relative_to(root) and str(launch) not in agents:
                earlier = read_turn_records(launch)
                if records.is_same_process(earlier):
                    agents[earlier.directory] = earlier

    groups = group_by_process(agents.values()) + separate
    return sorted(groups, key=lambda group: group[-1].directory)


def _recent_evidence(path: Path, booted_at: float) -> bool:
    """Don't resurrect identity-less casualties from previous boots."""
    try:
        return (path / "agent_meta.json").stat().st_mtime >= booted_at
    except FileNotFoundError:
        try:
            return path.stat().st_mtime >= booted_at
        except FileNotFoundError:
            return False
        except OSError:
            return True
    except OSError:
        return True
