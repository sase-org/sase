"""Top-level fork-source orchestration for named-agent chat resolution."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
import os
from pathlib import Path

from sase.agent.names import (
    AgentSession,
    AgentSessionMember,
    find_agent_clan,
    find_agent_session,
    find_agent_session_by_member_artifact_dir,
    find_agent_session_by_root_artifact_dir,
    resolve_resume_agent_name,
)
from sase.agent.fork_waits import fork_source_follows_promotion
from sase.agent.names._lookup_artifacts import is_success_outcome, meta_parent_timestamp
from sase.core.dismissed_agent_completion import FAILURE_OUTCOMES
from sase.monitor_state import is_real_monitor_member
from sase.procs import ProcRefError, read_procs, resolve_proc_ref
from sase.scripts._agent_chat_from_name_common import (
    completed_response_path,
    find_agent_session_member,
    json_string,
    normalize_name,
    read_json_dict,
    resolve_clan_tribe,
    resolve_default_agent_name,
    validate_readable_transcript,
)
from sase.scripts._agent_chat_from_name_failure import failed_agent_fork_source
from sase.scripts._agent_chat_from_name_agent_session import (
    resolve_agent_session_member_shell,
)
from sase.scripts._agent_chat_from_name_models import (
    ForkClanMemberSource,
    ForkExcludedAgentSessionMember,
    ForkAgentSessionMemberSource,
    ForkSource,
)
from sase.scripts._agent_chat_from_name_monitor import resolve_monitor_fork_source
from sase.scripts._agent_chat_from_name_resume import resolve_agent_chat_path
from sase.scripts._agent_chat_from_name_tribe import resolve_tribe_fork_source
from sase.scripts._fork_proc_sources import proc_info_from_proc


def resolve_agent_chat_sources(
    names: Sequence[str],
    *,
    target: str | None = None,
) -> list[ForkSource]:
    """Resolve and validate every requested parent as one atomic operation."""
    requested_names: list[str | None] = list(names) or [None]
    bound_records = _bound_fork_records()
    sources: list[ForkSource] = []
    errors: list[str] = []
    first_parent_by_text: dict[str, int] = {}

    for index, requested_name in enumerate(requested_names, start=1):
        label = requested_name or "<default>"
        if requested_name is not None:
            parent_text = requested_name.strip()
            previous_index = first_parent_by_text.get(parent_text)
            if previous_index is not None:
                errors.append(
                    f"parent {index} ({label}): repeated parent argument "
                    f"{parent_text!r} (already requested as parent "
                    f"{previous_index})"
                )
            else:
                first_parent_by_text[parent_text] = index
        try:
            resolved_name = normalize_name(requested_name)
            if resolved_name is None:
                resolved_name = resolve_default_agent_name()
            bound_record = _record_for_requested_name(
                requested_name or resolved_name,
                bound_records,
            )
            if (
                bound_record is None
                and requested_name is not None
                and requested_name != resolved_name
            ):
                bound_record = _record_for_requested_name(resolved_name, bound_records)
            source = _resolve_fork_source(
                resolved_name,
                bound_record=bound_record,
                target=target,
            )
        except (OSError, RuntimeError, ValueError) as exc:
            errors.append(f"parent {index} ({label}): {exc}")
        else:
            sources.append(source)

    if errors:
        raise RuntimeError("Invalid fork parents:\n- " + "\n- ".join(errors))
    return _coalesce_fork_sources(sources)


def _coalesce_fork_sources(sources: Sequence[ForkSource]) -> list[ForkSource]:
    """Keep each canonical transcript or proc once in stable parent/member order.

    Identity is the canonical chat/artifact path for an agent turn and the
    durable proc ID for a proc or monitor turn. A transcript-less entry (a
    failed agent with no saved chat, or a proc source missing its info) never
    claims an identity, so two such entries are never mistakenly coalesced
    together.
    """
    coalesced: list[ForkSource] = []
    seen_identities: set[tuple[str, str]] = set()

    def claim(identity: tuple[str, str] | None) -> bool:
        if identity is None:
            return True
        if identity in seen_identities:
            return False
        seen_identities.add(identity)
        return True

    for source in sources:
        if source.kind in ("agent", "proc"):
            if not claim(_source_identity(source)):
                continue
            coalesced.append(source)
            continue

        unique_members: list[ForkClanMemberSource | ForkAgentSessionMemberSource] = []
        for member in source.members:
            if not claim(_member_identity(member)):
                continue
            unique_members.append(member)

        if not unique_members:
            continue
        coalesced.append(
            replace(
                source,
                path=unique_members[-1].path,
                members=tuple(unique_members),
            )
        )

    return coalesced


def _source_identity(source: ForkSource) -> tuple[str, str] | None:
    if source.kind == "proc":
        if source.proc is None:
            return None
        return ("proc", source.proc.proc_id)
    if not source.path:
        return None
    return ("path", str(_canonical_transcript_path(source.path)))


def _member_identity(
    member: ForkClanMemberSource | ForkAgentSessionMemberSource,
) -> tuple[str, str] | None:
    if isinstance(member, ForkAgentSessionMemberSource) and member.kind == "proc":
        if member.proc is None:
            return None
        return ("proc", member.proc.proc_id)
    if not member.path:
        return None
    return ("path", str(_canonical_transcript_path(member.path)))


def _canonical_transcript_path(path: str) -> Path:
    return Path(path).expanduser().resolve(strict=False)


def _resolve_fork_source(
    name: str,
    *,
    bound_record: dict[str, object] | None = None,
    target: str | None = None,
) -> ForkSource:
    """Resolve *name* to an agent, agent session, or complete clan source.

    Tribe-reference recognition stays syntactic here (``@`` prefix only): the
    identity a public ``@job`` spelling maps to requires the stored-tribe
    evidence that only the indexed resolver inside
    :func:`resolve_tribe_fork_source` has, so canonicalization must not run
    before that lookup.
    """
    if bound_record is None and target is not None:
        from sase.agent.fork_waits import fork_wait_dependency

        bound_record = fork_wait_dependency(
            name,
            target=target,
            target_explicit=target is not None,
            requested=name,
            waiter_artifact_dir=os.environ.get("SASE_ARTIFACTS_DIR"),
        )
    bound_source = _resolve_bound_fork_source(name, bound_record)
    if bound_source is not None:
        return bound_source

    if name.startswith("@"):
        return resolve_tribe_fork_source(name)

    clan = find_agent_clan(name)
    if clan is not None:
        current = _current_artifacts_dir()
        clan_members_for_fork = tuple(
            member
            for member in clan.members
            if not _same_artifacts_dir(member.artifacts_dir, current)
        )
        if not clan_members_for_fork:
            raise RuntimeError(f"No agent with chat history found for: {name}")
        if not all(
            is_success_outcome(member.outcome) for member in clan_members_for_fork
        ):
            done_count = sum(
                is_success_outcome(member.outcome) for member in clan_members_for_fork
            )
            raise RuntimeError(
                f"Clan '{name}' is not complete: "
                f"{done_count}/{len(clan_members_for_fork)} members done"
            )

        # A recovery that stood down is complete but has no transcript.
        answered = [
            member for member in clan_members_for_fork if not member.strand_stood_down
        ]
        if not answered:
            raise RuntimeError(f"No agent with chat history found for: {name}")
        clan_members: list[ForkClanMemberSource] = []
        for member in answered:
            path = completed_response_path(
                member.name,
                member.artifacts_dir,
                archived_completion=member.archived_completion,
                clan_member=True,
            )
            clan_members.append(
                ForkClanMemberSource(
                    name=member.name,
                    path=path,
                    artifact_dir=str(member.artifacts_dir),
                )
            )

        newest_member = max(
            clan_members, key=lambda member: Path(member.artifact_dir).name
        )
        return ForkSource(
            kind="clan",
            name=clan.name,
            path=newest_member.path,
            generation=clan.generation,
            tribe=resolve_clan_tribe(clan),
            members=tuple(clan_members),
        )

    agent_session = find_agent_session(name)
    if agent_session is not None:
        return _resolve_agent_session_source(agent_session)

    return _resolve_agent_or_proc_fork_source(name)


def _bound_fork_records() -> tuple[dict[str, object], ...]:
    """Read fork bindings captured in the launching agent's metadata."""
    artifacts_dir = os.environ.get("SASE_ARTIFACTS_DIR")
    if not artifacts_dir:
        return ()
    meta = read_json_dict(Path(artifacts_dir).expanduser() / "agent_meta.json")
    if meta is None:
        return ()
    records = meta.get("wait_for_fork_sources")
    if not isinstance(records, list):
        return ()
    return tuple(record for record in records if isinstance(record, dict))


