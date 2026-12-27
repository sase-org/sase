"""Create/update mutation operations for :class:`sase.bead.project.BeadProject`."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any

from sase.bead._project_mutations_shared import combine_mutation_outcomes
from sase.bead.model import BeadTier, BeadWorksOn, Issue, IssueType, PhaseSize

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence


_NOTE_HEADER_RE = re.compile(r"^\[[^\]\n]+ · [^\]\n]+\] ")
_TASK_TYPE_IS_IMMUTABLE = (
    "task_type is immutable; close this bead and recreate it with -T 'task(<slug>)'"
)
#: Writers that may change the fields a task type marks ``mutable``.
_FIELD_EDIT_ORIGINS = frozenset({"bridge", "host"})


class BeadProjectMutationCrudMixin:
    """Rust-backed create/update methods for ``BeadProject``."""

    beads_dir: Path
    _current_time: Callable[[], str]
    _ensure_store_config: Callable[[], None]
    _last_prefix_repair: tuple[str, str] | None
    _record_mutation_outcome: Callable[[dict[str, object]], None]
    _refresh_config_after_mutation: Callable[[], None]
    _repair_stale_key_prefix: Callable[[], None]

    if TYPE_CHECKING:

        def show(self, issue_id: str) -> Issue: ...

    def create(
        self,
        title: str,
        issue_type: IssueType,
        parent_id: str | None = None,
        *,
        description: str = "",
        notes: str = "",
        initial_attachments: Sequence[Mapping[str, Any]] | None = None,
        design: str = "",
        refs: list[str] | tuple[str, ...] = (),
        assignee: str = "",
        tier: BeadTier | str | None = None,
        patch_name: str | int | None = None,
        patch_bug_id: str | int | None = None,
        changespec_name: str | int | None = "",
        changespec_bug_id: str | int | None = "",
        external_ref: str | int | None = "",
        model: str = "",
        size: PhaseSize | str | None = None,
        created_by: str | None = None,
        task_type: str = "",
        task_type_fields: dict[str, str] | None = None,
        creation_reason: str | None = None,
        expect_commit: bool | None = None,
        close_requires_answer: bool | None = None,
        works_on: BeadWorksOn | None = None,
    ) -> Issue:
        """Create a new issue.

        If *parent_id* is provided the new issue ID is hierarchical:
        ``<parent_id>.<N>`` where *N* is the next available integer.
        Otherwise the global counter-based ID generator is used.

        *close_requires_answer* makes a ``done`` close need an answer
        receipt on the bead's return. Whoever sets it must put the command
        that writes the answer in *description*, because the refusal points
        there.

        *works_on* makes the new task a run on another task bead in this
        store. It does not block that bead: add the dependency separately.
        """
        from sase.core import bead_mutation_facade as rust_beads
        from sase.core.bead_mutation_facade import (
            IncompatibleBeadCreateBindingError,
            bead_create_supports_initial_attachments,
            require_bead_create_works_on,
        )
        from sase.task_types.fields import (
            close_on_delegated_child_for_slug,
            close_requires_return_for_slug,
        )

        if initial_attachments and not bead_create_supports_initial_attachments():
            raise IncompatibleBeadCreateBindingError(
                "sase_core_rs bead_create does not support initial_attachments; "
                "upgrade sase-core-rs or rebuild with `just install-venv`."
            )
        if works_on is not None:
            require_bead_create_works_on()

        self._last_prefix_repair = None
        # The create binding resolves a raw parent ID inside its locked
        # load (and reports a missing parent exactly as the old caller-side
        # pre-resolve did), so no pre-read happens here.
        if parent_id is None:
            self._ensure_store_config()
            self._repair_stale_key_prefix()
        # Derive close-policy stamps from the resolved registry record
        # without agent-creatable authorization: the bridge creates stamped
        # types programmatically, and closing reads only these stamps.
        close_requires_return: bool | None = None
        close_on_delegated_child: bool | None = None
        if issue_type == IssueType.TASK and task_type:
            if close_requires_return_for_slug(task_type):
                close_requires_return = True
            if close_on_delegated_child_for_slug(task_type):
                close_on_delegated_child = True
        issue, outcome = rust_beads.create(
            self.beads_dir,
            title=title,
            issue_type=issue_type,
            tier=tier,
            parent_id=parent_id,
            description=description,
            notes=notes,
            initial_attachments=initial_attachments,
            design=design,
            refs=refs,
            assignee=assignee,
            patch_name=patch_name,
            patch_bug_id=patch_bug_id,
            changespec_name=changespec_name,
            changespec_bug_id=changespec_bug_id,
            external_ref=external_ref,
            model=model,
            size=size,
            created_by=created_by,
            task_type=task_type,
            task_type_fields=task_type_fields or {},
            creation_reason=creation_reason,
            expect_commit=expect_commit,
            close_requires_return=close_requires_return,
            close_requires_answer=close_requires_answer,
            close_on_delegated_child=close_on_delegated_child,
            works_on=works_on,
            now=self._current_time(),
        )
        self._record_mutation_outcome(outcome)
        self._refresh_config_after_mutation()
        return issue

    def update(self, issue_id: str, **fields: Any) -> Issue:
        """Update fields on an issue.

        Raw IDs pass straight into the Rust mutation, which resolves them
        inside its locked load. A pre-mutation read happens only when the
        fields need the old issue (Python-side validation or a ``notes``
        entry derived from current notes text).
        """
        if "is_ready_to_work" in fields:
            raise ValueError(
                "is_ready_to_work cannot be set via update(); "
                "use mark_ready_to_work() instead."
            )
        from sase.core import bead_mutation_facade as rust_beads

        notes_update = fields.pop("notes", None)
        fields = _normalize_patch_fields(fields)
        old_issue: Issue | None = None
        if notes_update is not None or _fields_need_old_issue(fields):
            try:
                old_issue = self.show(issue_id)
            except KeyError:
                old_issue = None
            if old_issue is not None:
                _validate_issue_update(old_issue, fields)
        outcomes: list[dict[str, object]] = []
        now = self._current_time()
        if fields:
            issue, outcome = rust_beads.update(
                self.beads_dir, issue_id, **fields, now=now
            )
            outcomes.append(outcome)
        else:
            issue = old_issue if old_issue is not None else self.show(issue_id)
        if notes_update is not None:
            entry = _note_append_entry(issue.notes_text, notes_update)
            if entry is not None:
                issue, outcome = rust_beads.append_note(
                    self.beads_dir,
                    issue_id,
                    entry,
                    now=now,
                )
                outcomes.append(outcome)
        self._record_mutation_outcome(combine_mutation_outcomes("update", outcomes))
        self._refresh_config_after_mutation()
        return issue

    def update_many(self, issue_ids: list[str], **fields: Any) -> list[Issue]:
        """Apply the same field changes to multiple issues in one mutation.

        Raw IDs pass straight into the Rust mutation, which resolves (and
        dedupes after resolution) inside its locked load. Pre-batch reads
        happen only when the fields need old issues: Python-side validation
        or a ``notes`` entry derived from current notes text. Existence and
        ambiguity stay authoritative in the mutation, so an unknown ID or
        an invalid field value still leaves every named issue untouched.
        """
        if "is_ready_to_work" in fields:
            raise ValueError(
                "is_ready_to_work cannot be set via update(); "
                "use mark_ready_to_work() instead."
            )
        from sase.core import bead_mutation_facade as rust_beads

        raw_ids = list(issue_ids)
        notes_update = fields.pop("notes", None)
        normalized_fields = _normalize_patch_fields(fields)
        old_issues: dict[str, Issue] = {}
        if notes_update is not None or _fields_need_old_issue(normalized_fields):
            for raw_id in dict.fromkeys(raw_ids):
                try:
                    old_issue: Issue | None = self.show(raw_id)
                except KeyError:
                    old_issue = None
                if old_issue is not None:
                    old_issues[raw_id] = old_issue
            for raw_id, old_issue in old_issues.items():
                _validate_issue_update(old_issue, normalized_fields)
        outcomes: list[dict[str, object]] = []
        now = self._current_time()
        requested_ids = list(raw_ids)
        if normalized_fields:
            issues, outcome = rust_beads.update_many(
                self.beads_dir,
                raw_ids,
                **normalized_fields,
                now=now,
            )
            outcomes.append(outcome)
            requested_ids = _outcome_requested_ids(outcome, raw_ids)
            issue_by_id = {issue.id: issue for issue in issues}
        else:
            issue_by_id = {}
            requested_ids = []
            for raw_id in raw_ids:
                shown = (
                    old_issues[raw_id] if raw_id in old_issues else self.show(raw_id)
                )
                requested_ids.append(shown.id)
                issue_by_id[shown.id] = shown
        if notes_update is not None:
            for raw_id, resolved_id in zip(raw_ids, requested_ids, strict=True):
                issue = issue_by_id[resolved_id]
                entry = _note_append_entry(issue.notes_text, notes_update)
                if entry is None:
                    continue
                issue, outcome = rust_beads.append_note(
                    self.beads_dir,
                    resolved_id,
                    entry,
                    now=now,
                )
                outcomes.append(outcome)
                issue_by_id[resolved_id] = issue
        issues = [issue_by_id[resolved_id] for resolved_id in requested_ids]
        self._record_mutation_outcome(combine_mutation_outcomes("update", outcomes))
        self._refresh_config_after_mutation()
        return issues


def _fields_need_old_issue(fields: dict[str, Any]) -> bool:
    """Report whether update validation needs the pre-mutation issues.

    Only task-type, flag-threshold, and patch-identity field updates
    validate against the old issue; every other field updates without a
    pre-read.
    """
    return any(
        key in fields
        for key in (
            "task_type",
            "task_type_fields",
            "changespec_name",
            "changespec_bug_id",
        )
    )


def _outcome_requested_ids(
    outcome: dict[str, object],
    raw_ids: list[str],
) -> list[str]:
    """Map mutation inputs onto resolved IDs in request order.

    The mutation resolves raw IDs inside its locked load and reports the
    request-order resolution (with duplicates) in the outcome, so callers
    align results without a second read. Falls back to the raw IDs when an
    older core omits the field (full IDs are already canonical).
    """
    values = outcome.get("requested_issue_ids")
    if isinstance(values, list) and len(values) == len(raw_ids):
        return [str(value) for value in values]
    return list(raw_ids)


def _normalize_notes_text(value: object) -> str:
    return str(value).replace("\r\n", "\n").replace("\r", "\n").strip()


def _notes_body_projection(value: str) -> str:
    paragraphs = [item.strip() for item in re.split(r"\n{2,}", value) if item.strip()]
    return "\n\n".join(
        _NOTE_HEADER_RE.sub("", paragraph, count=1) for paragraph in paragraphs
    )


def _note_append_entry(current_notes: str, requested_notes: object) -> str | None:
    requested = _normalize_notes_text(requested_notes)
    current = _normalize_notes_text(current_notes)
    if not requested:
        if current:
            raise ValueError(
                "notes cannot be replaced via update(); use append_note() instead."
            )
        return None
    if not current:
        return requested
    for baseline in (current, _notes_body_projection(current)):
        if requested == baseline:
            return None
        if requested.startswith(baseline):
            suffix = requested[len(baseline) :].strip()
            return suffix or None
    return requested


def _optional_text(value: str | int | None) -> str:
    return "" if value is None else str(value)


def _validate_task_type_fields_update(issue: Issue, raw: object) -> None:
    """Allow a flag's thresholds, or a bridge's or the host's ``mutable`` fields.

    The new map replaces the old one, so it has to be complete.
    """
    from sase.bead.changes.origin import resolve_bead_event_origin
    from sase.bead.flag_fields import is_flag_task_bead

    is_flag = is_flag_task_bead(issue)
    if not is_flag and (
        not issue.task_type or resolve_bead_event_origin() not in _FIELD_EDIT_ORIGINS
    ):
        raise ValueError(_TASK_TYPE_IS_IMMUTABLE)
    if not isinstance(raw, dict):
        raise ValueError("task_type_fields must be a mapping")
    if is_flag:
        _validate_flag_threshold_field_update(issue, raw)
        return
    from sase.task_types.fields import check_task_type_field_edit

    check_task_type_field_edit(issue.task_type, issue.task_type_fields, raw)


def _validate_flag_threshold_field_update(issue: Issue, raw: dict[Any, Any]) -> None:
    """Allow only the two data-role flag thresholds to change on a flag task."""
    new_fields = {str(key): str(value) for key, value in raw.items()}
    allowed = {"remove_by_date", "remove_by_release"}
    old_rest = {
        key: value
        for key, value in issue.task_type_fields.items()
        if key not in allowed
    }
    new_rest = {key: value for key, value in new_fields.items() if key not in allowed}
    if old_rest != new_rest:
        raise ValueError(
            "only remove_by_date and remove_by_release can be updated on a flag bead"
        )
    if "remove_by_date" not in new_fields or "remove_by_release" not in new_fields:
        raise ValueError(
            "flag threshold update requires remove_by_date and remove_by_release"
        )


def _normalize_patch_fields(
    fields: dict[str, Any],
) -> dict[str, Any]:
    normalized = dict(fields)
    for canonical_name, legacy_name in (
        ("patch_name", "changespec_name"),
        ("patch_bug_id", "changespec_bug_id"),
    ):
        canonical_value = normalized.pop(canonical_name, None)
        if canonical_value is None:
            continue
        legacy_value = _optional_text(normalized.get(legacy_name))
        canonical_text = _optional_text(canonical_value)
        if canonical_text and legacy_value and canonical_text != legacy_value:
            raise ValueError(f"{canonical_name} conflicts with {legacy_name}")
        normalized[legacy_name] = canonical_text or legacy_value
    for name in ("changespec_name", "changespec_bug_id", "external_ref"):
        if name in normalized:
            normalized[name] = _optional_text(normalized[name])
    return normalized


def _validate_issue_update(issue: Issue, fields: dict[str, Any]) -> None:
    if "task_type" in fields:
        raise ValueError(_TASK_TYPE_IS_IMMUTABLE)
    if "task_type_fields" in fields:
        _validate_task_type_fields_update(issue, fields["task_type_fields"])
    if "changespec_name" not in fields and "changespec_bug_id" not in fields:
        return
    candidate = replace(
        issue,
        changespec_name=(
            _optional_text(fields["changespec_name"])
            if "changespec_name" in fields
            else issue.changespec_name
        ),
        changespec_bug_id=(
            _optional_text(fields["changespec_bug_id"])
            if "changespec_bug_id" in fields
            else issue.changespec_bug_id
        ),
    )
    candidate.validate()
