"""Issue and dependency data models."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum


class Status(Enum):
    OPEN = "open"
    CLAIMED = "claimed"
    READY = "ready"
    SNOOZED = "snoozed"
    IN_PROGRESS = "in_progress"
    CLOSED = "closed"


class IssueType(Enum):
    PLAN = "plan"
    PHASE = "phase"
    TASK = "task"


class BeadTier(Enum):
    PLAN = "plan"
    EPIC = "epic"


class Resolution(Enum):
    DONE = "done"
    CANCELED = "canceled"
    SUPERSEDED = "superseded"


class ReturnOutcome(Enum):
    DONE = "done"
    PARTIAL = "partial"
    DECLINED = "declined"


class ContributionOutcome(Enum):
    """How a follower's run ended."""

    DONE = "done"
    FAILED = "failed"
    STOPPED = "stopped"


BEAD_RETURN_WIRE_SCHEMA_VERSION = 1


class ReopenCause(Enum):
    """Why an archived close was undone.

    One variant per reducer branch in sase-core that reopens a bead.
    """

    PLUS_ONE = "plus_one"
    OPEN = "open"
    UPDATE = "update"
    EPIC_PRECLAIM = "epic_preclaim"
    COMPLETION_FAILURE = "completion_failure"


class PhaseSize(Enum):
    XSMALL = "xsmall"
    SMALL = "small"
    MEDIUM = "medium"
    LARGE = "large"
    XLARGE = "xlarge"


@dataclass
class Dependency:
    issue_id: str
    depends_on_id: str
    created_at: str
    created_by: str = ""


@dataclass(frozen=True)
class BeadLink:
    """One typed link stored on a bead.

    ``target_ref`` always names the *other* endpoint. ``direction`` says
    whether this bead is that row's source (``"out"``, the historical and
    default shape) or target (``"in"``).
    """

    target_ref: str
    relation: str
    description: str
    origin: str = "manual"
    direction: str = "out"
    uses: int = 1


@dataclass(frozen=True)
class TaskPlusOneEvidence:
    timestamp: str
    reporter: str
    note: str
    refs: tuple[str, ...] = ()
    observed_since: str | None = None
    attachments: tuple[BeadNoteAttachment, ...] = ()

    def validate(self) -> None:
        if not self.timestamp.strip():
            raise ValueError("task +1 evidence timestamp cannot be empty or blank")
        if not self.reporter.strip():
            raise ValueError("task +1 reporter cannot be empty or blank")
        if not self.note.strip():
            raise ValueError("task +1 note cannot be empty or blank")
        if self.observed_since is not None and not self.observed_since.strip():
            raise ValueError("task +1 evidence observed_since cannot be empty or blank")
        from sase.artifact_ref_lists import normalize_artifact_ref_list

        if normalize_artifact_ref_list(self.refs) != self.refs:
            raise ValueError(
                "task +1 evidence refs must be normalized and deduplicated"
            )
        for attachment in self.attachments:
            attachment.validate()


@dataclass(frozen=True)
class BeadNoteAttachment:
    """One content-addressed file snapshot attached to a bead note.

    Mirrors ``BeadNoteAttachmentWire`` in sase-core. No paths, store
    locations, or availability belong here: those are machine-local and are
    resolved at render time from the local content-addressed store.
    ``image`` is ``(width, height)`` pixels, present only when the ingest
    probe returned dimensions. ``visibility`` is ``"public"`` or
    ``"private"`` on current descriptors, and ``None`` for pre-visibility
    descriptors (effective private).
    """

    name: str
    sha256: str
    size_bytes: int
    mime_type: str
    image: tuple[int, int] | None = None
    origin: str | None = None
    visibility: str | None = None

    def effective_visibility(self) -> str:
        """Return ``"public"`` only for explicit public, else ``"private"``."""
        return "public" if self.visibility == "public" else "private"

    def validate(self) -> None:
        if not self.name.strip():
            raise ValueError("bead note attachment name cannot be empty or blank")
        if not self.sha256.strip():
            raise ValueError("bead note attachment sha256 cannot be empty or blank")
        if not self.mime_type.strip() or "/" not in self.mime_type:
            raise ValueError(
                "bead note attachment mime_type must be shaped type/subtype"
            )
        if self.size_bytes < 0:
            raise ValueError("bead note attachment size_bytes cannot be negative")
        if self.image is not None:
            width, height = self.image
            if width <= 0 or height <= 0:
                raise ValueError("bead note attachment image dimensions must exceed 0")
        if self.origin is not None and not self.origin.strip():
            raise ValueError("bead note attachment origin cannot be empty or blank")
        if self.visibility is not None and self.visibility not in ("public", "private"):
            raise ValueError(
                'bead note attachment visibility must be "public" or "private"'
            )