def _record_for_requested_name(
    requested_name: str,
    records: Sequence[dict[str, object]],
) -> dict[str, object] | None:
    for record in records:
        if record.get("requested") == requested_name:
            return record
    for record in records:
        if (
            not isinstance(record.get("requested"), str)
            and record.get("name") == requested_name
        ):
            return record
    return None


def _resolve_bound_fork_source(
    name: str,
    record: dict[str, object] | None,
) -> ForkSource | None:
    if record is None:
        return None
    kind = record.get("kind")
    artifact_dir_value = record.get("artifact_dir")
    artifact_dir = (
        Path(artifact_dir_value).expanduser()
        if isinstance(artifact_dir_value, str) and artifact_dir_value
        else None
    )
    target = record.get("target")

    if target == "turn" and artifact_dir is not None:
        found = find_agent_session_by_member_artifact_dir(artifact_dir)
        if found is not None:
            turn_session, member = found
            turn_name = record.get("turn_name")
            if not isinstance(turn_name, str) or not turn_name:
                turn_name = member.name
            requested = record.get("requested")
            if requested == turn_name or name == turn_name:
                return _resolve_bound_agent_artifact(name, member.artifacts_dir, member)
            pinned_timestamp = record.get("timestamp")
            if not isinstance(pinned_timestamp, str) or not pinned_timestamp:
                pinned_timestamp = member.timestamp
            return _resolve_agent_session_source(
                turn_session,
                through_timestamp=pinned_timestamp,
            )
        return _resolve_bound_agent_artifact(name, artifact_dir)

    if kind == "session" and artifact_dir is not None:
        root_session = find_agent_session_by_root_artifact_dir(artifact_dir)
        if root_session is not None:
            return _resolve_agent_session_source(root_session)
        # A session seed can still be a plain, never-promoted agent. Resolve
        # that exact artifact instead of looking up a later namesake.
        return _resolve_bound_agent_artifact(name, artifact_dir)

    if kind == "agent" and artifact_dir is not None:
        root_session = find_agent_session_by_root_artifact_dir(artifact_dir)
        if (
            root_session is not None
            and root_session.root is not None
            and fork_source_follows_promotion(
                record,
                root_session.root,
                session_name=root_session.base_name,
            )
        ):
            return _resolve_agent_session_source(root_session)
        return _resolve_bound_agent_artifact(name, artifact_dir)

    # Proc, clan, tribe, unresolved-name, and pre-record launches retain their
    # existing name-based handling.
    return None


