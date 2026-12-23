"""Publish a settled commit-expectation outcome: notification and bead note.

Called by settlement right after a turn settles to a non-``pending`` status.
Each channel publishes at most once per assignment: the channel is claimed in
the assignment ledger (under its lock) before anything is delivered, so
receipt replays, retries, monitor resumes, and marker copies never repeat it.

- **Notification** — only for loud statuses (``blocked``, ``incomplete``, and
  ``unexplained``). Neutral explanations, opt-outs, and met sessions stay
  quiet.
- **Bead note** — for every no-commit outcome (``explained`` or
  ``unexplained``) of an assignment that has an assigned bead. The note is
  ``NO COMMIT (<kind>): <detail>`` or ``NO COMMIT (unexplained): <cause>``,
  written through the machine bead-store write lane.

Everything here is warn-only: a failure is logged and stamped on the ledger
claim, and never reaches the caller.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from sase.bead.changes.origin import bead_event_origin
from sase.finalizers.commit_expectation_facts import read_agent_meta
from sase.finalizers.commit_expectation_settlement import (
    COMMIT_EXPECTATION_STATUS_FILENAME,
    CommitExpectationRecord,
    claim_commit_expectation_publication,
    read_commit_expectation_record,
    record_commit_expectation_publication,
)
from sase.finalizers.commit_expectation_surfaces import (
    NO_COMMIT_STATUSES,
    commit_expectation_line,
)

_LOGGER = logging.getLogger(__name__)

NOTIFICATION_CHANNEL = "notification"
BEAD_NOTE_CHANNEL = "bead_note"
NOTIFICATION_SENDER = "commit-expectation"
_MACHINE_WORKFLOW = "commit_expectation_note"

#: Delivers one note to one bead: ``(project, bead_id, text) -> None``.
BeadNoteWriter = Callable[[str, str, str], None]


def publish_commit_expectation_outcome(
    artifacts_dir: str | Path,
    *,
    bead_note_writer: BeadNoteWriter | None = None,
) -> None:
    """Notify and note the bead for the record settled in *artifacts_dir*."""
    root = Path(artifacts_dir)
    record = read_commit_expectation_record(root)
    if record is None or record.status.status == "pending":
        return
    meta = read_agent_meta(root)
    agent_name = _meta_str(meta, "name")
    if record.status.loud and claim_commit_expectation_publication(
        record, NOTIFICATION_CHANNEL, artifacts_dir=root
    ):
        _deliver(
            record,
            NOTIFICATION_CHANNEL,
            lambda: _send_notification(root, record, meta, agent_name),
        )
    bead_id = record.assigned_bead_id
    if (
        bead_id
        and record.project
        and record.status.status in NO_COMMIT_STATUSES
        and claim_commit_expectation_publication(
            record, BEAD_NOTE_CHANNEL, artifacts_dir=root
        )
    ):
        project = record.project
        writer = bead_note_writer or _append_bead_note
        text = _bead_note_text(record, agent_name=agent_name)
        _deliver(
            record,
            BEAD_NOTE_CHANNEL,
            lambda: writer(project, bead_id, text),
        )


def _bead_note_text(
    record: CommitExpectationRecord,
    *,
    agent_name: str | None = None,
) -> str:
    """Return the assigned-bead note for a no-commit outcome."""
    text = commit_expectation_line(record)
    if agent_name:
        text += f" (agent {agent_name})"
    return text


def _deliver(
    record: CommitExpectationRecord,
    channel: str,
    action: Callable[[], None],
) -> None:
    try:
        action()
    except Exception as exc:  # noqa: BLE001 - publication is warn-only.
        _LOGGER.warning(
            "commit expectation %s failed for assignment %s",
            channel,
            record.assignment_id,
            exc_info=True,
        )
        record_commit_expectation_publication(
            record, channel, error=f"{type(exc).__name__}: {exc}"
        )
        return
    record_commit_expectation_publication(record, channel)


def _send_notification(
    root: Path,
    record: CommitExpectationRecord,
    meta: dict[str, object],
    agent_name: str | None,
) -> None:
    from sase.core.time import get_timezone
    from sase.notifications.models import Notification, normalize_notification_tags
    from sase.notifications.senders import upsert_notification_or_reopen

    line = commit_expectation_line(record)
    notes = [f"{agent_name}: {line}" if agent_name else line]
    if record.assigned_bead_id:
        notes.append(f"Assigned bead: {record.assigned_bead_id}")
    cl_name = _meta_str(meta, "cl_name") or record.project
    action_data: dict[str, str] = {"raw_suffix": root.name}
    if cl_name:
        action_data["cl_name"] = cl_name
        action_data["patch_name"] = cl_name
    if agent_name:
        action_data["agent_name"] = agent_name
    tags = ["commit-expectation", record.status.status]
    if record.status.reason_kind:
        tags.append(record.status.reason_kind)
    notification = Notification(
        id=str(uuid4()),
        timestamp=datetime.now(get_timezone()).isoformat(),
        sender=NOTIFICATION_SENDER,
        icon="⚠",
        notes=notes,
        files=[str(root / COMMIT_EXPECTATION_STATUS_FILENAME)],
        action="JumpToAgent" if cl_name else None,
        action_data=action_data,
        tags=normalize_notification_tags(tags),
        dedup_key=f"commit-expectation:{record.project}:{record.assignment_id}",
    )
    upsert_notification_or_reopen(notification, plus_one_note=notes[0])


@bead_event_origin("host")
def _append_bead_note(project: str, bead_id: str, text: str) -> None:
    """Append *text* to *bead_id* through the machine bead-store write lane."""
    from sase.bead.background_store import (
        schedule_beads_sidecar_convergence,
        writable_bead_store_for_machine,
    )
    from sase.bead.store_locator import open_bead_project_for_beads_dir
    from sase.bead.sync import (
        bead_store_write_lock,
        commit_commit_expectation_note,
        push_bead_work_launch,
        refresh_bead_store,
    )

    with writable_bead_store_for_machine(
        project,
        workflow=_MACHINE_WORKFLOW,
        holder=f"commit-expectation:{bead_id}",
        prefer_existing_claim=True,
    ) as store:
        beads_dir = Path(store.beads_dir)
        try:
            refresh_bead_store(beads_dir)
        except Exception:  # noqa: BLE001 - a stale store still takes a note.
            _LOGGER.debug("bead store refresh failed before note", exc_info=True)
        with bead_store_write_lock(beads_dir) as already_locked:
            with open_bead_project_for_beads_dir(beads_dir) as bead_project:
                bead_project.append_note(bead_id, text)
            committed = commit_commit_expectation_note(
                beads_dir,
                bead_id,
                already_locked=already_locked,
                mutation_origin="machine",
                operation_context=store.context,
            )
        if not committed:
            raise RuntimeError(f"no-commit note on {bead_id} produced no commit")
        outcome = push_bead_work_launch(beads_dir)
        # The note is committed locally either way; convergence publishes a
        # push that lost a race with a busy sync worker.
        schedule_beads_sidecar_convergence(store.project)
        if not (
            getattr(outcome, "pushed", False)
            or getattr(outcome, "skipped_no_remote", False)
        ):
            _LOGGER.info(
                "no-commit note on %s committed but not yet pushed: %s",
                bead_id,
                getattr(outcome, "error", None),
            )


def _meta_str(meta: dict[str, object], key: str) -> str | None:
    value = meta.get(key)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


__all__ = [
    "BEAD_NOTE_CHANNEL",
    "NOTIFICATION_CHANNEL",
    "NOTIFICATION_SENDER",
    "publish_commit_expectation_outcome",
]