@dataclass(frozen=True)
class BeadNote:
    """One timestamped, attributed entry in a bead's append-only note log.

    Mirrors ``BeadNoteWire`` in sase-core. ``id`` is the identity of the
    event that created the entry (or a ``<event_id>#<k>`` derivative for an
    entry recovered from a legacy free-text blob), never chosen by callers.
    """

    id: str
    timestamp: str
    author: str
    text: str
    edited_at: str | None = None
    edited_by: str | None = None
    attachments: tuple[BeadNoteAttachment, ...] = ()

    def validate(self) -> None:
        if not self.id.strip():
            raise ValueError("bead note id cannot be empty or blank")
        if not self.timestamp.strip():
            raise ValueError("bead note timestamp cannot be empty or blank")
        if not self.author.strip():
            raise ValueError("bead note author cannot be empty or blank")
        if not self.text.strip():
            raise ValueError("bead note text cannot be empty or blank")
        for attachment in self.attachments:
            attachment.validate()
        if (self.edited_at is None) != (self.edited_by is None):
            raise ValueError(
                "bead note edited_at and edited_by must both be present or "
                "both be absent"
            )
        if self.edited_at is not None and not self.edited_at.strip():
            raise ValueError("bead note edited_at cannot be empty or blank")
        if self.edited_by is not None and not self.edited_by.strip():
            raise ValueError("bead note edited_by cannot be empty or blank")


@dataclass(frozen=True)
class BeadCloseProvenance:
    """Stable host identity attached to a close made during an agent run.

    Mirrors ``BeadCloseProvenanceWire`` in sase-core. Human and historical
    closes carry no provenance and are never attributed to a run from an
    assignee or timestamp alone.
    """

    run_id: str
    agent_name: str
    artifact_dir: str

    def validate(self) -> None:
        if not self.run_id.strip():
            raise ValueError("close provenance run_id cannot be empty or blank")
        if not self.agent_name.strip():
            raise ValueError("close provenance agent_name cannot be empty or blank")
        if not self.artifact_dir.strip():
            raise ValueError("close provenance artifact_dir cannot be empty or blank")


@dataclass(frozen=True)
class BeadCompletionFailure:
    """Durable evidence that host completion failed after a close.

    Mirrors ``BeadCompletionFailureWire`` in sase-core. The readable
    ``STITCH FAILED:`` note is for humans; consumers must read these
    structured facts, never the note text.
    """

    close_event_id: str
    run_id: str
    agent_name: str
    artifact_dir: str
    failed_at: str
    failure_code: str
    evidence_locations: tuple[str, ...] = ()

    def validate(self) -> None:
        if not self.close_event_id.strip():
            raise ValueError("completion failure close_event_id cannot be empty")
        if not self.run_id.strip():
            raise ValueError("completion failure run_id cannot be empty or blank")
        if not self.agent_name.strip():
            raise ValueError("completion failure agent_name cannot be empty or blank")
        if not self.artifact_dir.strip():
            raise ValueError("completion failure artifact_dir cannot be empty or blank")
        if not self.failed_at.strip():
            raise ValueError("completion failure failed_at cannot be empty or blank")
        if not self.failure_code.strip():
            raise ValueError("completion failure failure_code cannot be empty or blank")
        for location in self.evidence_locations:
            if not location.strip():
                raise ValueError(
                    "completion failure evidence locations cannot be empty or blank"
                )


@dataclass(frozen=True)
class CloseRecord:
    """One close episode that has since been undone.

    The flat ``closed_at`` / ``close_reason`` / ``resolution`` fields on
    :class:`Issue` always describe the *current* close; a close record is
    strictly the past. Every record carries a ``reopened_at``, because a
    record only comes into existence once the close is undone.
    """

    closed_at: str
    reopened_at: str
    reopened_via: ReopenCause
    close_reason: str | None = None
    resolution: Resolution | None = None
    reopened_by: str | None = None
    close_event_id: str | None = None
    close_provenance: BeadCloseProvenance | None = None

    def validate(self) -> None:
        if not self.closed_at.strip():
            raise ValueError("close history closed_at cannot be empty or blank")
        if not self.reopened_at.strip():
            raise ValueError("close history reopened_at cannot be empty or blank")
        if self.reopened_by is not None and not self.reopened_by.strip():
            raise ValueError("close history reopened_by cannot be empty or blank")
        if self.close_event_id is not None and not self.close_event_id.strip():
            raise ValueError("close history close_event_id cannot be empty or blank")
        if self.close_provenance is not None:
            self.close_provenance.validate()


