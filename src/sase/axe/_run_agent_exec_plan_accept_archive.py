"""Archive-protocol validation for accepted-plan approval responses."""

from __future__ import annotations

from pathlib import Path
from typing import Any


class PlanArchiveProtocolError(RuntimeError):
    """Raised when a current approval response cannot identify its archive."""


def validate_current_archive_protocol(
    plan_result: Any,
    published_plan_path: Path | None,
) -> str | None:
    """Return the host-archived plan reference, or ``None`` for older protocols.

    Raises :class:`PlanArchiveProtocolError` when a current response does not
    identify the archive it claims to have published.
    """
    if plan_result.action == "epic" or not plan_result.commit_plan:
        return None
    protocol = getattr(plan_result, "plan_archive_protocol", None)
    if protocol == "host_v2":
        return _validate_host_v2_archive_ref(plan_result)
    if protocol != "host_v1":
        return None
    owner = getattr(plan_result, "plan_archive_owner", None)
    state = getattr(plan_result, "plan_archive_state", None)
    if owner != "host" or state != "archived" or published_plan_path is None:
        raise PlanArchiveProtocolError(
            "current plan approval response committed the plan but did not "
            "publish a verified host-owned saved_plan_path"
        )
    return None


def _validate_host_v2_archive_ref(plan_result: Any) -> str:
    owner = getattr(plan_result, "plan_archive_owner", None)
    state = getattr(plan_result, "plan_archive_state", None)
    raw_ref = getattr(plan_result, "plan_archive_ref", None)
    if owner != "host" or state != "archived":
        raise PlanArchiveProtocolError(
            "current plan approval response committed the plan but did not "
            "publish a verified host-owned plan_archive_ref"
        )
    if not isinstance(raw_ref, str) or not raw_ref.strip():
        raise PlanArchiveProtocolError(
            "current plan approval response committed the plan but did not "
            "publish a non-empty plan_archive_ref"
        )
    archive_ref = raw_ref.strip()
    try:
        from sase.sdd.plan_refs import PLAN_REFERENCE_KIND, parse_plan_reference

        parsed = parse_plan_reference(archive_ref)
    except Exception as exc:
        raise PlanArchiveProtocolError(
            f"plan_archive_ref is not a valid canonical plan reference: {archive_ref}"
        ) from exc
    if (
        parsed.kind != PLAN_REFERENCE_KIND
        or parsed.legacy
        or parsed.rendered != archive_ref
    ):
        raise PlanArchiveProtocolError(
            f"plan_archive_ref is not a canonical non-legacy plan reference: "
            f"{archive_ref}"
        )
    return parsed.rendered


def validate_saved_plan_path(saved_plan_path: Path, sdd_store: Any) -> Path:
    """Return the resolved published plan path inside the store's plans root."""
    path = saved_plan_path.expanduser().resolve(strict=False)
    if not path.is_file():
        raise PlanArchiveProtocolError(
            f"saved_plan_path does not exist: {saved_plan_path}"
        )
    plans_root = sdd_store.kind_root("plans").expanduser().resolve(strict=False)
    try:
        path.relative_to(plans_root)
    except ValueError as exc:
        raise PlanArchiveProtocolError(
            f"saved_plan_path is outside the resolved plans store: {saved_plan_path}"
        ) from exc
    return path
