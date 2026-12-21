"""Replay prompts, wait-graph rewrites, and launch descriptors for ordinary recovery."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


def replay_prompt(
    member: Mapping[str, Any], manifest: Mapping[str, Any]
) -> tuple[str, str | None, int | str | None]:
    prompt = str(member.get("prompt") or "")
    members = [
        item for item in manifest.get("members", []) if isinstance(item, Mapping)
    ]
    names_by_index: dict[int, str] = {}
    names_by_id: dict[str, str] = {}
    for item in members:
        agent_name = str(item.get("agent_name") or "")
        source_index = item.get("source_index")
        if (
            isinstance(source_index, int)
            and not isinstance(source_index, bool)
            and agent_name
        ):
            names_by_index[source_index] = agent_name
        item_proposal_id = item.get("proposal_id")
        if isinstance(item_proposal_id, str) and item_proposal_id and agent_name:
            names_by_id[item_proposal_id] = agent_name
    original_ref = _stored_wait_ref(member, members)
    effective_ref = _effective_wait_ref(member, members)
    original_wait_name = _resolve_wait_to_name(
        original_ref, names_by_index, names_by_id
    )
    wait_name = _resolve_wait_to_name(effective_ref, names_by_index, names_by_id)
    if wait_name != original_wait_name:
        prompt = _rewrite_wait_line(member, prompt, original_wait_name, wait_name)
    if str(member.get("launch_role") or "") == "declare":
        prompt = _rewrite_declare_as_join(member, prompt)
    return prompt, wait_name, effective_ref


def _stored_wait_ref(
    member: Mapping[str, Any], ordered_members: Sequence[Mapping[str, Any]]
) -> int | str | None:
    ref = member.get("wait_on")
    if isinstance(ref, bool):
        return None
    if isinstance(ref, int):
        if 0 <= ref < len(ordered_members):
            target = ordered_members[ref]
            source_index = target.get("source_index")
            if isinstance(source_index, int) and not isinstance(source_index, bool):
                return source_index
        return None
    if isinstance(ref, str) and ref:
        return ref
    return None


def _effective_wait_ref(
    member: Mapping[str, Any], ordered_members: Sequence[Mapping[str, Any]]
) -> int | str | None:
    members = list(ordered_members)
    indices_by_id: dict[str, int] = {}
    for item in members:
        item_proposal_id = item.get("proposal_id")
        source_index = item.get("source_index")
        if (
            isinstance(item_proposal_id, str)
            and item_proposal_id
            and isinstance(source_index, int)
            and not isinstance(source_index, bool)
        ):
            indices_by_id.setdefault(item_proposal_id, source_index)
    skipped: set[int] = set()
    for item in members:
        if str(item.get("status") or "") != "skipped":
            continue
        source_index = item.get("source_index")
        if isinstance(source_index, int) and not isinstance(source_index, bool):
            skipped.add(source_index)
    effective_by_source: dict[int, int | str | None] = {}
    for item in members:
        source_index = item.get("source_index")
        if not isinstance(source_index, int) or isinstance(source_index, bool):
            continue
        ref = _stored_wait_ref(item, members)
        dependency: int | None = None
        if isinstance(ref, int) and not isinstance(ref, bool):
            dependency = ref
        elif isinstance(ref, str) and ref:
            dependency = indices_by_id.get(ref)
        if dependency is not None and dependency in skipped:
            effective_by_source[source_index] = effective_by_source.get(dependency, ref)
        else:
            effective_by_source[source_index] = ref
    source_index = member.get("source_index")
    if isinstance(source_index, int) and not isinstance(source_index, bool):
        return effective_by_source.get(source_index, _stored_wait_ref(member, members))
    return _stored_wait_ref(member, members)


def _resolve_wait_to_name(
    ref: int | str | None,
    names_by_index: Mapping[int, str],
    names_by_id: Mapping[str, str],
) -> str | None:
    if ref is None:
        return None
    try:
        from sase.axe.chop_proposal_models import resolve_wait_name

        return resolve_wait_name(ref, names_by_index, names_by_id)
    except KeyError:
        return None
    except Exception:
        return None


def _rewrite_wait_line(
    member: Mapping[str, Any],
    prompt: str,
    original_wait_name: str | None,
    new_wait_name: str | None,
) -> str:
    lines = prompt.split("\n")
    id_lines = 2 if str(member.get("launch_role") or "") == "declare" else 1
    header = 1 + id_lines
    if member.get("model"):
        header += 1
    if member.get("effort"):
        header += 1
    if len(lines) <= header:
        return prompt
    if not lines[0].startswith("#"):
        return prompt
    for offset in range(1, 1 + id_lines):
        if not lines[offset].startswith("%id"):
            return prompt
    if lines[header].startswith("%queue("):
        header += 1
        if len(lines) <= header:
            return prompt
    if original_wait_name is not None:
        if not lines[header].startswith("%wait:"):
            return prompt
        if new_wait_name is None:
            del lines[header]
        else:
            lines[header] = f"%wait:{new_wait_name}"
    elif new_wait_name is not None:
        lines.insert(header, f"%wait:{new_wait_name}")
    else:
        return prompt
    return "\n".join(lines)


def _rewrite_declare_as_join(member: Mapping[str, Any], prompt: str) -> str:
    clan = member.get("clan")
    agent_name = str(member.get("agent_name") or "")
    if (
        not isinstance(clan, str)
        or not clan
        or not agent_name.startswith(f"{clan}.")
        or len(agent_name) <= len(clan) + 1
    ):
        return prompt
    lines = prompt.split("\n")
    if len(lines) < 3 or not lines[0].startswith("#"):
        return prompt
    if not lines[2].startswith("%clan("):
        return prompt
    member_id = agent_name[len(clan) + 1 :]
    lines[2] = f"%id({member_id}, clan={clan})"
    return "\n".join(lines)


def resumed_launch_descriptor(
    member: Mapping[str, Any],
    record: Any,
    wait_name: str | None,
    effective_ref: int | str | None = None,
) -> dict[str, Any] | None:
    try:
        result = getattr(record, "result", None)
        payload = result if result is not None else record
        pid = getattr(payload, "pid", None)
        if not isinstance(pid, int) or isinstance(pid, bool):
            return None
        source_index = member.get("source_index")
        proposal_id = member.get("proposal_id")
        agent_name = str(
            getattr(payload, "agent_name", "") or member.get("agent_name") or ""
        )
        if not agent_name:
            return None
        clan = member.get("clan")
        clan_name = clan if isinstance(clan, str) and clan else None
        member_id: str | None = None
        if clan_name is not None and agent_name.startswith(f"{clan_name}."):
            member_id = agent_name[len(clan_name) + 1 :] or None
        try:
            from sase.core.process_identity import process_identity_token

            identity = process_identity_token(pid)
        except Exception:
            identity = ""
        timestamp = str(getattr(payload, "timestamp", "") or "")
        artifacts_timestamp = str(
            getattr(payload, "artifacts_timestamp", "") or ""
        ).strip()
        if not artifacts_timestamp:
            try:
                from sase.artifacts import convert_timestamp_to_artifacts_format

                artifacts_timestamp = (
                    convert_timestamp_to_artifacts_format(timestamp)
                    if timestamp
                    else ""
                )
            except Exception:
                artifacts_timestamp = ""
        try:
            workspace_num = int(getattr(payload, "workspace_num", 0) or 0)
        except (TypeError, ValueError):
            workspace_num = 0
        descriptor: dict[str, Any] = {
            "index": source_index,
            "id": proposal_id if isinstance(proposal_id, str) else None,
            "agent_name": agent_name,
            "clan": clan_name,
            "member_id": member_id,
            "pid": pid,
            "process_identity": identity,
            "workspace": str(member.get("workspace") or ""),
            "workspace_num": workspace_num,
            "workspace_dir": str(getattr(payload, "workspace_dir", "") or ""),
            "project_name": str(getattr(payload, "project_name", "") or ""),
            "workflow_name": str(getattr(payload, "workflow_name", "") or ""),
            "patch_name": str(getattr(payload, "cl_name", "") or ""),
            "cl_name": str(getattr(payload, "cl_name", "") or ""),
            "timestamp": timestamp,
            "artifacts_timestamp": artifacts_timestamp,
            "artifacts_dir": str(getattr(payload, "artifacts_dir", "") or ""),
            "dedupe_key": member.get("dedupe_key"),
            "wait_on": effective_ref,
            "wait_name": wait_name,
        }
        return descriptor
    except Exception:
        return None
