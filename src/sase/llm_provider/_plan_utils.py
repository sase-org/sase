"""Shared plan utilities for LLM providers."""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from sase.macro.queue_directive import QueueCapacity


@dataclass
class PlanApprovalResult:
    """Result from plan approval flow."""

    action: str  # "approve", "epic", or "feedback"
    plan_file: str
    feedback: str | None = None
    commit_plan: bool = True
    run_coder: bool = True
    coder_prompt: str | None = None
    coder_model: str | None = None
    wait_agents: tuple[str, ...] = ()
    wait_beads: tuple[str, ...] = ()
    wait_hoods: tuple[str, ...] = ()
    wait_turn_agents: tuple[str, ...] = ()
    auto_approved: bool = field(default=False, compare=False)
    epic_launch_owner: Literal["host"] | None = field(default=None, compare=False)
    saved_plan_path: str | None = None
    plan_archive_owner: Literal["host", "none"] | None = field(
        default=None,
        compare=False,
    )
    plan_archive_state: str | None = field(default=None, compare=False)
    plan_archive_protocol: Literal["host_v1", "host_v2"] | None = field(
        default=None,
        compare=False,
    )
    plan_archive_ref: str | None = field(
        default=None,
        compare=False,
    )
    capacity: QueueCapacity | None = None
    weight: float | None = None
    urgency: int | None = None


def add_create_time_frontmatter(
    content: str, create_time: datetime | None = None
) -> str:
    """Add a ``create_time`` field in YAML frontmatter to plan content.

    If the content already has frontmatter (delimited by ``---``), the
    ``create_time`` field is inserted into the existing block.  If a
    ``create_time`` field already exists (e.g. added by an agent), it is
    overwritten to ensure the correct format.  Otherwise a new frontmatter
    section is prepended.

    The datetime is formatted as ``yyyy-mm-dd HH:MM:SS`` in the configured
    timezone (see :func:`sase.core.time.get_timezone`).
    """
    if create_time is None:
        from sase.core.time import get_timezone

        create_time = datetime.now(get_timezone())
    ts = create_time.strftime("%Y-%m-%d %H:%M:%S")

    # Already has frontmatter?
    if content.startswith("---\n"):
        end = content.find("\n---\n", 4)
        if end != -1:
            fm_body = content[4 : end + 1]  # includes trailing \n
            has_status = bool(re.search(r"^status:", fm_body, re.MULTILINE))
            # Overwrite existing create_time field if present.
            if re.search(r"^create_time:", fm_body, re.MULTILINE):
                fm_body = re.sub(
                    r"^create_time:.*$",
                    f"create_time: {ts}",
                    fm_body,
                    flags=re.MULTILINE,
                )
                if not has_status:
                    fm_body += "status: wip\n"
                return f"---\n{fm_body}---\n{content[end + 5 :]}"
            # Insert fields at the end of the frontmatter block.
            extra = f"create_time: {ts}"
            if not has_status:
                extra += "\nstatus: wip"
            return f"---\n{fm_body}{extra}\n---\n{content[end + 5 :]}"

    # No frontmatter — prepend a new block.
    fields = f"create_time: {ts}\nstatus: wip"
    return f"---\n{fields}\n---\n{content}"


def mark_auto_approved_plan_handled(
    plan_file: str, agent_name: str | None, *, action: str | None = None
) -> None:
    """Best-effort: mark PlanApproval actions for this plan handled.

    Matches on the exact plan file plus the running agent's identity so only
    notifications and keyboards tied to this agent/plan are dismissed. Never
    raises.
    """
    try:
        from sase.notifications.pending_actions import (
            mark_plan_approval_auto_handled,
        )

        handled_ids = mark_plan_approval_auto_handled(
            plan_file=plan_file,
            agent_timestamp=os.environ.get("SASE_AGENT_TIMESTAMP"),
            agent_root_timestamp=os.environ.get("SASE_AGENT_ROOT_TIMESTAMP"),
            agent_name=agent_name,
            source="auto_approve",
            action=action,
        )
        from sase.notifications import mark_dismissed

        for notification_id in handled_ids:
            mark_dismissed(notification_id)
    except Exception:
        pass


