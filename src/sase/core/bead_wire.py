"""Wire helpers for the Rust bead read facade."""

from __future__ import annotations

from typing import Any

from sase.bead.close_history_codec import (
    close_history_from_dicts,
    provenance_from_dict,
)
from sase.bead.completion_failure_codec import completion_failure_from_dict
from sase.bead.contribution_codec import contributions_from_list
from sase.bead.note_codec import attachments_from_list, notes_from_data
from sase.bead.return_codec import return_from_dict
from sase.bead.snooze_codec import snooze_from_dict
from sase.bead.model import (
    WORKS_ON_CLOSE_NEVER,
    BeadLink,
    BeadSearchMatch,
    BeadTier,
    BeadWorksOn,
    Dependency,
    Issue,
    IssueType,
    PhaseSize,
    Resolution,
    Status,
    TaskPlusOneEvidence,
)


def status_values(
    statuses: list[Status] | tuple[Status, ...] | None,
) -> list[str] | None:
    if statuses is None:
        return None
    return [
        status.value if isinstance(status, Status) else str(status)
        for status in statuses
    ]


def issue_type_values(
    issue_types: list[IssueType] | tuple[IssueType, ...] | None,
) -> list[str] | None:
    if issue_types is None:
        return None
    return [issue_type_value(issue_type) for issue_type in issue_types]


def tier_values(
    tiers: list[BeadTier] | tuple[BeadTier, ...] | None,
) -> list[str] | None:
    if tiers is None:
        return None
    return [tier_value(tier) for tier in tiers]


def issue_type_value(issue_type: IssueType | str) -> str:
    return issue_type.value if isinstance(issue_type, IssueType) else str(issue_type)


def tier_value(tier: BeadTier | str) -> str:
    return tier.value if isinstance(tier, BeadTier) else str(tier)


def phase_size_value(size: PhaseSize | str) -> str:
    return size.value if isinstance(size, PhaseSize) else str(size)


def _optional_aliased_text(
    data: dict[str, Any],
    canonical_key: str,
    legacy_key: str,
) -> str:
    value = data.get(canonical_key)
    if value is None or value == "":
        value = data.get(legacy_key, "")
    return "" if value is None else str(value)


