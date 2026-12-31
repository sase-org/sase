"""Why a task's ``sase`` block cannot start as a swarm."""

from __future__ import annotations

from sase.bead.task_swarm_types import TaskSwarmRefusal
from sase.macro.directives import PromptDirectives

#: What to write instead, by refusal code. No message may quote the block.
_MESSAGES = {
    "several_projects": (
        "A swarm runs in one project. Write one task per project, and name no "
        "other project or Patch in a step."
    ),
    "project_position": "Name the project once, at the start of the block.",
    "unknown_project": (
        "The block names a project that isn't set up or enabled on this machine. "
        "Remove it to use the task's own project."
    ),
    "repeat": "`%repeat` can't run in a block. Write each step out after `---`.",
    "dispatch": "`%dispatch` can't run in a block. Remove it to run on this machine.",
    "script_guard": (
        "`%if::` can't run in a block. Use `%if(should_run=...)`, or let an agent "
        "run the check."
    ),
    "proc": "`%proc` can't run in a block. Ask an agent to run the command.",
    "own_identity": (
        "SASE names a swarm's clan and sessions, so neither the block nor a macro "
        "it calls can set `%clan`, `clan=` or `session=`. Name a step with "
        "`%id:<name>`."
    ),
    "mixed_swarm": (
        "A swarm macro that owns its task can't run with other agents. Give it a "
        "task of its own."
    ),
    "standalone_workflow": (
        "A standalone `#!workflow` can't run in a block. Call a macro with "
        "`#<name>`, or start the workflow with `sase run`."
    ),
    "no_agents": "No agent is left to run. Change a `%if(should_run=...)`.",
    "worker": (
        "Remove `#bd/work_task` or `#bob` from the swarm. Each agent gets the "
        "task brief and the owner returns the task."
    ),
    "nothing_before": (
        "The first step has no step before it. Name an agent, as in "
        "`%wait:<name>` or `#fork:<name>`, or remove the reference."
    ),
    "step_name": (
        "A step's name can use letters, digits, `_`, `-` and `.`. Write "
        "`%id:<name>`, such as `%id:impl`."
    ),
    "numbered_name": (
        "A step can't have a number as its name, because child epics use those "
        "names. Use a word, such as `%id:impl`."
    ),
    "branch_name": (
        "One `%id` names every variant of a fork. Write it before the `%{ | }`, "
        "or label the branches, as in `%{fast=... | slow=...}`."
    ),
    "land_name": (
        "SASE adds an agent named `land` here, because several agents finish "
        "last. Rename your step, or add a last step with `%wait`."
    ),
    "plan_branch": (
        "`#plan` must cover a whole fork, so that you approve one plan. Write it "
        "outside the `%{ | }`."
    ),
    "plan_step": (
        "Only the agent that returns the task can propose a plan. Put `#plan` in "
        "the last step, and let that step wait for the others."
    ),
    "land_macro": (
        "The macro tagged `land_task` can't run here. It must be one prompt that "
        "takes the task's ID, without `---`, `%{ | }`, `%id`, `%wait` or `#fork`. "
        "Fix it, or add a last step with `%wait`."
    ),
    "duplicate_name": "Two agents have the same name. Give each step its own `%id`.",
    "later_step_wait": (
        "A step waits for a later step. Move it after the step it waits for."
    ),
    "wait_cycle": "Some agents wait for each other. Remove one of the waits.",
    "untrusted_macro": (
        "The block calls a local macro that this machine doesn't trust. Run "
        "`sase config trust allow` in that project after a review."
    ),
}

#: Refusal codes by analyzer error, the most useful one first.
ANALYZER_CODES = {
    "multiple_projects_in_sase_block": "several_projects",
    "multiple_leading_overrides": "project_position",
    "misplaced_project_override": "project_position",
    "unresolved_project_override": "unknown_project",
    "ambiguous_project_override": "unknown_project",
    "disabled_project_override": "unknown_project",
    "unsupported_repeat_directive": "repeat",
    "unsupported_dispatch_directive": "dispatch",
    "unsupported_if_directive": "script_guard",
    "unsupported_proc_directive": "proc",
    "user_identity_directive": "own_identity",
}


class SwarmRefused(Exception):
    """Stops planning with the reason to report."""

    def __init__(self, code: str, detail: str = "", *, message: str = "") -> None:
        super().__init__(code)
        self.refusal = TaskSwarmRefusal(code, message or _MESSAGES[code], detail)


def refuse_directives(directives: PromptDirectives) -> None:
    """Refuse a directive that only showed once a macro's template ran."""
    checks = {
        "repeat": directives.repeat_count,
        "dispatch": directives.dispatch,
        "script_guard": directives.if_code,
        "proc": directives.proc_code,
        "own_identity": directives.clan
        or directives.agent_session_attach_parent
        or directives.bead_id,
    }
    for code, value in checks.items():
        if value is not None:
            raise SwarmRefused(code)


__all__ = ["ANALYZER_CODES", "SwarmRefused", "refuse_directives"]
