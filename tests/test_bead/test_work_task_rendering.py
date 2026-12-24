"""Prompt and model routing tests for task-bead work launches."""

from __future__ import annotations

import pytest

from sase.agent.launch_bead import SASE_LAUNCH_BEAD_ID_ENV
from sase.agent.launch_validation import INTERNAL_AGENT_NAME_BYPASS_ENV
from sase.axe.commit_expectation_stamp import SASE_COMMIT_EXPECTATION_ENV
from sase.bead.model import PhaseSize
from sase.bead.work import (
    SASE_BEAD_ID_ENV,
    VCSLaunchContext,
    render_task_prompt,
    task_model_directive_value,
    task_work_segment_env,
)
from sase.macro.workflow_models import Workflow


def test_task_prompt_has_exact_single_segment_order_and_feedback_tail() -> None:
    rendered = render_task_prompt(
        "sase-42",
        work_task_macro=Workflow(name="custom/work_task"),
        vcs_context=VCSLaunchContext(vcs_workflow="gh", project_name="sase"),
        feedback="Please preserve the compatibility shim.",
    )

    assert rendered == (
        "+sase\n"
        "%id(!sase-42, bead=sase-42)\n"
        "%m:@small\n"
        "#custom/work_task:sase-42\n"
        "Please preserve the compatibility shim."
    )
    assert "\n---\n" not in rendered


def test_task_prompt_omits_commit_rollover_macro() -> None:
    rendered = render_task_prompt(
        "sase-42",
        work_task_macro=Workflow(name="bd/work_task"),
        vcs_context=VCSLaunchContext(vcs_workflow="gh", project_name="sase"),
    )

    assert "#commit" not in rendered


@pytest.mark.parametrize(
    ("size", "expected"),
    [
        (PhaseSize.XSMALL, "@xsmall"),
        (PhaseSize.SMALL, "@small"),
        (PhaseSize.MEDIUM, "@medium"),
        (PhaseSize.LARGE, "@large"),
        (PhaseSize.XLARGE, "@xlarge"),
    ],
)
def test_task_model_uses_size_alias(
    size: PhaseSize,
    expected: str,
) -> None:
    assert task_model_directive_value("", size=size) == expected


def test_task_model_precedence_prefers_alias_aware_explicit_model() -> None:
    assert task_model_directive_value("medium", size=PhaseSize.LARGE) == "@medium"
    assert task_model_directive_value("claude/opus", size=PhaseSize.LARGE) == (
        "claude/opus"
    )
    assert task_model_directive_value("", size=None) == "@small"


@pytest.mark.parametrize(
    ("size", "expects_plan"),
    [
        (PhaseSize.XSMALL, False),
        (PhaseSize.SMALL, False),
        (PhaseSize.MEDIUM, False),
        (PhaseSize.LARGE, True),
        (PhaseSize.XLARGE, True),
        (None, False),
    ],
)
def test_task_prompt_reuses_phase_plan_first_routing(
    size: PhaseSize | None,
    expects_plan: bool,
) -> None:
    rendered = render_task_prompt(
        "sase-42",
        size=size,
        work_task_macro=Workflow(name="bd/work_task"),
        vcs_context=VCSLaunchContext(vcs_workflow="git", project_name="sase"),
    )

    assert ("#plan" in rendered.splitlines()) is expects_plan
    assert "\n---\n" not in rendered


def test_task_feedback_rejects_top_level_segment_separator() -> None:
    with pytest.raises(ValueError, match="top-level '---'"):
        render_task_prompt(
            "sase-42",
            work_task_macro=Workflow(name="bd/work_task"),
            vcs_context=VCSLaunchContext(vcs_workflow="git", project_name="sase"),
            feedback="First instruction\n---\nSecond agent",
        )


def test_task_feedback_allows_fenced_segment_separator() -> None:
    rendered = render_task_prompt(
        "sase-42",
        work_task_macro=Workflow(name="bd/work_task"),
        vcs_context=VCSLaunchContext(vcs_workflow="git", project_name="sase"),
        feedback="Use this fixture:\n```\n---\n```",
    )

    assert rendered.endswith("Use this fixture:\n```\n---\n```")


def test_task_launch_environment_is_one_deterministic_bead_slot() -> None:
    assert task_work_segment_env("sase-42") == (
        {
            SASE_BEAD_ID_ENV: "sase-42",
            SASE_LAUNCH_BEAD_ID_ENV: "sase-42",
            INTERNAL_AGENT_NAME_BYPASS_ENV: "1",
            SASE_COMMIT_EXPECTATION_ENV: '{"mode":"required","source":"tag:work_task_bead"}',
        },
    )
