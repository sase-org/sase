"""Shared swarm template, catalog, and fixtures for the declared-swarm tests."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from sase.bead.model import Issue, IssueType, PhaseSize, Status
from sase.bead.project import BeadProject
from sase.bead.work_sase_block import compile_sase_block_task_prompt
from sase.bead.work_types import VCSLaunchContext
from sase.macro.models import InputArg, InputType, Macro, macro_to_workflow
from sase.macro.tags import MacroTag
from sase.macro.task_dispatch import TaskDispatch
from sase.macro.workflow_models import Workflow
from sase.project_tags.catalog import ProjectTagCatalog, ProjectTagTarget
from tests.test_bead.cli_work_helpers import FakeLaunchResult
from tests.test_bead.work_sase_block_helpers import builtin_land_task, to_macro

_DISPATCH = TaskDispatch(
    prompt_input="prompt",
    bead_input="bead_id",
    delivery_kind="research",
    output_stores=("research", "agents"),
    plan_arg="plan",
    linker_args=("linker",),
)

# A swarm that is deliberately not named `research_swarm` and uses its own
# clan, so nothing in the host depends on the shipped plugin's spelling.
SWARM_CONTENT = """\
{%- set clan = ("study." ~ (bead_id | replace(".", "_"))) if bead_id else "study.{@1}" -%}
%id(!alpha, clan={{ clan }}) %m:@small #_queue

Alpha study of the request.

{{ prompt }}

---
%clan({{ clan }}, tribe=research, summary=[[[bold]STUDY {{ bead_id }}[/bold]]]) %id(!{{ clan }}.final, bead={{ bead_id }}) %m:@xlarge
%wait:{{ clan }}.alpha #_queue

You lead the study.

{{ prompt }}
---
%if(should_run={{ linker }}) %id(!linker, clan={{ clan }}) %m:@xlarge
%wait:{{ clan }}.final #_queue

You publish the report.
---
%if(should_run={{ plan }}) %id(!plan, clan={{ clan }}) %m:@xlarge
%wait:{{ clan }}.final

You plan from the report: {{ prompt }}
"""


def swarm_macro(content: str = SWARM_CONTENT, **overrides: Any) -> Macro:
    fields: dict[str, Any] = {
        "name": "deep_dive",
        "content": content,
        "inputs": [
            InputArg(name="prompt", type=InputType.TEXT),
            InputArg(name="bead_id", type=InputType.WORD, default=None),
            InputArg(name="plan", type=InputType.BOOL, default=False),
            InputArg(name="linker", type=InputType.BOOL, default=False),
            InputArg(name="wait", type=InputType.WORD, default=None),
        ],
        "local_macros": {"_queue": Macro(name="_queue", content="%q(1.5x, w=0.25)")},
        "task_dispatch": _DISPATCH,
    }
    fields.update(overrides)
    return Macro(**fields)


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
        )
    )


@pytest.fixture(name="install_swarm")
def install_swarm_fixture(monkeypatch: pytest.MonkeyPatch) -> Callable[[Macro], None]:
    """Install a one-macro effective catalog and pin the project registry."""

    worker = Workflow(
        name="bd/work_task",
        description="Work task",
        tags=frozenset({MacroTag.work_task_bead}),
        inputs=[InputArg(name="bead_id", type=InputType.WORD)],
    )
    worker_macro = Macro(
        name="bd/work_task",
        content="",
        inputs=worker.inputs,
        tags=worker.tags,
        description=worker.description,
    )

    land = builtin_land_task()

    def _install(macro: Macro) -> None:
        workflow = macro_to_workflow(macro)
        monkeypatch.setattr(
            "sase.macro.loader.get_all_prompts",
            lambda project=None: {
                macro.name: workflow,
                worker.name: worker,
                land.name: land,
            },
        )
        monkeypatch.setattr(
            "sase.macro.loader.get_all_macros",
            lambda project=None: {
                macro.name: macro,
                worker.name: worker_macro,
                land.name: to_macro(land),
            },
        )

    monkeypatch.setattr("sase.project_tags.catalog.load_project_tag_catalog", _catalog)
    monkeypatch.setattr("sase.config.load_merged_config", lambda: {})
    monkeypatch.setattr(
        "sase.macro.local_trust.blocked_local_macro_message",
        lambda name, **_kwargs: None,
    )
    _install(swarm_macro())
    return _install


def swarm_vcs() -> VCSLaunchContext:
    return VCSLaunchContext(vcs_workflow="git", project_name="sase")


def swarm_task(
    block: str,
    *,
    issue_id: str = "sase-7.2",
    title: str = "Compare options",
    description: str = "Compare the available options.",
) -> Issue:
    return Issue(
        id=issue_id,
        title=title,
        description=description,
        status=Status.OPEN,
        issue_type=IssueType.TASK,
        size=PhaseSize.MEDIUM,
        task_type="bob",
        task_type_fields={"sase_block": block},
    )


def compile_swarm(block: str, **kwargs: Any) -> Any:
    compiled = compile_sase_block_task_prompt(
        swarm_task(block, **kwargs), vcs_context=swarm_vcs()
    )
    assert compiled.swarm_plan is not None
    return compiled


@pytest.fixture(name="swarm_cli")
def swarm_cli_fixture(
    install_swarm: Callable[[Macro], None],
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[[str], str]:
    """Return a factory that creates a READY swarm task and returns its ID."""
    monkeypatch.setattr(
        "sase.bead._cli_work_task_prompt.resolve_task_vcs_launch_context",
        lambda: swarm_vcs(),
    )
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.checkpoint_task_work_launch",
        lambda *_a, **_k: True,
    )

    def _create(block: str) -> str:
        with BeadProject(project_dir) as proj:
            created = proj.create(
                "Compare options",
                IssueType.TASK,
                task_type="bob",
                size=PhaseSize.MEDIUM,
                task_type_fields={"sase_block": block},
                description="Compare the available options.",
            )
            proj.update(created.id, status=Status.READY.value)
            return created.id

    return _create


class NamedLaunchResult(FakeLaunchResult):
    def __init__(self, agent_name: str, workspace_num: int) -> None:
        super().__init__()
        self.agent_name = agent_name
        self.workspace_num = workspace_num
