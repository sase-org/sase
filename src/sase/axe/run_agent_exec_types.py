"""Shared data structures for agent execution."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sase.agent.start_refusal import StartRefusedError
from sase.main.qa_markdown import QARound


@dataclass
class AgentExecContext:
    """Immutable configuration the execution loop needs from the runner."""

    cl_name: str
    project_file: str
    workspace_dir: str
    output_path: str
    workspace_num: int
    timestamp: str
    update_target: str
    project_name: str
    is_home_mode: bool
    artifacts_dir: str
    artifacts_timestamp: str
    vcs_tag: str | None
    agent_name: str | None
    agent_model: str | None
    agent_llm_provider: str | None
    agent_vcs_provider: str | None
    agent_hidden: bool
    agent_meta: dict[str, Any]
    local_macros: dict[str, Any]
    # The request authored locally before launch-deferred fork expansion.
    authored_local_request: str | None = None
    launch_continuation_segments: tuple[Any, ...] = ()
    multi_agent_prompt_file: str | None = None
    wait_chats: list[str] = field(default_factory=list)
    wait_context: Any | None = None
    output_variable_namespaces: dict[str, Any] = field(default_factory=dict)
    workflow_name: str = ""


@dataclass
class AgentExecResult:
    """Result from the execution loop."""

    success: bool
    outcome: str = "completed"
    saved_path: str | None = None
    diff_path: str | None = None
    markdown_pdf_paths: list[str] = field(default_factory=list)
    markdown_source_count: int = 0
    image_paths: list[str] = field(default_factory=list)
    video_paths: list[str] = field(default_factory=list)
    current_artifacts_dir: str = ""
    step_output: dict[str, Any] | None = None
    workspace_dir: str | None = None
    workspace_num: int | None = None


@dataclass
class LoopState:
    """Mutable state for the execution loop."""

    current_prompt: str
    current_role_suffix: str
    current_artifacts_dir: str
    loop_outcome: str
    sdd_spec_path: str | None
    # The bare initial prompt with no accumulated Q&A or feedback appended.
    original_prompt: str
    # Provenance-preserving request for the current logical provider turn.
    # Retries keep it; successor phases replace it with their own authored
    # request even when current_prompt contains materialized parent history.
    authored_local_request: str = ""
    initial_authored_local_request: str = ""
    continuation_segments: tuple[Any, ...] = ()
    # Base prompt for question continuations: the currently executing phase's
    # prompt before merged Q&A is appended. Refreshed on phase transitions
    # (accepted-plan code/epic handoff and plan-feedback replan) so a
    # ``/sase_questions`` interruption from the code phase rebuilds from the
    # code-agent prompt rather than the initial planner prompt. Defaults to the
    # initial prompt at loop start (see ``__post_init__``). Unlike
    # ``original_prompt`` it is mutable, tracking the live phase.
    question_base_prompt: str = ""
    question_base_authored_request: str = ""
    qa_rounds: list[QARound] = field(default_factory=list)
    feedback_bullets: list[str] = field(default_factory=list)
    feedback_round: int = 0
    agent_step: int = 1
    saved_chat_paths: list[tuple[str, str]] = field(default_factory=list)
    # Snapshot of SASE_AGENT_TIMESTAMP at loop entry, restored after finalization.
    original_agent_timestamp: str | None = None
    # In-process hint for question gate-turn chain discovery (the
    # ``gate_turn_handoff`` On branch): the artifacts dir of the question
    # gate turn this loop last created, or ``None``. Its durable fallback is
    # the chain's ``gate_followup_agent`` link, since this hint does not
    # survive a runner death.
    question_gate_artifacts_dir: str | None = None
    # In-process hint for plan gate-turn chain discovery. Durable cross-process
    # recovery uses the settled shell's ``gate_followup_agent`` link.
    plan_gate_artifacts_dir: str | None = None
    # Continuation capture refs written during the current local turn.
    continuation_workspace_ref: str | None = None
    continuation_prepared_ref: str | None = None
    continuation_node_id: str | None = None
    continuation_manifest_ref: str | None = None
    # Staged pipe successor whose persisted identity must be marked started
    # immediately before the next provider invocation.
    pending_staged_successor: dict[str, str] | None = None
    # Kill provenance for runs that end in ``outcome: "killed"``: ``"user"``
    # for an explicit user-kill intent, ``"external"`` for a SIGTERM with no
    # user-kill intent or handoff marker, plus optional OOM evidence.
    kill_source: str | None = None
    kill_evidence: dict[str, Any] | None = None
    # Why the next step of this run was refused, when that ended it.
    stop_reason: str | None = None

    def refuse_next_step(self, refusal: StartRefusedError) -> None:
        """End the loop on *refusal* instead of failing or retrying."""
        self.loop_outcome = refusal.loop_outcome
        self.stop_reason = str(refusal)

    def __post_init__(self) -> None:
        if not self.authored_local_request:
            self.authored_local_request = self.original_prompt
        if not self.initial_authored_local_request:
            self.initial_authored_local_request = self.authored_local_request
        if not self.question_base_authored_request:
            self.question_base_authored_request = self.authored_local_request
        if not self.question_base_prompt:
            self.question_base_prompt = self.original_prompt


_AgentExecResult = AgentExecResult