def issue_from_dict(data: dict[str, Any]) -> Issue:
    return Issue(
        id=str(data["id"]),
        title=str(data["title"]),
        status=Status(str(data.get("status", "open"))),
        issue_type=IssueType(str(data.get("issue_type", "phase"))),
        tier=BeadTier(str(data["tier"])) if data.get("tier") else None,
        parent_id=None if data.get("parent_id") is None else str(data["parent_id"]),
        owner="" if data.get("owner") is None else str(data.get("owner", "")),
        assignee="" if data.get("assignee") is None else str(data.get("assignee", "")),
        created_at=""
        if data.get("created_at") is None
        else str(data.get("created_at", "")),
        created_by=""
        if data.get("created_by") is None
        else str(data.get("created_by", "")),
        updated_at=""
        if data.get("updated_at") is None
        else str(data.get("updated_at", "")),
        closed_at=None if data.get("closed_at") is None else str(data["closed_at"]),
        close_reason=(
            None if data.get("close_reason") is None else str(data["close_reason"])
        ),
        close_event_id=(
            None if data.get("close_event_id") is None else str(data["close_event_id"])
        ),
        close_provenance=provenance_from_dict(data.get("close_provenance")),
        resolution=(
            Resolution(str(data["resolution"])) if data.get("resolution") else None
        ),
        completion_failure=completion_failure_from_dict(data.get("completion_failure")),
        description=(
            "" if data.get("description") is None else str(data.get("description", ""))
        ),
        notes=notes_from_data(
            data.get("notes"),
            fallback_timestamp=""
            if data.get("created_at") is None
            else str(data["created_at"]),
            fallback_author=""
            if data.get("created_by") is None
            else str(data["created_by"]),
        ),
        design="" if data.get("design") is None else str(data.get("design", "")),
        refs=[
            str(reference)
            for reference in data.get("refs") or []
            if reference is not None
        ],
        links=_links_from_data(data.get("links")),
        plus_one_evidence=[
            TaskPlusOneEvidence(
                timestamp=str(evidence.get("timestamp", "")),
                reporter=str(evidence.get("reporter", "")),
                note=str(evidence.get("note", "")),
                refs=tuple(
                    str(reference)
                    for reference in evidence.get("refs") or []
                    if reference is not None
                ),
                observed_since=(
                    None
                    if evidence.get("observed_since") is None
                    else str(evidence.get("observed_since"))
                ),
                attachments=attachments_from_list(evidence.get("attachments")),
            )
            for evidence in data.get("plus_one_evidence") or []
        ],
        close_history=close_history_from_dicts(data.get("close_history")),
        snooze=snooze_from_dict(data.get("snooze")),
        model="" if data.get("model") is None else str(data.get("model", "")),
        size=PhaseSize(str(data["size"])) if data.get("size") else None,
        is_ready_to_work=bool(data.get("is_ready_to_work", False)),
        changespec_name=_optional_aliased_text(data, "patch_name", "changespec_name"),
        changespec_bug_id=_optional_aliased_text(
            data, "patch_bug_id", "changespec_bug_id"
        ),
        external_ref=(
            ""
            if data.get("external_ref") is None
            else str(data.get("external_ref", ""))
        ),
        task_type=""
        if data.get("task_type") is None
        else str(data.get("task_type", "")),
        task_type_fields=_task_type_fields_from_data(data.get("task_type_fields")),
        creation_reason=(
            ""
            if data.get("creation_reason") is None
            else str(data.get("creation_reason", ""))
        ),
        expect_commit=data.get("expect_commit") is not False,
        close_requires_return=bool(data.get("close_requires_return", False)),
        close_requires_answer=bool(data.get("close_requires_answer", False)),
        close_on_delegated_child=bool(data.get("close_on_delegated_child", False)),
        works_on=_works_on_from_data(data.get("works_on")),
        return_record=return_from_dict(data.get("return")),
        contributions=contributions_from_list(data.get("contributions")),
        dependencies=[
            Dependency(
                issue_id=str(dep["issue_id"]),
                depends_on_id=str(dep["depends_on_id"]),
                created_at=""
                if dep.get("created_at") is None
                else str(dep.get("created_at", "")),
                created_by=""
                if dep.get("created_by") is None
                else str(dep.get("created_by", "")),
            )
            for dep in data.get("dependencies", [])
        ],
    )


def _links_from_data(value: object) -> list[BeadLink]:
    if not isinstance(value, list):
        return []
    links: list[BeadLink] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        target_ref = str(item.get("target_ref") or "")
        relation = str(item.get("relation") or "")
        description = str(item.get("description") or "")
        if not target_ref or not relation:
            continue
        try:
            uses = int(item.get("uses", 1))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            uses = 1
        links.append(
            BeadLink(
                target_ref=target_ref,
                relation=relation,
                description=description,
                origin=str(item.get("origin") or "manual"),
                direction=str(item.get("direction") or "out"),
                uses=uses if uses > 0 else 1,
            )
        )
    return links


def _works_on_from_data(value: object) -> BeadWorksOn | None:
    if not isinstance(value, dict) or not value.get("bead_id"):
        return None
    return BeadWorksOn(
        bead_id=str(value["bead_id"]),
        close=str(value.get("close") or WORKS_ON_CLOSE_NEVER),
    )


def _task_type_fields_from_data(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {str(key): "" if item is None else str(item) for key, item in value.items()}


def issues_from_list(items: list[dict[str, Any]]) -> list[Issue]:
    return [issue_from_dict(item) for item in items]


def _search_match_from_dict(data: dict[str, Any]) -> BeadSearchMatch:
    return BeadSearchMatch(
        issue=issue_from_dict(dict(data["issue"])),
        matched_fields=[str(field) for field in data.get("matched_fields", [])],
    )


def search_matches_from_list(items: list[dict[str, Any]]) -> list[BeadSearchMatch]:
    return [_search_match_from_dict(item) for item in items]


__all__ = [
    "issue_from_dict",
    "issue_type_value",
    "issue_type_values",
    "issues_from_list",
    "search_matches_from_list",
    "status_values",
    "tier_value",
    "tier_values",
]
