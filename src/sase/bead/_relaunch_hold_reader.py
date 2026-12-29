"""Read-side liveness checks, pruning, and target derivation for relaunch holds."""

from __future__ import annotations

import json
import math
from collections.abc import Iterable
from pathlib import Path

from sase.bead._relaunch_hold_store import (
    RelaunchHoldRecord,
    RelaunchHoldTarget,
    SETTLE_HOLD_TTL_SECONDS,
    clean_str,
    holds_dir,
    now_or,
    record_from_dict,
)


def _proc_finished_epoch(proc: object) -> float | None:
    finished_at = getattr(proc, "finished_at", None)
    if isinstance(finished_at, bool) or finished_at is None:
        return None
    if isinstance(finished_at, (int, float)):
        try:
            value = float(finished_at)
        except (TypeError, ValueError):
            return None
        return value if math.isfinite(value) else None
    if isinstance(finished_at, str):
        text = finished_at.strip()
        if not text:
            return None
        try:
            return float(text)
        except ValueError:
            pass
        try:
            from sase.core.time import parse_local

            parsed = parse_local(text)
        except Exception:  # noqa: BLE001 - timestamp parsing is best-effort.
            return None
        if parsed is None:
            return None
        try:
            return parsed.timestamp()
        except (OverflowError, OSError, ValueError):
            return None
    return None


def _launching_target_active(
    *,
    target: RelaunchHoldTarget,
    moment: float,
    snapshot: object | None,
) -> bool:
    if moment >= target.expires_at:
        return False
    if not target.launch_proc_ids:
        return False
    try:
        from sase.procs.models import ACTIVE_PROC_STATUSES
        from sase.procs.store import get_proc
    except Exception:  # noqa: BLE001 - missing store reads as inactive.
        return False
    active = False
    completed_until: float | None = None
    for proc_id in target.launch_proc_ids:
        try:
            proc = get_proc(proc_id, snapshot=snapshot)  # type: ignore[arg-type]
        except Exception:  # noqa: BLE001 - one bad proc never blocks pruning.
            proc = None
        if proc is None:
            continue
        status = str(getattr(proc, "status", "") or "")
        if status in ACTIVE_PROC_STATUSES:
            active = True
            break
        if status == "success":
            finished = _proc_finished_epoch(proc)
            if finished is None:
                completed_until = (
                    target.expires_at
                    if completed_until is None
                    else max(completed_until, target.expires_at)
                )
            else:
                candidate = min(target.expires_at, finished + SETTLE_HOLD_TTL_SECONDS)
                completed_until = (
                    candidate
                    if completed_until is None
                    else max(completed_until, candidate)
                )
            continue
        # Terminal error/killed (or unknown) procs never hold a bead.
    if active:
        return True
    if completed_until is not None:
        return moment < completed_until
    return False


def _target_active(
    *,
    record: RelaunchHoldRecord,
    target: RelaunchHoldTarget,
    moment: float,
    snapshot: object | None,
    snapshot_loaded: bool,
) -> bool:
    del snapshot_loaded  # Resolved lazily only for proc-backed targets.
    if target.phase == "settling":
        return moment < target.expires_at
    if target.phase not in ("editing", "launching"):
        return False
    if target.phase == "launching" and target.launch_proc_ids:
        return _launching_target_active(target=target, moment=moment, snapshot=snapshot)
    if moment >= target.expires_at:
        return False
    try:
        from sase.agent.process_tree import process_is_running
        from sase.core.process_identity import process_identity_matches
    except Exception:  # noqa: BLE001 - missing liveness reads as inactive.
        return False
    try:
        if not process_is_running(record.tui_pid):
            return False
        return bool(
            process_identity_matches(record.tui_pid, record.tui_process_identity)
        )
    except Exception:  # noqa: BLE001 - liveness failures fail open to inactive.
        return False


