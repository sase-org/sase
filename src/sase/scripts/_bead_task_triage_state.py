"""Persisted state and gateable-bead reads for the bead-task-triage chop."""

from __future__ import annotations

from datetime import date
import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from sase.bead.standing import is_run_request, request_hold, scheduler_managed
from sase.bead.flag_due import flag_removal_due
from sase.bead.flag_fields import flag_fields, is_flag_task_bead
from sase.bead.model import Issue, IssueType, Status
from sase.core import bead_read_facade as rust_beads

STATE_SCHEMA_VERSION = 4

_GATEABLE_STORE_STATUSES = (Status.OPEN, Status.READY, Status.SNOOZED)
_GATEABLE_TASK_STATUSES = (Status.READY, Status.SNOOZED)


@dataclass
class ProjectState:
    gates: dict[str, str] = field(default_factory=dict)
    generations: dict[str, int] = field(default_factory=dict)
    fingerprints: dict[str, str] = field(default_factory=dict)
    kinds: dict[str, str] = field(default_factory=dict)
    dismissed: dict[str, str] = field(default_factory=dict)


def read_state(
    path: Path,
    *,
    gate_kinds: tuple[str, ...],
) -> dict[str, ProjectState]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    if not isinstance(payload, dict):
        return {}
    raw_projects = payload.get("projects")
    if not isinstance(raw_projects, dict):
        return {}

    projects: dict[str, ProjectState] = {}
    for project_name, raw_project in raw_projects.items():
        if not isinstance(project_name, str) or not isinstance(raw_project, dict):
            continue
        raw_gates = raw_project.get("gates")
        raw_generations = raw_project.get("generations")
        raw_fingerprints = raw_project.get("fingerprints")
        raw_kinds = raw_project.get("kinds")
        gates = (
            {
                bead_id: request_id
                for bead_id, request_id in raw_gates.items()
                if isinstance(bead_id, str) and isinstance(request_id, str)
            }
            if isinstance(raw_gates, dict)
            else {}
        )
        generations = (
            {
                bead_id: generation
                for bead_id, generation in raw_generations.items()
                if isinstance(bead_id, str)
                and isinstance(generation, int)
                and not isinstance(generation, bool)
                and generation >= 1
            }
            if isinstance(raw_generations, dict)
            else {}
        )
        fingerprints = (
            {
                bead_id: fingerprint
                for bead_id, fingerprint in raw_fingerprints.items()
                if isinstance(bead_id, str)
                and bead_id in gates
                and isinstance(fingerprint, str)
                and fingerprint
            }
            if isinstance(raw_fingerprints, dict)
            else {}
        )
        # A version-2 state file recorded no kind because triage was the only
        # one; every gate it names is therefore a TaskTriage gate.
        kinds = (
            {
                bead_id: kind
                for bead_id, kind in raw_kinds.items()
                if isinstance(bead_id, str) and bead_id in gates and kind in gate_kinds
            }
            if isinstance(raw_kinds, dict)
            else {}
        )
        raw_dismissed = raw_project.get("dismissed")
        dismissed = (
            {
                bead_id: kind
                for bead_id, kind in raw_dismissed.items()
                if isinstance(bead_id, str)
                and isinstance(kind, str)
                and kind in gate_kinds
            }
            if isinstance(raw_dismissed, dict)
            else {}
        )
        if gates or generations or fingerprints or dismissed:
            projects[project_name] = ProjectState(
                gates=gates,
                generations=generations,
                fingerprints=fingerprints,
                kinds=kinds,
                dismissed=dismissed,
            )
    return projects


def write_state(path: Path, projects: dict[str, ProjectState]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": STATE_SCHEMA_VERSION,
        "projects": {
            project_name: {
                "gates": dict(sorted(project.gates.items())),
                "generations": dict(sorted(project.generations.items())),
                "fingerprints": dict(sorted(project.fingerprints.items())),
                "kinds": dict(sorted(project.kinds.items())),
                "dismissed": dict(sorted(project.dismissed.items())),
            }
            for project_name, project in sorted(projects.items())
            if project.gates
            or project.generations
            or project.fingerprints
            or project.dismissed
        },
    }
    fd, temporary_path = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, indent=2)
            stream.write("\n")
        os.replace(temporary_path, path)
    except BaseException:
        try:
            os.unlink(temporary_path)
        except OSError:
            pass
        raise


def held_requests(beads_dir: Path) -> list[Issue]:
    """Return the requested runs that nobody could start now.

    Their standing task is paused, or another run on it is open. Asking about
    them would be pointless, since an approval could not start anything.
    """
    _, runs = rust_beads.list_issue_page(
        beads_dir, statuses=[Status.READY], task_types=["run"]
    )
    return [run for run in runs if request_hold(beads_dir, run) is not None]


def gateable_beads(beads_dir: Path, *, today: date, release: str) -> list[Issue]:
    """Read every task bead that owes the user a gate, in one store pass.

    A task bead of type ``flag`` is gateable while ``open`` and due -- both
    its date and release removal thresholds have passed, per
    :func:`sase.bead.flag_due.flag_removal_due` -- so due-ness is never
    persisted on the bead itself. Every other task bead is gateable while
    ``ready`` or ``snoozed``. A ``ready`` task with an active dependency
    blocker is not gateable, so TaskTriage does not raise a new gate for
    it; already-pending gates stay until Launch refuses them. Flag beads
    stay gateable while due even when blocked. ``OPEN`` stays in the
    store-status filter because that is the stored status of a live flag
    task bead; the store read itself no longer returns the retired
    ``flag`` issue type. A requested run of a standing task is gateable unless
    :func:`held_requests` lists it; the scheduler owns every other run. *today* and *release* are explicit arguments so
    tests never need to freeze the clock globally.
    """
    issues = rust_beads.list_issues(
        beads_dir,
        statuses=list(_GATEABLE_STORE_STATUSES),
        issue_types=[IssueType.TASK],
    )
    blocked_ids = {issue.id for issue in rust_beads.blocked(beads_dir)}
    gateable: list[Issue] = []
    for issue in issues:
        if scheduler_managed(issue):
            if is_run_request(issue) and request_hold(beads_dir, issue) is None:
                gateable.append(issue)
            continue
        if is_flag_task_bead(issue):
            fields = flag_fields(issue)
            if (
                issue.status == Status.OPEN
                and fields is not None
                and flag_removal_due(
                    fields.remove_by_date,
                    fields.remove_by_release,
                    today=today,
                    release=release,
                )
                == "due"
            ):
                gateable.append(issue)
        elif issue.status in _GATEABLE_TASK_STATUSES:
            if issue.status is Status.READY and issue.id in blocked_ids:
                continue
            gateable.append(issue)
    return gateable
