"""Shared catalogs and inputs for the sase_block compiler and CLI tests."""

from __future__ import annotations

from functools import cache

import pytest

from sase.bead.model import Issue, IssueType, PhaseSize, Status
from sase.bead.work_types import VCSLaunchContext
from sase.macro.models import InputArg, InputType, Macro, macro_to_workflow
from sase.macro.tags import MacroTag
from sase.macro.task_dispatch import TaskDispatch
from sase.macro.workflow_models import Workflow
from sase.project_tags.catalog import ProjectTagCatalog, ProjectTagTarget


def _catalog() -> ProjectTagCatalog:
    return ProjectTagCatalog(
        targets=(
            ProjectTagTarget(
                key="sase",
                name="sase",
                aliases=("s",),
                workflow_type="git",
                state="enabled",
                workspace_dir="sase",
            ),
            ProjectTagTarget(
                key="dev",
                name="dev",
                tag="+dev",
                workflow_type="git",
                state="enabled",
                workspace_dir="dev",
            ),
            ProjectTagTarget(
                key="owner",
                name="owner",
                aliases=("o",),
                workflow_type="git",
                state="enabled",
                workspace_dir="owner",
            ),
            ProjectTagTarget(
                key="sase-gh",
                name="sase-org/sase",
                aliases=(),
                workflow_type="gh",
                state="enabled",
                workspace_dir="gh:sase-org/sase",
            ),
            ProjectTagTarget(
                key="notes",
                name="notes",
                aliases=(),
                workflow_type="git",
                state="disabled",
                workspace_dir="notes",
            ),
            ProjectTagTarget(
                key="dup_a",
                name="dup_a",
                aliases=("dup",),
                workflow_type="git",
                state="enabled",
                workspace_dir="dup_a",
            ),
            ProjectTagTarget(
                key="dup_b",
                name="dup_b",
                aliases=("dup",),
                workflow_type="git",
                state="enabled",
                workspace_dir="dup_b",
            ),
        )
    )


@cache
def builtin_land_task() -> Workflow:
    """Return the land macro that SASE ships."""
    import importlib.resources

    from sase.config.loading import load_default_config

    entry = load_default_config(importlib.resources.files)["macros"]["bd/land_task"]
    return macro_to_workflow(
        Macro(
            name="bd/land_task",
            content=entry["content"],
            inputs=[InputArg(name="bead_id", type=InputType.WORD)],
            tags=frozenset({MacroTag(entry["tags"])}),
        )
    )


