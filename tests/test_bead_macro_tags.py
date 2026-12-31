"""Tests for bead-automation macro tag wiring (sase-r.2)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from sase.bead.macros import (
    BeadMacroNotFoundError,
    _resolve_bead_macro,
    resolve_land_epic_macro,
    resolve_land_task_macro,
    resolve_work_phase_macro,
    resolve_work_task_macro,
)
from sase.macro.directives import extract_prompt_directives
from sase.macro.loader import get_all_prompts
from sase.macro.tags import MacroTag, parse_tags
from sase.macro.workflow_models import Workflow, WorkflowStep

# ── Tag enum parsing ───────────────────────────────────────────────────


def test_new_tags_parse_from_string() -> None:
    assert parse_tags("create_epic_bead") == frozenset({MacroTag.create_epic_bead})
    assert parse_tags("work_phase_bead") == frozenset({MacroTag.work_phase_bead})
    assert parse_tags("work_task_bead") == frozenset({MacroTag.work_task_bead})
    assert parse_tags("land_epic") == frozenset({MacroTag.land_epic})


def test_new_tags_parse_from_list() -> None:
    parsed = parse_tags(["create_epic_bead", "land_epic"])
    assert parsed == frozenset(
        {
            MacroTag.create_epic_bead,
            MacroTag.land_epic,
        }
    )


# ── Built-ins resolvable by tag ────────────────────────────────────────


def test_builtin_work_phase_resolves() -> None:
    wf = resolve_work_phase_macro()
    assert wf.name == "bd/work_phase_bead"
    assert MacroTag.work_phase_bead in wf.tags


def test_builtin_land_epic_resolves() -> None:
    wf = resolve_land_epic_macro()
    assert wf.name == "bd/land_epic"
    assert MacroTag.land_epic in wf.tags


def test_builtin_land_task_resolves() -> None:
    wf = resolve_land_task_macro()
    assert wf.name == "bd/land_task"
    assert MacroTag.land_task in wf.tags


def test_builtin_work_task_resolves() -> None:
    wf = resolve_work_task_macro()
    assert wf.name == "bd/work_task"
    assert MacroTag.work_task_bead in wf.tags


def test_builtin_macros_loaded_from_config() -> None:
    """Confirm the bead automation built-ins are present in the loader registry."""
    prompts = get_all_prompts()
    assert "bd/new_epic" not in prompts
    assert "bd/next" not in prompts
    assert "bd/land_epic" in prompts
    assert "bd/work_phase_bead" in prompts
    assert "bd/work_task" in prompts
    assert MacroTag.land_epic in prompts["bd/land_epic"].tags
    assert MacroTag.work_phase_bead in prompts["bd/work_phase_bead"].tags
    assert MacroTag.work_task_bead in prompts["bd/work_task"].tags


def _builtin_prompt_body(name: str) -> str:
    body = get_all_prompts()[name].steps[0].prompt_part
    assert body is not None
    return body


def _single_spaced(text: str) -> str:
    return " ".join(text.split())


def _assert_no_wait_directives(name: str, task_instruction: str) -> None:
    cleaned, directives = extract_prompt_directives(_builtin_prompt_body(name))

    assert directives.wait_priority is None
    assert directives.wait == []
    assert directives.wait_beads == []
    assert directives.wait_duration is None
    assert directives.wait_until is None
    assert directives.wait_runners is None
    assert task_instruction in cleaned


@pytest.mark.parametrize(
    ("name", "task_instruction"),
    [
        (
            "bd/work_phase_bead",
            "Can you complete the work for bead {{ bead_id }}",
        ),
        (
            "bd/land_epic",
            "You are the land agent for epic bead {{ bead_id }}",
        ),
        (
            "bd/land_task",
            "You are the land agent for task bead {{ bead_id }}",
        ),
        (
            "bd/work_task",
            "Can you complete the work for task bead {{ bead_id }}",
        ),
    ],
)
def test_bead_worker_builtin_macros_do_not_author_wait_directives(
    name: str,
    task_instruction: str,
) -> None:
    _assert_no_wait_directives(name, task_instruction)


@pytest.mark.parametrize(
    "name",
    ["bd/work_phase_bead", "bd/land_epic", "bd/land_task", "bd/work_task"],
)
def test_bead_worker_macros_do_not_mention_autonomy(name: str) -> None:
    body = _builtin_prompt_body(name)

    assert "autonomy" not in body.lower()
    assert "%auto" not in body


@pytest.mark.parametrize(
    "name",
    ["bd/work_phase_bead", "bd/land_epic", "bd/land_task", "bd/work_task"],
)
def test_bead_worker_macros_teach_the_change_reminder(name: str) -> None:
    assert (
        "If SASE says your bead changed, read it before you continue."
        in _single_spaced(_builtin_prompt_body(name))
    )


def test_builtin_land_prompt_does_not_author_queue_weight() -> None:
    body = _builtin_prompt_body("bd/land_epic")
    cleaned, directives = extract_prompt_directives(body)

    assert "%q(w=2.0)" not in body
    assert "%queue(weight=" not in body
    assert directives.queue_weight is None
    assert directives.queue_weight_explicit is False
    assert cleaned.lstrip().startswith("You are the land agent")
    assert "Do not run `just check-full`" in body


def test_builtin_phase_and_land_prompts_capture_follow_ups() -> None:
    prompts = get_all_prompts()
    phase_body = prompts["bd/work_phase_bead"].steps[0].prompt_part
    land_body = prompts["bd/land_epic"].steps[0].prompt_part
    assert phase_body is not None
    assert land_body is not None

    assert "sase bead note {{ bead_id }} 'PROPOSED FOLLOW-UP:" in phase_body
    assert "collect every `PROPOSED FOLLOW-UP:` note entry" in land_body
    assert "audit every `NO COMMIT (<kind>): <detail>` child note" in land_body
    assert "review the epic bead's own notes" in land_body
    assert "review every child note" in land_body
    assert "Unresolved issues caused by this epic remain epic work" in land_body
    assert "use `/sase_new_task`" in land_body
    assert "sase bead epic-symbols {{ bead_id }}" in land_body
    assert "`sase bead close` refuses while any of these entries remain" in land_body
    assert "sase bead create -T task" not in land_body


def test_builtin_phase_and_land_prompts_honor_epic_decisions() -> None:
    phase_prose = _single_spaced(_builtin_prompt_body("bd/work_phase_bead"))
    land_body = _builtin_prompt_body("bd/land_epic")

    assert (
        "Honor the epic's DECISIONS shown by `sase bead read`; they are final, "
        "and only memory notes they authorize may be edited." in phase_prose
    )
    assert "confirm the work honored the epic's DECISIONS" in land_body


def test_builtin_phase_prompt_keeps_single_bead_ownership() -> None:
    body = _builtin_prompt_body("bd/work_phase_bead")
    prose = _single_spaced(body)

    assert "close only this bead with" in body
    assert "sase bead epic-symbols {{ bead_id }}" in body
    assert "Do NOT close the parent epic or any ancestor plan bead" in body
    assert (
        "Any instruction in a phase description or child plan to close an ancestor "
        "is preparation and evidence for that ancestor's land agent"
    ) in prose
    assert "not authorization for a phase worker" in prose
    assert "reproduces identically on the clean base tree" in prose
    assert "nothing relaunches a phase left open" in prose
    assert "Before planning, check the phase's notes" in prose
    assert "that remainder did not fit one agent" in prose
    assert "author a child epic whose phases each fit one coding agent" in prose
    assert "instead of another single-agent tale" in prose
    assert "unless one coder can clearly finish everything left" in prose
    assert "already closed when this run started" in prose
    assert "Only the host notice tells you that" in prose
    assert "you copied the wrong ID" in prose
    assert "sase bead open {{ bead_id }}" in body


def test_builtin_land_prompt_plans_remaining_work_only() -> None:
    body = _builtin_prompt_body("bd/land_epic")

    assert "Plan only the remaining work" in body
    assert "Do not include this epic's close, symvision pass" in body
    assert "as a child phase" in body
    assert "child epic's `parent_bead` link is the handoff" in body
    assert "Make step 3 the plan's final phase" not in body


def test_builtin_land_prompt_prefers_tale_plans() -> None:
    body = _builtin_prompt_body("bd/land_epic")
    prose = _single_spaced(body)

    assert "Prefer `tier: tale`" in body
    assert "`xsmall`, `small`, or `medium`" in body
    assert "has no land agent of its own" in prose
    assert "nothing resumes this landing after its coder finishes" in prose
    assert "finish through `/sase_final`" in prose
    assert "integration edits commit before the host adopts the proposal" in prose
    assert "sase bead close {{ bead_id }}" in body
    assert "just symvision" in body
    assert "status: done" in body
    assert "finish the step-3 follow-up triage yourself" in prose
    assert 'sase bead note {{ bead_id }} "..."' in body


def test_builtin_land_prompt_resumes_nested_parent_handoffs() -> None:
    body = _builtin_prompt_body("bd/land_epic")
    prose = _single_spaced(body)

    assert "inspect the linked `parent_bead`" in body
    assert "If the parent is a phase bead" in body
    assert "close only that parent phase normally" in body
    assert "leave the containing epic to its already-waiting land agent" in body
    assert "If the parent is a plan bead" in body
    assert "review the parent's previous landing note" in prose
    assert "rerun descendant and linked-plan readiness checks" in prose
    assert "close it normally with `sase bead close <parent-bead>" in prose
    assert "sase bead epic-symbols <parent-bead>" in prose
    assert "repeat through directly parented plan ancestors" in body
    assert "Stop at the first incomplete or ambiguous parent" in body
    assert "never use `--force` to advance a successful nested landing" in body


def test_builtin_land_prompt_handles_delegated_task_parents() -> None:
    body = _builtin_prompt_body("bd/land_epic")
    prose = _single_spaced(body)

    assert "If the parent is a task bead" in body
    assert "close_on_delegated_child" in body
    assert "sase bead return <parent-bead> -o done" in prose
    assert "delegated parent close can roll up the task in the same step" in prose
    assert "delegated rollup was withheld" in prose


def test_builtin_land_task_prompt_decides_on_evidence_and_returns_once() -> None:
    prose = _single_spaced(_builtin_prompt_body("bd/land_task"))

    for kind in ("`diffs`", "`commits`", "`artifacts`", "`plan_file`", "Answers"):
        assert kind in prose
    assert "never average opinions" in prose
    assert "Return `partial` and name the choice" in prose
    assert "Say in the return which attempt won and why" in prose
    assert "git commit" not in prose


def test_builtin_task_prompt_omits_commit_deferral_line() -> None:
    body = get_all_prompts()["bd/work_task"].steps[0].prompt_part
    assert body is not None

    assert (
        "Do not commit your changes unless/until the finalizer asks you to." not in body
    )


def test_builtin_task_prompt_covers_closed_bead_attach() -> None:
    body = get_all_prompts()["bd/work_task"].steps[0].prompt_part
    assert body is not None
    prose = _single_spaced(body)

    assert "already closed when this run started" in prose
    assert "Only the host notice tells you that" in prose
    assert "you copied the wrong ID" in prose
    assert "sase bead open {{ bead_id }}" in body
    assert "safe no-op or the real close" in prose


def test_builtin_plan_review_uses_prompt_archive_and_plan_glob(
    tmp_path: Path,
) -> None:
    month = tmp_path / "sdd" / "plans" / "202607"
    plan = month / "example.md"
    month.mkdir(parents=True)
    plan.write_text("plan\n", encoding="utf-8")

    body = get_all_prompts()["bd/review/plan"].steps[0].prompt_part
    assert "sase agent prompts show {{ file_base }}" in body
    assert "@sdd/plans/*/prompts/{{ file_base }}.md" not in body
    assert "@sdd/plans/*/{{ file_base }}.md" in body
    assert list(tmp_path.glob("sdd/plans/*/example.md")) == [plan]


# ── User overrides win via precedence chain ────────────────────────────


def _user_macro(name: str, tag: MacroTag) -> Workflow:
    return Workflow(
        name=name,
        steps=[WorkflowStep(name="main", prompt_part=f"override for {tag.value}")],
        tags=frozenset({tag}),
        source_path="local_config",
    )


def test_user_override_wins() -> None:
    """A user macro tagged with the same tag replaces the built-in."""
    override = _user_macro("user/work_phase_override", MacroTag.work_phase_bead)
    # Single-entry registry simulates "only the override has this tag"
    # (the loader's precedence chain yields exactly one workflow per tag
    # when a user has overridden it, so get_by_tag_strict picks it).
    with patch(
        "sase.macro.loader.get_all_prompts",
        return_value={override.name: override},
    ):
        wf = resolve_work_phase_macro()
    assert wf is override


def test_duplicate_tag_raises() -> None:
    """Two macros with the same tag → strict resolver raises ValueError."""
    a = _user_macro("user/a", MacroTag.land_epic)
    b = _user_macro("user/b", MacroTag.land_epic)
    with patch(
        "sase.macro.loader.get_all_prompts",
        return_value={a.name: a, b.name: b},
    ):
        with pytest.raises(ValueError, match="Multiple macros"):
            resolve_land_epic_macro()


def test_missing_tag_raises_clear_error() -> None:
    """No macro with the tag → BeadMacroNotFoundError."""
    with patch("sase.macro.loader.get_all_prompts", return_value={}):
        with pytest.raises(BeadMacroNotFoundError, match="create_epic_bead"):
            _resolve_bead_macro(MacroTag.create_epic_bead)