_ANSWER_DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}")


@dataclass(frozen=True)
class BeadReturn:
    """What the worker did, how to verify it, and where the evidence lives.

    Mirrors ``BeadReturnWire`` in sase-core. Stored on the bead as ``return``
    (``return_record`` in Python and Rust, since ``return`` is a keyword).
    Replaceable while the bead is open; immutable once it closes. Schema
    version 1.
    """

    outcome: ReturnOutcome
    summary: str
    verify: str
    recorded_by: str
    recorded_at: str
    evidence: tuple[str, ...] = ()
    no_evidence: str | None = None
    # Answer receipt: a ``sha256:`` digest of an answer kept somewhere else,
    # never its text.
    answer_digest: str | None = None
    run: str | None = None
    schema_version: int = BEAD_RETURN_WIRE_SCHEMA_VERSION

    def validate(self) -> None:
        if self.schema_version != BEAD_RETURN_WIRE_SCHEMA_VERSION:
            raise ValueError(
                "unsupported bead return schema_version "
                f"{self.schema_version}; expected {BEAD_RETURN_WIRE_SCHEMA_VERSION}"
            )
        if not self.summary.strip():
            raise ValueError("bead return summary cannot be empty or blank")
        if not self.verify.strip():
            raise ValueError("bead return verify cannot be empty or blank")
        if self.no_evidence is not None and not self.no_evidence.strip():
            raise ValueError("bead return no_evidence cannot be empty or blank")
        has_evidence = bool(self.evidence)
        has_no_evidence = self.no_evidence is not None
        if has_evidence == has_no_evidence:
            raise ValueError(
                "bead return needs exactly one of evidence (1-12 refs) or "
                "no_evidence (a reason)"
            )
        if self.answer_digest is not None and not _ANSWER_DIGEST_RE.fullmatch(
            self.answer_digest
        ):
            raise ValueError(
                "bead return answer_digest must be sha256: followed by 64 "
                "lowercase hex digits; send a digest of the answer, never its text"
            )
        if not self.recorded_by.strip():
            raise ValueError("bead return recorded_by cannot be empty or blank")
        if not self.recorded_at.strip():
            raise ValueError("bead return recorded_at cannot be empty or blank")
        if self.run is not None and not self.run.strip():
            raise ValueError("bead return run cannot be empty or blank")


@dataclass(frozen=True)
class BeadContributionCause:
    """Why an agent's work did not end as done.

    Mirrors ``BeadContributionCauseWire`` in sase-core, which takes full paths
    out of ``text``. ``kind`` stays plain text, so a later version's still loads.
    """

    kind: str
    text: str | None = None


@dataclass(frozen=True)
class BeadContribution:
    """What one follower of a bead did.

    Mirrors ``BeadContributionWire`` in sase-core, which checks the limits. A
    bead holds one per ``agent``. It can arrive after the bead closed, and it
    is not a change that an agent has to read.
    """

    agent: str
    outcome: ContributionOutcome
    summary: str | None = None
    model: str | None = None
    # Absent when the agent was stopped before it started.
    started_at: str | None = None
    finished_at: str | None = None
    tries: int = 1
    refs: tuple[str, ...] = ()
    # How many refs did not fit in ``refs``.
    more_refs: int = 0
    # Event IDs of the changes it was told about and never read.
    unread: tuple[str, ...] = ()
    cause: BeadContributionCause | None = None


#: The named bead closes when the run closes ``done`` with a ``done`` return.
WORKS_ON_CLOSE_WHEN_DONE = "when_done"
#: The named bead stays open however the run ends.
WORKS_ON_CLOSE_NEVER = "never"


@dataclass(frozen=True)
class BeadWorksOn:
    """The bead a run works on. Set when the run is created, never changed.

    Mirrors ``BeadWorksOnWire`` in sase-core. ``close`` stays plain text, so a
    value written by a later version still loads. Ask ``closes_when_done``
    instead of comparing it.
    """

    bead_id: str
    close: str = WORKS_ON_CLOSE_WHEN_DONE

    @property
    def closes_when_done(self) -> bool:
        """Whether the named bead closes with the run. Unknown means no."""
        return self.close == WORKS_ON_CLOSE_WHEN_DONE