def _resolve_agent_session_source(
    agent_session: AgentSession,
    *,
    through_timestamp: str | None = None,
) -> ForkSource:
    current = _current_artifacts_dir()
    agent_session_members: list[ForkAgentSessionMemberSource] = []
    excluded: list[ForkExcludedAgentSessionMember] = []
    for member in agent_session.members:
        if _same_artifacts_dir(member.artifacts_dir, current):
            continue
        if through_timestamp is not None and member.timestamp > through_timestamp:
            excluded.append(
                ForkExcludedAgentSessionMember(
                    name=member.name,
                    status="after the bound turn",
                )
            )
            continue
        resolved = resolve_agent_session_member_shell(member)
        if isinstance(resolved, ForkExcludedAgentSessionMember):
            excluded.append(resolved)
        else:
            agent_session_members.append(resolved)

    if not agent_session_members:
        raise RuntimeError(
            f"No agent with chat history found for: {agent_session.base_name}"
        )

    return ForkSource(
        kind="session",
        name=agent_session.base_name,
        path=agent_session_members[-1].path,
        members=tuple(agent_session_members),
        excluded=tuple(excluded),
    )


def _resolve_bound_agent_artifact(
    name: str,
    artifact_dir: Path,
    member: AgentSessionMember | None = None,
) -> ForkSource:
    if member is None:
        meta = read_json_dict(artifact_dir / "agent_meta.json") or {}
        done = read_json_dict(artifact_dir / "done.json") or {}
        member = AgentSessionMember(
            name=name,
            artifacts_dir=artifact_dir,
            timestamp=artifact_dir.name,
            outcome=json_string(done, "outcome"),
            parent_timestamp=meta_parent_timestamp(meta),
        )
    resolved = resolve_agent_session_member_shell(member)
    if isinstance(resolved, ForkExcludedAgentSessionMember):
        raise RuntimeError(f"No agent with chat history found for: {name}")
    if resolved.failure is not None:
        done = read_json_dict(artifact_dir / "done.json") or {}
        return failed_agent_fork_source(
            name,
            artifact_dir,
            done,
            resolved.failure.outcome,
        )
    if resolved.kind == "proc":
        return ForkSource(
            kind="proc",
            name=name,
            path="",
            artifact_dir=str(artifact_dir),
            proc=resolved.proc,
        )
    return ForkSource(
        kind="agent",
        name=name,
        path=resolved.path,
        artifact_dir=str(artifact_dir),
    )


