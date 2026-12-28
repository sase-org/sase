"""Agent-session member source classification for named-agent fork sources."""

from __future__ import annotations

from sase.agent.names import AgentSessionMember
from sase.agent.names._lookup_artifacts import SUCCESS_OUTCOME, is_success_outcome
from sase.core.dismissed_agent_completion import (
    FAILURE_OUTCOMES,
    archived_response_path,
)
from sase.gate_turn.state import gate_state_is_terminal, is_real_gate_member
from sase.monitor_state import is_real_monitor_member, monitor_state_is_terminal
from sase.scripts._agent_chat_from_name_common import (
    json_string,
    read_json_dict,
    read_json_string_field,
    validate_readable_transcript,
)
from sase.scripts._agent_chat_from_name_failure import (
    failed_agent_session_member_shell,
)
from sase.scripts._agent_chat_from_name_models import (
    ForkExcludedAgentSessionMember,
    ForkAgentSessionMemberSource,
)
from sase.scripts._agent_chat_from_name_monitor import read_agent_session_monitor_marker
from sase.scripts._fork_proc_sources import proc_info_from_monitor


def resolve_agent_session_member_shell(
    member: AgentSessionMember,
) -> ForkAgentSessionMemberSource | ForkExcludedAgentSessionMember:
    """Classify and resolve one sequential agent-session member's concrete shell.

    A monitor member is a named proc, never a chat transcript: its
    ``agent_session_role``/``monitor_id`` markers route it to the durable
    monitor+proc join instead of the agent chat-path lookup below. A gate
    shell has no process while pending -- it settles into a chat file
    written at settle time, so it is resolved like an agent turn but
    labelled ``kind="gate"`` so the injected header can tell decisions from
    conversations.
    """
    meta = read_json_dict(member.artifacts_dir / "agent_meta.json") or {}
    if is_real_monitor_member(
        json_string(meta, "agent_session_role"),
        json_string(meta, "monitor_id"),
    ):
        return _resolve_monitor_agent_session_member_shell(member)
    if is_real_gate_member(
        json_string(meta, "agent_session_role"),
        json_string(meta, "gate_id"),
    ):
        return _resolve_gate_turn_agent_session_member_shell(member, meta)
    return _resolve_agent_session_member_shell(member)


def _resolve_gate_turn_agent_session_member_shell(
    member: AgentSessionMember,
    meta: dict[str, object],
) -> ForkAgentSessionMemberSource | ForkExcludedAgentSessionMember:
    """Resolve a gate-turn member from its settle-time chat file.

    A pending gate turn is processless and has no chat file yet, so it is
    excluded as ``"running"`` -- the same exclusion status a still-running
    monitor gets from the terminal check above.
    """
    gate_state = json_string(meta, "gate_state")
    if not gate_state_is_terminal(gate_state):
        return ForkExcludedAgentSessionMember(name=member.name, status="running")
    meta_path = json_string(meta, "chat_path")
    if meta_path is None:
        return ForkExcludedAgentSessionMember(
            name=member.name, status="missing transcript"
        )
    try:
        validate_readable_transcript(member.name, meta_path)
    except OSError:
        return ForkExcludedAgentSessionMember(
            name=member.name, status="unreadable transcript"
        )
    return ForkAgentSessionMemberSource(
        name=member.name,
        artifact_dir=str(member.artifacts_dir),
        outcome=gate_state or "unknown",
        kind="gate",
        path=meta_path,
    )


def _resolve_monitor_agent_session_member_shell(
    member: AgentSessionMember,
) -> ForkAgentSessionMemberSource | ForkExcludedAgentSessionMember:
    record = read_agent_session_monitor_marker(member.artifacts_dir)
    if record is None:
        return ForkExcludedAgentSessionMember(
            name=member.name, status="unreadable monitor record"
        )
    if not monitor_state_is_terminal(record.monitor_state):
        return ForkExcludedAgentSessionMember(name=member.name, status="running")
    return ForkAgentSessionMemberSource(
        name=member.name,
        artifact_dir=str(member.artifacts_dir),
        outcome=record.monitor_state,
        kind="proc",
        proc=proc_info_from_monitor(record),
    )


def _resolve_agent_session_member_shell(
    member: AgentSessionMember,
) -> ForkAgentSessionMemberSource | ForkExcludedAgentSessionMember:
    """Resolve one sequential agent member's owned transcript or failure record.

    A metadata chat path is written only after a phase saves its handoff, so it
    identifies that member's conversation even when the root later receives an
    aggregate done marker for the terminal child. Legacy and terminal members
    without that metadata continue to use a successful done response. A
    terminal failed member is included with failure context rather than
    dropped; only a still-running, missing, or unreadable member is excluded.
    """
    meta_path = read_json_string_field(
        member.artifacts_dir / "agent_meta.json", "chat_path"
    )
    if meta_path is None and member.outcome == "hijacked":
        # A stopped runner may have written the transcript without publishing
        # chat_path. Use the same local fallback as the continuation preview.
        transcript = member.artifacts_dir / "chat.md"
        if transcript.is_file():
            meta_path = str(transcript)
    if meta_path is not None:
        try:
            validate_readable_transcript(member.name, meta_path)
        except OSError:
            return ForkExcludedAgentSessionMember(
                name=member.name, status="unreadable transcript"
            )
        return ForkAgentSessionMemberSource(
            name=member.name,
            artifact_dir=str(member.artifacts_dir),
            outcome="hijacked" if member.outcome == "hijacked" else SUCCESS_OUTCOME,
            kind="agent",
            path=meta_path,
        )

    if member.outcome is None:
        return ForkExcludedAgentSessionMember(name=member.name, status="running")

    if member.outcome in FAILURE_OUTCOMES:
        done = read_json_dict(member.artifacts_dir / "done.json") or {}
        return failed_agent_session_member_shell(member, done, member.outcome)

    if not is_success_outcome(member.outcome):
        return ForkExcludedAgentSessionMember(
            name=member.name, status=member.outcome or "running"
        )

    done_path = read_json_string_field(
        member.artifacts_dir / "done.json", "response_path"
    )
    if done_path is None and member.archived_completion is not None:
        done_path = archived_response_path(member.archived_completion)
    if done_path is None:
        return ForkExcludedAgentSessionMember(
            name=member.name, status="missing transcript"
        )
    try:
        validate_readable_transcript(member.name, done_path)
    except OSError:
        return ForkExcludedAgentSessionMember(
            name=member.name, status="unreadable transcript"
        )
    return ForkAgentSessionMemberSource(
        name=member.name,
        artifact_dir=str(member.artifacts_dir),
        outcome=SUCCESS_OUTCOME,
        kind="agent",
        path=done_path,
    )