def _stripped_plan_name(plan_file: str | Path) -> str:
    """Return the sharded proposal name for *plan_file*."""
    name = Path(plan_file).name
    if name.startswith("sase_plan_"):
        name = name[len("sase_plan_") :]
    return name


def _fresh_proposal_destination(name: str) -> Path:
    """Return a non-colliding sharded destination for *name*."""
    from sase.core.paths import find_sharded_file, sharded_path

    # Plan filenames carry no embedded timestamp; shard by now() at write time.
    dest = Path(sharded_path("plans", name))
    if dest.exists() or find_sharded_file("plans", name) is not None:
        dest_path = Path(name)
        stem = dest_path.stem
        suffix = dest_path.suffix
        counter = 1
        while True:
            candidate_name = f"{stem}_{counter}{suffix}"
            candidate = Path(sharded_path("plans", candidate_name))
            if (
                not candidate.exists()
                and find_sharded_file("plans", candidate_name) is None
            ):
                dest = candidate
                break
            counter += 1
    return dest


def _existing_identical_proposal(name: str, digest: bytes) -> Path | None:
    """Return an existing local copy of *name* with identical content."""
    from sase.core.paths import find_sharded_file, sase_subdir

    base = sase_subdir("plans")
    if not base.is_dir():
        return None
    stem = Path(name).stem
    suffix = Path(name).suffix
    candidates = [name]
    counter = 1
    while True:
        candidate_name = f"{stem}_{counter}{suffix}"
        if find_sharded_file("plans", candidate_name) is None:
            break
        candidates.append(candidate_name)
        counter += 1
        if counter > 1000:
            break
    for candidate_name in candidates:
        found = find_sharded_file("plans", candidate_name)
        if found is None:
            continue
        try:
            if Path(found).read_bytes() == digest:
                return Path(found)
        except OSError:
            continue
    return None


def move_plan_to_sase(plan_file: str) -> Path:
    """Move a plan file into a sharded ``~/.sase/plans/YYYYMM/`` location.

    The submitted scratch file is consumed: on a same-filesystem move this is a
    rename, and a cross-filesystem move copies then unlinks the source. The
    ``sase_plan_`` prefix is stripped from the archived name, and the existing
    dedup counter keeps distinct copies when the target basename already exists.
    """
    src = Path(plan_file)
    name = _stripped_plan_name(src)
    dest = _fresh_proposal_destination(name)
    shutil.move(str(src), str(dest))
    return dest


def adopt_plan_into_sase(plan_file: str | Path) -> Path:
    """Copy a scratch plan into ``~/.sase/plans/YYYYMM/`` without consuming it.

    Reuses any existing local copy with byte-identical content so re-running
    on the same scratch maps to the same local plan. The ``sase_plan_``
    prefix is stripped and the dedup counter matches :func:`move_plan_to_sase`.
    The caller's file is never touched.
    """
    src = Path(plan_file).expanduser()
    name = _stripped_plan_name(src)
    digest = src.read_bytes()
    existing = _existing_identical_proposal(name, digest)
    if existing is not None:
        return existing
    dest = _fresh_proposal_destination(name)
    shutil.copy2(str(src), str(dest))
    return dest


def _nonempty_string_tuple(value: object) -> tuple[str, ...]:
    """Return *value* when it is a list of non-empty strings; otherwise ``()``."""
    if not isinstance(value, list):
        return ()
    names: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item:
            return ()
        names.append(item)
    return tuple(names)