@dataclass(frozen=True)
class SnoozeRecord:
    """The wake conditions a snoozed task bead is waiting on.

    Mirrors ``BeadSnoozeWire`` in sase-core. The record exists exactly while
    the status is ``snoozed`` and is cleared on wake, so no flat field can
    drift out of sync with the status.
    """

    until: str
    snoozed_at: str
    snoozed_by: str
    plus_one_target: int | None = None
    plus_one_baseline: int | None = None
    reason: str = ""

    @property
    def plus_ones_remaining(self) -> int | None:
        """Return how many more +1s would wake this bead, if any target."""
        if self.plus_one_target is None:
            return None
        return max(0, self.plus_one_target - (self.plus_one_baseline or 0))

    def validate(self) -> None:
        if not self.snoozed_at.strip():
            raise ValueError("bead snooze snoozed_at cannot be empty or blank")
        if not self.snoozed_by.strip():
            raise ValueError("bead snooze snoozed_by cannot be empty or blank")
        _parse_snooze_timestamp(self.until, "until")
        if self.plus_one_target is not None:
            baseline = self.plus_one_baseline or 0
            if self.plus_one_target <= baseline:
                raise ValueError(
                    "bead snooze plus_one_target must exceed plus_one_baseline: "
                    f"{self.plus_one_target} <= {baseline}"
                )


def _parse_snooze_timestamp(value: str, field_name: str) -> datetime:
    """Parse one snooze timestamp, requiring an explicit UTC offset.

    A snooze is compared against wall-clock time on several surfaces, so an
    offset-less timestamp is rejected rather than silently meaning different
    instants to different readers. This mirrors ``parse_snooze_timestamp`` in
    sase-core, which accepts RFC-3339 with an offset and nothing else.
    """
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(
            f"bead snooze {field_name} must be an RFC-3339 timestamp with an "
            f"offset: {value!r} ({exc})"
        ) from exc
    if parsed.tzinfo is None:
        raise ValueError(
            f"bead snooze {field_name} must be an RFC-3339 timestamp with an "
            f"offset: {value!r} (missing UTC offset)"
        )
    return parsed


