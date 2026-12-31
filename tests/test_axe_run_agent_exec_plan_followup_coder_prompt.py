"""Tests for approved plan coder prompt construction."""

import dataclasses
from unittest.mock import patch

import pytest

from sase.llm_provider._plan_utils import PlanApprovalResult
from sase.macro.directive_edit import PromptWaitDirective, set_prompt_wait
from sase.macro.directives import extract_prompt_directives
from sase.macro.queue_directive import QueueCapacity, QueueCapacityMultiplier
from tests._axe_run_agent_exec_plan_followup_prompt_helpers import (
    patch_plan_deps,
    run_followup_plan,
    run_plan_approval,
    write_plan_file,
)
from tests._axe_run_agent_exec_plan_helpers import make_ctx, make_state

pytestmark = pytest.mark.usefixtures(
    patch_plan_deps.__name__,
)


class TestPlanFollowupCoderPrompt:
    """Verify approved plan coder prompt text and plan-file-only handoff."""

    def test_coder_prompt_model_override_skips_inherited(self, tmp_path) -> None:
        """Custom prompt with %m:sonnet overrides inherited model."""
        plan_file = write_plan_file(tmp_path)
        approval = PlanApprovalResult(
            action="approve",
            plan_file=plan_file,
            coder_prompt="%m:sonnet",
        )
        _, state, _ = run_plan_approval(
            tmp_path,
            approval=approval,
            agent_model="opus",
        )
        assert not state.current_prompt.startswith("%model:")
        assert "%m:sonnet" in state.current_prompt

    def test_coder_prompt_without_model_directive_uses_size_alias(
        self, tmp_path
    ) -> None:
        """Custom prompt without model directive still gets the size-alias prefix."""
        plan_file = write_plan_file(tmp_path)
        approval = PlanApprovalResult(
            action="approve",
            plan_file=plan_file,
            coder_prompt="be concise",
        )
        _, state, _ = run_plan_approval(
            tmp_path,
            approval=approval,
            agent_model="opus",
            agent_llm_provider="claude",
        )
        assert state.current_prompt.startswith("%model:@small\n")
        assert "be concise" in state.current_prompt

    def test_approve_prompt_includes_custom_extra_text(self, tmp_path) -> None:
        """coder_prompt with content -> 'Additional instructions:' in prompt."""
        plan_file = write_plan_file(tmp_path)
        approval = PlanApprovalResult(
            action="approve",
            plan_file=plan_file,
            coder_prompt="#foo\ncustom",
        )
        _, state, _ = run_plan_approval(tmp_path, approval=approval)
        assert "Additional instructions:" in state.current_prompt
        assert "#foo\ncustom" in state.current_prompt

    def test_coder_prompt_never_prepends_planner_fork(self, tmp_path) -> None:
        """Coder prompt does not prepend #fork:<planner_name>."""
        state = run_followup_plan(tmp_path, action="approve", agent_model="opus")
        assert "#fork:" not in state.current_prompt
        plan_ref = "@plan.md"
        assert plan_ref in state.current_prompt
        assert state.current_prompt.startswith("%model:@small\n")

    def test_coder_prompt_qa_round_never_prepends_planner_fork(self, tmp_path) -> None:
        """Q&A round (agent_step > 2) also starts from the plan file alone."""
        ctx = make_ctx(tmp_path, agent_model="opus")
        state = make_state(tmp_path)
        state.agent_step = 2
        plan_file = write_plan_file(tmp_path)
        approval = PlanApprovalResult(action="approve", plan_file=plan_file)

        run_plan_approval(tmp_path, approval=approval, ctx=ctx, state=state)
        assert "#fork:" not in state.current_prompt
        assert "@plan.md" in state.current_prompt

    def test_coder_prompt_no_resume_without_agent_name(self, tmp_path) -> None:
        """No #fork prefix when ctx.agent_name is not set."""
        ctx = make_ctx(tmp_path, agent_model=None)
        ctx = dataclasses.replace(ctx, agent_name=None)
        state = make_state(tmp_path)
        plan_file = write_plan_file(tmp_path)
        approval = PlanApprovalResult(action="approve", plan_file=plan_file)

        run_plan_approval(tmp_path, approval=approval, ctx=ctx, state=state)
        assert "#fork:" not in state.current_prompt

    def test_accepted_plan_sets_question_base_to_code_prompt(self, tmp_path) -> None:
        """handle_accepted_plan records the code prompt as the question base."""
        state = run_followup_plan(tmp_path, action="approve", agent_model="opus")
        assert state.question_base_prompt == state.current_prompt
        assert state.question_base_prompt.startswith("%model:@small\n")
        assert "@plan.md" in state.question_base_prompt

    def test_accepted_plan_stores_complete_coder_prompt_artifact(
        self,
        tmp_path,
    ) -> None:
        with patch(
            "sase.axe.run_agent_exec_plan_accept._store_followup_prompt_artifact"
        ) as store_prompt:
            state = run_followup_plan(
                tmp_path,
                action="approve",
                agent_model="opus",
            )

        store_prompt.assert_called_once_with(
            "/tmp/followup",
            state.current_prompt,
            label="Full coder prompt",
        )

    def test_stamped_decisions_block_is_single_disabled_region(self, tmp_path) -> None:
        """A stamped ask stays literal in one disabled region of the prompt."""
        from pathlib import Path as _Path

        stamped = """---
tier: tale
title: Keymap help overlay
goal: Pressing ? shows bindings.
size: small
decisions:
  literal:
    ask: "Should +sase #gh:other/repo %model:x @some/path stay literal?"
    default: true
    answer: true
decided_by: reviewer
decided_via: telegram
---
# Plan

> [!decision] literal Do it.
"""
        plan_file = _Path(write_plan_file(tmp_path))
        plan_file.write_text(stamped, encoding="utf-8")
        approval = PlanApprovalResult(action="approve", plan_file=str(plan_file))
        _, state, _ = run_plan_approval(
            tmp_path,
            approval=approval,
            agent_model="opus",
            agent_llm_provider="claude",
        )
        prompt = state.current_prompt
        assert prompt.count("%macros_enabled:false") == 1
        assert prompt.count("%macros_enabled:true") == 1
        assert "Reviewer decisions for this plan" in prompt
        assert "+sase" in prompt
        assert "#gh:sase" in prompt
        assert "@plan.md" in prompt
        assert "%model:@small" in prompt
        # The live refs stay outside the single disabled region.
        region_start = prompt.index("%macros_enabled:false")
        region_end = prompt.index("%macros_enabled:true")
        outside = prompt[:region_start] + prompt[region_end:]
        assert "#gh:sase" in outside
        assert "@plan.md" in outside
        assert "%model:@small" in outside