def plan_approval_result_from_gate_response(
    bundle_path: Path,
    response: Mapping[str, object],
    *,
    auto_resolved: bool = False,
) -> PlanApprovalResult | None:
    """Project one neutral plan-gate response into the runner contract."""
    from sase.plan_gate import original_plan_file_from_bundle
    from sase.plan_gate import translate_plan_gate_response

    reviewed_plan = original_plan_file_from_bundle(bundle_path) or (
        bundle_path / "plan.md"
    )
    response_data = translate_plan_gate_response(bundle_path, response)
    action = response_data.get("action")
    if action in ("approve", "epic", "commit"):
        raw_commit = response_data.get("commit_plan")
        commit_plan = raw_commit if isinstance(raw_commit, bool) else True
        raw_run = response_data.get("run_coder")
        run_coder = raw_run if isinstance(raw_run, bool) else True
        raw_prompt = response_data.get("coder_prompt")
        coder_prompt = (
            raw_prompt.strip() or None if isinstance(raw_prompt, str) else None
        )
        raw_model = response_data.get("coder_model")
        coder_model = raw_model.strip() or None if isinstance(raw_model, str) else None
        epic_launch_owner: Literal["host"] | None = None
        if action == "epic" and response_data.get("epic_launch_owner") == "host":
            epic_launch_owner = "host"
        if action == "commit":
            action = "approve"
            run_coder = False
        raw_saved = response_data.get("saved_plan_path")
        saved_plan_path = (
            raw_saved.strip() or None if isinstance(raw_saved, str) else None
        )
        raw_archive_owner = response_data.get("plan_archive_owner")
        plan_archive_owner: Literal["host", "none"] | None
        if raw_archive_owner == "host":
            plan_archive_owner = "host"
        elif raw_archive_owner == "none":
            plan_archive_owner = "none"
        else:
            plan_archive_owner = None
        raw_archive_state = response_data.get("plan_archive_state")
        plan_archive_state = (
            raw_archive_state.strip() or None
            if isinstance(raw_archive_state, str)
            else None
        )
        raw_archive_protocol = response_data.get("plan_archive_protocol")
        plan_archive_protocol: Literal["host_v1", "host_v2"] | None
        if raw_archive_protocol == "host_v1":
            plan_archive_protocol = "host_v1"
        elif raw_archive_protocol == "host_v2":
            plan_archive_protocol = "host_v2"
        else:
            plan_archive_protocol = None
        raw_archive_ref = response_data.get("plan_archive_ref")
        plan_archive_ref = (
            raw_archive_ref.strip() or None
            if isinstance(raw_archive_ref, str)
            else None
        )
        wait_agents = _nonempty_string_tuple(response_data.get("wait_agents"))
        wait_beads = _nonempty_string_tuple(response_data.get("wait_beads"))
        wait_hoods = _nonempty_string_tuple(response_data.get("wait_hoods"))
        wait_turn_agents = _nonempty_string_tuple(response_data.get("wait_turn_agents"))
        from sase._plan_gate_shared import (
            plan_gate_optional_weight,
            read_plan_gate_capacity,
            read_plan_gate_urgency,
        )

        return PlanApprovalResult(
            action=action,
            plan_file=str(reviewed_plan),
            commit_plan=commit_plan,
            run_coder=run_coder,
            coder_prompt=coder_prompt,
            coder_model=coder_model,
            wait_agents=wait_agents,
            wait_beads=wait_beads,
            wait_hoods=wait_hoods,
            wait_turn_agents=wait_turn_agents,
            capacity=read_plan_gate_capacity(response_data.get("capacity")),
            weight=plan_gate_optional_weight(response_data.get("weight")),
            urgency=read_plan_gate_urgency(response_data.get("urgency")),
            auto_approved=auto_resolved,
            epic_launch_owner=epic_launch_owner,
            saved_plan_path=saved_plan_path,
            plan_archive_owner=plan_archive_owner,
            plan_archive_state=plan_archive_state,
            plan_archive_protocol=plan_archive_protocol,
            plan_archive_ref=plan_archive_ref,
        )
    feedback = response_data.get("feedback")
    if isinstance(feedback, str) and feedback:
        return PlanApprovalResult(
            action="feedback",
            plan_file=str(reviewed_plan),
            feedback=feedback,
            auto_approved=auto_resolved,
        )
    return None