def active_relaunch_held_beads(
    project: str,
    *,
    now: float | None = None,
    prune: bool = True,
    own_launch_proc_id: str | None = None,
) -> frozenset[str]:
    """Return bead IDs with an active relaunch hold in *project*.

    A launch passes its own proc as *own_launch_proc_id*, because the hold that
    was taken for it must not keep it away from the bead.

    Readers call this once per snapshot; files whose targets are all
    inactive (or unreadable) are unlinked when *prune* is true. Never
    raises: store or proc failures read as no holds.
    """
    try:
        clean_project = clean_str(project)
        if clean_project is None:
            return frozenset()
        moment = now_or(now)
        directory = holds_dir()
        try:
            entries = [
                path
                for path in directory.iterdir()
                if path.is_file() and path.suffix == ".json"
            ]
        except OSError:
            return frozenset()
        if not entries:
            return frozenset()
        # Zero JSON parsing fast path is handled by the empty-directory
        # check above; any present file needs a liveness read.
        held: set[str] = set()
        snapshot: object | None = None
        snapshot_loaded = False
        for path in sorted(entries):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                if prune:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass
                continue
            if not isinstance(raw, dict):
                if prune:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass
                continue
            record = record_from_dict(raw, path.stem)
            if record is None or not record.targets:
                if prune:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass
                continue
            # Load the proc snapshot once, only when a proc-backed
            # launching target needs it.
            needs_snapshot = any(
                target.phase == "launching" and target.launch_proc_ids
                for target in record.targets
            )
            if needs_snapshot and not snapshot_loaded:
                try:
                    from sase.procs.store import read_proc_snapshot

                    snapshot = read_proc_snapshot()
                except Exception:  # noqa: BLE001 - store failure reads empty.
                    snapshot = None
                snapshot_loaded = True
            any_active = False
            for target in record.targets:
                if not _target_active(
                    record=record,
                    target=target,
                    moment=moment,
                    snapshot=snapshot,
                    snapshot_loaded=snapshot_loaded,
                ):
                    continue
                any_active = True
                if own_launch_proc_id and own_launch_proc_id in target.launch_proc_ids:
                    continue
                if target.project == clean_project:
                    held.add(target.bead_id)
            if prune and not any_active:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
        return frozenset(held)
    except Exception:  # noqa: BLE001 - collectors treat failures as no holds.
        return frozenset()


def extract_relaunch_bead_ids_from_prompt(prompt: str) -> frozenset[str]:
    """Extract bead IDs referenced by relaunchable prompt directives."""
    try:
        if not isinstance(prompt, str) or not prompt.strip():
            return frozenset()
        from sase.macro._prompt_segments import split_prompt_segments
        from sase.macro.directives import extract_prompt_directives

        found: set[str] = set()
        try:
            segments, _separators = split_prompt_segments(prompt)
        except Exception:  # noqa: BLE001 - segment failures read as no beads.
            segments = [prompt]
        for segment in segments:
            if not isinstance(segment, str) or "%" not in segment:
                continue
            try:
                _cleaned, directives = extract_prompt_directives(segment)
            except Exception:  # noqa: BLE001 - bad directives read as no beads.
                continue
            bead_id = getattr(directives, "bead_id", None)
            if isinstance(bead_id, str) and bead_id.strip():
                found.add(bead_id.strip())
            name = getattr(directives, "name", None)
            if isinstance(name, str) and name.strip():
                try:
                    from sase.agent.bead_display import (
                        derive_agent_bead_id_from_name,
                    )

                    derived = derive_agent_bead_id_from_name(name.strip())
                except Exception:  # noqa: BLE001 - derivation is best-effort.
                    derived = None
                if derived:
                    found.add(derived)
        return frozenset(found)
    except Exception:  # noqa: BLE001 - extraction never raises into callers.
        return frozenset()


def relaunch_hold_targets_for_prompts(
    project_file: str,
    prompts: Iterable[str],
) -> tuple[tuple[str, str], ...]:
    """Derive every ``(project, bead_id)`` target named by *prompts*."""
    try:
        if not isinstance(project_file, str) or not project_file.strip():
            return ()
        project = Path(project_file).expanduser().parent.name.strip()
        if not project:
            return ()
        targets = {
            (project, bead_id)
            for prompt in prompts
            if isinstance(prompt, str)
            for bead_id in extract_relaunch_bead_ids_from_prompt(prompt)
        }
        return tuple(sorted(targets))
    except Exception:  # noqa: BLE001 - target extraction never raises.
        return ()


def relaunch_hold_target_for_agent(
    agent: object, prepared_prompt: str | None = None
) -> tuple[str, str] | None:
    """Derive the ``(project, bead_id)`` hold target for *agent*."""
    try:
        project_file = getattr(agent, "project_file", None)
        if not isinstance(project_file, str) or not project_file.strip():
            return None
        project = Path(project_file).parent.name.strip()
        if not project:
            return None
        phase_bead_id = getattr(agent, "phase_bead_id", None)
        if isinstance(phase_bead_id, str) and phase_bead_id.strip():
            return (project, phase_bead_id.strip())
        if isinstance(prepared_prompt, str) and prepared_prompt.strip():
            prompt_beads = extract_relaunch_bead_ids_from_prompt(prepared_prompt)
            if len(prompt_beads) == 1:
                return (project, next(iter(prompt_beads)))
        for attr in ("presented_agent_name", "agent_name", "agent_session"):
            candidate = getattr(agent, attr, None)
            if isinstance(candidate, str) and candidate.strip():
                try:
                    from sase.agent.bead_display import (
                        derive_agent_bead_id_from_name,
                    )

                    derived = derive_agent_bead_id_from_name(candidate.strip())
                except Exception:  # noqa: BLE001 - derivation is best-effort.
                    derived = None
                if derived:
                    return (project, derived)
        return None
    except Exception:  # noqa: BLE001 - target derivation never raises.
        return None