def _current_artifacts_dir() -> Path | None:
    current_artifacts_dir = os.environ.get("SASE_ARTIFACTS_DIR")
    if not current_artifacts_dir:
        return None
    return Path(current_artifacts_dir).expanduser().resolve(strict=False)


def _same_artifacts_dir(artifacts_dir: Path, current: Path | None) -> bool:
    return (
        current is not None
        and artifacts_dir.expanduser().resolve(strict=False) == current
    )


def _resolve_agent_or_proc_fork_source(name: str) -> ForkSource:
    """Resolve one named agent, falling back to a stand-alone named proc.

    Existing agent names keep their current meaning: a proc/monitor lookup is
    attempted only once agent resolution fails outright, so a reusable proc
    name never shadows an agent. An ambiguous proc reference is surfaced as an
    actionable error rather than silently falling back to "agent not found".
    """
    try:
        return _resolve_agent_fork_source(name)
    except RuntimeError as agent_error:
        proc_source = _try_resolve_standalone_proc_fork_source(name)
        if proc_source is not None:
            return proc_source
        raise agent_error


def _try_resolve_standalone_proc_fork_source(name: str) -> ForkSource | None:
    try:
        proc = resolve_proc_ref(name, read_procs())
    except ProcRefError as exc:
        if "ambiguous" in str(exc):
            raise RuntimeError(str(exc)) from exc
        return None
    return ForkSource(
        kind="proc",
        name=name,
        path="",
        proc=proc_info_from_proc(proc),
    )


def _resolve_agent_fork_source(name: str) -> ForkSource:
    """Resolve one named agent, including terminal failure context."""
    agent_session_member = find_agent_session_member(name)
    if agent_session_member is not None:
        meta = (
            read_json_dict(agent_session_member.artifacts_dir / "agent_meta.json") or {}
        )
        if is_real_monitor_member(
            json_string(meta, "agent_session_role"),
            json_string(meta, "monitor_id"),
        ):
            return resolve_monitor_fork_source(name, agent_session_member.artifacts_dir)

        done = read_json_dict(agent_session_member.artifacts_dir / "done.json") or {}
        outcome = json_string(done, "outcome") or agent_session_member.outcome
        if outcome in FAILURE_OUTCOMES:
            return failed_agent_fork_source(
                name,
                agent_session_member.artifacts_dir,
                done,
                outcome,
            )

    agent = resolve_resume_agent_name(name)
    if agent is not None:
        artifact_dir = Path(agent.artifacts_dir)
        meta = read_json_dict(artifact_dir / "agent_meta.json") or {}
        if is_real_monitor_member(
            json_string(meta, "agent_session_role"),
            json_string(meta, "monitor_id"),
        ):
            return resolve_monitor_fork_source(agent.name, artifact_dir)

        done = read_json_dict(artifact_dir / "done.json") or {}
        outcome = json_string(done, "outcome") or agent.outcome
        if outcome in FAILURE_OUTCOMES:
            return failed_agent_fork_source(name, artifact_dir, done, outcome)

    source = ForkSource(
        kind="agent",
        name=name,
        path=resolve_agent_chat_path(name),
        artifact_dir=str(agent.artifacts_dir) if agent is not None else None,
    )
    validate_readable_transcript(source.name, source.path)
    return source