def _approve_coder_prompt(
    tmp_path,
    *,
    capacity: QueueCapacity | None = None,
    coder_prompt: str | None = None,
    session_weight: float | None = None,
    wait_agents: tuple[str, ...] = (),
    wait_beads: tuple[str, ...] = (),
    wait_hoods: tuple[str, ...] = (),
) -> str:
    tmp_path.mkdir(parents=True, exist_ok=True)
    plan_file = write_plan_file(tmp_path)
    approval = PlanApprovalResult(
        action="approve",
        plan_file=plan_file,
        capacity=capacity,
        coder_prompt=coder_prompt,
        wait_agents=wait_agents,
        wait_beads=wait_beads,
        wait_hoods=wait_hoods,
    )
    ctx = make_ctx(tmp_path, agent_model="opus")
    if session_weight is not None:
        ctx.agent_meta["queue_weight"] = session_weight
    _, state, _ = run_plan_approval(tmp_path, approval=approval, ctx=ctx)
    return state.current_prompt


def _assert_coder_prompt_refs(prompt: str) -> None:
    _, directives = extract_prompt_directives(prompt)
    assert "%model:@small" in prompt
    assert directives.model == "small"
    assert "#gh:sase" in prompt
    assert "@plan.md" in prompt


class TestPlanFollowupCoderCapacity:
    def test_blank_capacity_leaves_prompt_unchanged(self, tmp_path) -> None:
        prompt = _approve_coder_prompt(tmp_path, coder_prompt="%q:3  ship it")
        assert prompt == (
            "%model:@small\n#gh:sase @plan.md\n\n"
            "The above plan has been reviewed and approved. Implement it now."
            "\n\nAdditional instructions:\n%q:3  ship it\n"
        )

    def test_capacity_sets_one_budget_alongside_wait_and_priority(
        self, tmp_path
    ) -> None:
        prompt = _approve_coder_prompt(
            tmp_path,
            capacity=3,
            coder_prompt="%q(p=20) ship it",
            wait_agents=("builder",),
        )
        assert prompt.startswith("%queue(capacity=3, priority=20)\n%wait(builder)\n")
        assert prompt.count("%q") == 1
        assert "ship it" in prompt
        _assert_coder_prompt_refs(prompt)

    @pytest.mark.parametrize("existing", ["%q:7", "%q(1.5x)"])
    def test_heavy_coder_keeps_the_multiplier(self, tmp_path, existing: str) -> None:
        with patch(
            "sase.core.runner_slots._queue_weight.queue_role_weights",
            return_value={"coder": 8.0},
        ):
            prompt = _approve_coder_prompt(
                tmp_path,
                capacity=QueueCapacityMultiplier(0.6),
                coder_prompt=f"{existing} %q(p=20) ship it",
            )
        assert prompt.startswith("%queue(capacity=0.6x, priority=20)\n")
        assert prompt.count("%q") == 1
        assert "ship it" in prompt

    def test_capacity_fits_implicit_session_weight(self, tmp_path) -> None:
        prompt = _approve_coder_prompt(tmp_path, capacity=1, session_weight=2)
        assert prompt.startswith("%queue(capacity=2)\n")
        assert prompt.count("%q") == 1
        _assert_coder_prompt_refs(prompt)

    def test_capacity_uses_the_coder_weight_not_the_planner_weight(
        self, tmp_path
    ) -> None:
        with patch(
            "sase.core.runner_slots._queue_weight.queue_role_weights",
            return_value={"coder": 4.0},
        ):
            prompt = _approve_coder_prompt(tmp_path, capacity=1, session_weight=8)
        assert prompt.startswith("%queue(capacity=4)\n")