def sample_prompts() -> dict[str, Workflow]:
    plan = Workflow(name="plan", description="Planning")
    tale = Workflow(name="tale", description="Tale")
    epic = Workflow(
        name="epic",
        description="Epic",
        tags=frozenset({MacroTag.create_epic_bead}),
    )
    if_so_plan = Workflow(
        name="if_so_plan",
        description="Conditional plan",
    )
    work_task = Workflow(
        name="bd/work_task",
        description="Work task",
        tags=frozenset({MacroTag.work_task_bead}),
        inputs=[InputArg(name="bead_id", type=InputType.WORD)],
    )
    custom_worker = Workflow(
        name="custom/worker",
        description="Custom worker",
        inputs=[InputArg(name="bead_id", type=InputType.WORD)],
    )
    bob = Workflow(
        name="bob",
        description="Bob worker",
        inputs=[
            InputArg(name="locator", type=InputType.WORD, default=None),
            InputArg(name="bead_id", type=InputType.WORD, default=None),
        ],
    )
    commit = Workflow(name="commit", description="Commit work")
    pr = Workflow(
        name="pr",
        description="Create PR",
        inputs=[InputArg(name="name", type=InputType.WORD)],
    )
    body_model = macro_to_workflow(
        Macro(
            name="with_model",
            content="%m:{{ model }}\nRun model task",
            inputs=[InputArg(name="model", type=InputType.LINE)],
        )
    )
    role_model = macro_to_workflow(
        Macro(
            name="pick_model",
            content="%m:{{ model }}",
            description="Sets model from its input",
            inputs=[
                InputArg(
                    name="model",
                    type=InputType.WORD,
                    named_type="model",
                    value_role="model",
                )
            ],
        )
    )
    note = macro_to_workflow(
        Macro(
            name="note",
            content="Note: {{ text }}",
            inputs=[InputArg(name="text", type=InputType.TEXT)],
        )
    )
    rollover_step = Workflow(
        name="rollover_step",
        description="Rollover step",
        tags=frozenset({MacroTag.rollover}),
    )
    three_phase = macro_to_workflow(
        Macro(
            name="three_phase",
            content=(
                "Draft a plan for {{ target }}.\n"
                "---\n"
                "%wait\n"
                "Implement {{ target }}.\n"
                "---\n"
                "%wait\n"
                "Review {{ target }}."
            ),
            inputs=[InputArg(name="target", type=InputType.WORD)],
        )
    )
    three_phase_wrapper = macro_to_workflow(
        Macro(
            name="three_phase_wrapper",
            content="Intro.\n#three_phase(login)",
        )
    )
    fork_macro = macro_to_workflow(
        Macro(
            name="fork_macro",
            content="%{%m:opus | %m:sonnet} Fix it.",
        )
    )
    fenced_dash = macro_to_workflow(
        Macro(
            name="fenced_dash",
            content="Example:\n```markdown\nA\n---\nB\n```\nDone.",
        )
    )
    guarded_macro = macro_to_workflow(
        Macro(
            name="guarded_macro",
            content="%if::\n```bash\nexit 1\n```\nFix it.",
        )
    )
    proc_macro = macro_to_workflow(
        Macro(
            name="proc_macro",
            content='%proc(bash="echo hi")',
        )
    )
    static_if_macro = macro_to_workflow(
        Macro(
            name="static_if_macro",
            content="%if(should_run=true)\nFix it.",
        )
    )
    research_swarm = Workflow(
        name="research_swarm",
        description="Research dispatch",
        task_dispatch=TaskDispatch(
            prompt_input="query",
            bead_input="bead_id",
            delivery_kind="research",
            output_stores=("research", "agents"),
            plan_arg="plan",
            linker_args=("linker",),
        ),
        inputs=[
            InputArg(name="query", type=InputType.TEXT, default=None),
            InputArg(name="bead_id", type=InputType.WORD, default=None),
            InputArg(name="plan", type=InputType.BOOL, default=False),
            InputArg(name="linker", type=InputType.BOOL, default=False),
        ],
    )
    return {
        wf.name: wf
        for wf in (
            plan,
            tale,
            epic,
            if_so_plan,
            work_task,
            builtin_land_task(),
            custom_worker,
            bob,
            commit,
            pr,
            body_model,
            role_model,
            note,
            rollover_step,
            three_phase,
            three_phase_wrapper,
            fork_macro,
            fenced_dash,
            guarded_macro,
            proc_macro,
            static_if_macro,
            research_swarm,
        )
    }


def to_macro(wf: Workflow) -> Macro:
    return Macro(
        name=wf.name,
        content=wf.get_prompt_part_content() if wf.has_prompt_part() else "",
        inputs=wf.inputs,
        tags=wf.tags,
        description=wf.description,
        task_dispatch=wf.task_dispatch,
    )


def install_pinned_compiler_catalogs(monkeypatch: pytest.MonkeyPatch) -> None:
    prompts = sample_prompts()
    macros = {name: to_macro(wf) for name, wf in prompts.items()}
    monkeypatch.setattr(
        "sase.project_tags.catalog.load_project_tag_catalog",
        _catalog,
    )
    monkeypatch.setattr(
        "sase.macro.loader.get_all_prompts",
        lambda project=None: prompts,
    )
    monkeypatch.setattr(
        "sase.macro.loader.get_all_macros",
        lambda project=None: macros,
    )
    monkeypatch.setattr(
        "sase.config.load_merged_config",
        lambda: {"macro_aliases": {"c": "commit"}},
    )
    monkeypatch.setattr(
        "sase.macro.local_trust.blocked_local_macro_message",
        lambda name, **_kwargs: (
            "untrusted local macro" if name == "untrusted_local" else None
        ),
    )


def bob_task(
    *,
    issue_id: str = "sase-7",
    size: PhaseSize = PhaseSize.SMALL,
    model: str = "",
    sase_block: str | None = None,
    extra_fields: dict[str, str] | None = None,
    task_type: str = "bob",
) -> Issue:
    fields: dict[str, str] = {}
    if extra_fields:
        fields.update(extra_fields)
    if sase_block is not None:
        fields["sase_block"] = sase_block
    return Issue(
        id=issue_id,
        title="Task title",
        status=Status.OPEN,
        issue_type=IssueType.TASK,
        size=size,
        model=model,
        task_type=task_type,
        task_type_fields=fields,
    )


def vcs(project: str = "sase", workflow: str = "git") -> VCSLaunchContext:
    return VCSLaunchContext(vcs_workflow=workflow, project_name=project)