@dataclass
class Issue:
    id: str
    title: str
    status: Status = Status.OPEN
    issue_type: IssueType = IssueType.PHASE
    tier: BeadTier | None = None
    parent_id: str | None = None
    owner: str = ""
    assignee: str = ""
    created_at: str = ""
    created_by: str = ""
    updated_at: str = ""
    closed_at: str | None = None
    close_reason: str | None = None
    close_event_id: str | None = None
    close_provenance: BeadCloseProvenance | None = None
    resolution: Resolution | None = None
    completion_failure: BeadCompletionFailure | None = None
    description: str = ""
    notes: list[BeadNote] = field(default_factory=list)
    design: str = ""
    refs: list[str] = field(default_factory=list)
    links: list[BeadLink] = field(default_factory=list)
    plus_one_evidence: list[TaskPlusOneEvidence] = field(default_factory=list)
    close_history: list[CloseRecord] = field(default_factory=list)
    snooze: SnoozeRecord | None = None
    model: str = ""
    size: PhaseSize | None = None
    is_ready_to_work: bool = False
    changespec_name: str = ""
    changespec_bug_id: str = ""
    external_ref: str = ""
    task_type: str = ""
    task_type_fields: dict[str, str] = field(default_factory=dict)
    dependencies: list[Dependency] = field(default_factory=list)
    creation_reason: str = ""
    # Only an epic plan's ``expect_commit: false`` phase clears this; every
    # record without the key (all pre-feature beads) keeps the default.
    expect_commit: bool = True
    # Close-policy stamps from create. Default false; omitted on the wire
    # when false so older fixtures keep their bytes.
    close_requires_return: bool = False
    close_requires_answer: bool = False
    close_on_delegated_child: bool = False
    works_on: BeadWorksOn | None = None
    return_record: BeadReturn | None = None
    contributions: list[BeadContribution] = field(default_factory=list)

    @property
    def patch_name(self) -> str:
        """Canonical alias for the legacy bead ChangeSpec name field."""
        return self.changespec_name

    @patch_name.setter
    def patch_name(self, value: str) -> None:
        self.changespec_name = value

    @property
    def patch_bug_id(self) -> str:
        """Canonical alias for the legacy bead ChangeSpec bug ID field."""
        return self.changespec_bug_id

    @patch_bug_id.setter
    def patch_bug_id(self, value: str) -> None:
        self.changespec_bug_id = value

    @property
    def plus_one_count(self) -> int:
        return len(self.plus_one_evidence)

    @property
    def notes_text(self) -> str:
        """The flattened text projection of the structured note log.

        Reproduces the byte format ``sase bead note`` has always written, so
        search indexes, bead pages, and gate previews keep their bytes.
        """
        from sase.bead.note_codec import notes_text as _notes_text

        return _notes_text(self.notes)

    def validate(self) -> None:
        """Validate issue constraints.

        Raises ValueError if:
        - A phase issue has no parent_id
        - A task issue has a parent_id
        - A non-task issue works on another bead
        - A non-plan issue carries plan-only metadata
        - A plan issue carries phase/task size metadata
        - A non-phase issue opts out of the commit expectation
        - A non-task issue has ready or snoozed status
        - Snooze metadata and snoozed status disagree
        """
        if self.issue_type == IssueType.PHASE and self.parent_id is None:
            raise ValueError("Phase issues must have a parent_id")
        if self.issue_type == IssueType.PHASE and self.tier is not None:
            raise ValueError("Phase issues cannot carry plan tier metadata")
        if self.issue_type == IssueType.TASK and self.parent_id is not None:
            raise ValueError("Task issues cannot have a parent_id")
        if self.issue_type == IssueType.TASK and self.tier is not None:
            raise ValueError("Task issues cannot carry plan tier metadata")
        if self.issue_type != IssueType.TASK and self.works_on is not None:
            raise ValueError("Only task issues can work on another bead")
        if self.issue_type != IssueType.TASK and self.plus_one_evidence:
            raise ValueError("Only task issues can carry +1 evidence")
        reporters: set[str] = set()
        for evidence in self.plus_one_evidence:
            evidence.validate()
            if evidence.reporter in reporters:
                raise ValueError(f"duplicate task +1 reporter: {evidence.reporter}")
            reporters.add(evidence.reporter)
        # close_history is deliberately unrestricted by issue type: plans and
        # phases are reopened by ``sase bead open`` and by epic work preclaims.
        for record in self.close_history:
            record.validate()
        for note in self.notes:
            note.validate()
        if self.issue_type != IssueType.PLAN and self.is_ready_to_work:
            raise ValueError("Only plan issues can be marked is_ready_to_work")
        if self.issue_type == IssueType.PLAN and self.size is not None:
            raise ValueError("Only phase and task issues can carry size metadata")
        if not self.expect_commit and self.issue_type != IssueType.PHASE:
            raise ValueError("Only phase issues can opt out of the commit expectation")
        if self.issue_type != IssueType.PLAN and (
            self.changespec_name or self.changespec_bug_id
        ):
            raise ValueError("Only plan issues can carry Patch metadata")
        if self.status == Status.READY and self.issue_type != IssueType.TASK:
            raise ValueError("Only task issues can have ready status")
        if self.status == Status.SNOOZED and self.issue_type != IssueType.TASK:
            raise ValueError("Only task issues can have snoozed status")
        if self.status == Status.SNOOZED and self.snooze is None:
            raise ValueError("snoozed issues must carry snooze metadata")
        if self.status != Status.SNOOZED and self.snooze is not None:
            raise ValueError("Only snoozed issues can carry snooze metadata")
        if self.snooze is not None:
            self.snooze.validate()
        if self.changespec_bug_id and not self.changespec_name:
            raise ValueError("changespec_bug_id requires changespec_name")
        if self.status != Status.CLOSED and self.resolution is not None:
            raise ValueError("Only closed issues can carry resolution metadata")
        if self.close_event_id is not None and not self.close_event_id.strip():
            raise ValueError("close_event_id cannot be empty or blank")
        if self.close_provenance is not None:
            self.close_provenance.validate()
        if self.completion_failure is not None:
            self.completion_failure.validate()
        if self.issue_type != IssueType.TASK and (
            self.task_type or self.task_type_fields
        ):
            raise ValueError("Only task issues can carry task_type metadata")
        if self.task_type_fields and not self.task_type:
            raise ValueError("task_type_fields requires task_type")
        if self.return_record is not None:
            self.return_record.validate()


@dataclass
class BeadSearchMatch:
    issue: Issue
    matched_fields: list[str]