class TestPlanFollowupCoderWait:
    """Approval waits stamp a canonical ``%wait`` onto the coder successor."""

    def test_empty_wait_leaves_coder_prompt_byte_identical(self, tmp_path) -> None:
        with patch("sase.macro.directive_edit.set_prompt_wait") as set_wait:
            prompt = _approve_coder_prompt(tmp_path)

        set_wait.assert_not_called()
        assert "%wait" not in prompt
        _assert_coder_prompt_refs(prompt)
        assert prompt.startswith("%model:@small\n")

    @pytest.mark.parametrize(
        ("wait_agents", "wait_beads", "wait_hoods"),
        [
            (("sase-s7.2",), (), ()),
            ((), ("sase-64.3",), ()),
            ((), (), ("sase-11l",)),
            (("sase-s7.2", "sase-vs.1"), ("sase-64.3",), ("sase-11l",)),
        ],
        ids=("agents", "beads", "hoods", "mixed"),
    )
    def test_wait_fields_stamp_canonical_wait_directive(
        self,
        tmp_path,
        wait_agents: tuple[str, ...],
        wait_beads: tuple[str, ...],
        wait_hoods: tuple[str, ...],
    ) -> None:
        empty_prompt = _approve_coder_prompt(tmp_path / "empty")
        waited_prompt = _approve_coder_prompt(
            tmp_path / "waited",
            wait_agents=wait_agents,
            wait_beads=wait_beads,
            wait_hoods=wait_hoods,
        )
        expected = set_prompt_wait(
            empty_prompt,
            PromptWaitDirective(
                agents=wait_agents,
                beads=wait_beads,
                hoods=wait_hoods,
            ),
        )

        assert waited_prompt == expected
        assert waited_prompt != empty_prompt
        _assert_coder_prompt_refs(waited_prompt)
        _, directives = extract_prompt_directives(waited_prompt)
        assert directives.wait == list(wait_agents)
        assert directives.wait_beads == list(wait_beads)
        assert directives.wait_hoods == list(wait_hoods)
