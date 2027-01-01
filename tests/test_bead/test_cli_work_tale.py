"""``sase bead work <tale>`` starts the coder of a tale on the tale's task."""

from __future__ import annotations

from typing import Any

import pytest

from tests._plan_coder_helpers import (
    coder_world,  # noqa: F401 (registers the coders fixture)
    takeover_world,  # noqa: F401 (registers the world fixture)
)
from tests._tale_work_helpers import (
    TaleWorld,
    tale_world,  # noqa: F401 (registers the tales fixture)
)


def _fail_launches(
    monkeypatch: pytest.MonkeyPatch, reason: str = "no workspace"
) -> list[str]:
    """Make each attempt to start an agent fail; return the prompts tried."""
    tried: list[str] = []

    def launch(prompt: str, **_options: Any) -> Any:
        tried.append(prompt)
        raise RuntimeError(reason)

    monkeypatch.setattr("sase.agent.launch_cwd.launch_agents_from_cwd", launch)
    return tried


# --- An approved tale ------------------------------------------------------------


def test_an_approved_tale_starts_its_coder(tales: TaleWorld) -> None:
    bead = tales.task()
    proposal = tales.proposal(bead)
    ref = tales.approve(proposal)
    plans = {path: text for path, text in tales.state().items() if path.endswith(".md")}

    ran = tales.run(ref, "-y")

    assert ran.code == 0, ran.text
    [prompt] = ran.prompts
    assert f"%id(bead={bead})" in prompt
    assert f"#coder({ref})" in prompt
    [env] = ran.envs
    assert env["SASE_LAUNCH_BEAD_ID"] == bead
    assert env["SASE_PLAN"] == str(proposal)
    assert f"task    {bead} · open · Bug task" in ran.out
    assert f"plan    {ref} · approved" in ran.out
    assert "before  no coder found" in ran.out
    assert "owner" not in ran.out
    assert "✓ Launched agent" in ran.out
    after = tales.state()
    assert {path: after[path] for path in plans} == plans
    assert tales.receipt(proposal).coder_error is None


def test_a_dry_run_shows_the_prompt_and_writes_nothing(tales: TaleWorld) -> None:
    bead, ref = tales.approved_tale()
    before = tales.state()

    ran = tales.run(ref, "-n")

    assert (ran.code, ran.prompts) == (0, []), ran.text
    assert f"%id(bead={bead})" in ran.out
    assert f"#coder({ref})" in ran.out
    assert "Nothing was changed" in ran.out
    assert tales.state() == before


@pytest.mark.parametrize("outcome", ["failed", "completed", "killed"])
def test_a_coder_that_ended_is_named_to_the_next_one(
    tales: TaleWorld, outcome: str
) -> None:
    bead = tales.task("old")
    tales.coders.beads.ended_turn("old", outcome=outcome)
    tales.coders.index()
    ref = tales.approve(tales.proposal(bead), coder_agent="old")

    ran = tales.run(ref, "-y")

    assert ran.code == 0, ran.text
    [prompt] = ran.prompts
    assert (
        f"An earlier agent already worked on bead {bead} for this plan: old" in prompt
    )
    assert "Check what has landed" in prompt
    assert "before  old (" in ran.out
    assert "owner   old → the new agent" in ran.out


def test_an_agent_started_by_hand_is_earlier_work_too(tales: TaleWorld) -> None:
    bead = tales.task()
    tales.coders.beads.ended_turn("by-hand", launch_bead_id=bead)
    tales.coders.index()
    ref = tales.approve(tales.proposal(bead))

    [prompt] = tales.run(ref, "-y").prompts

    assert "for this plan: by-hand." in prompt


def test_the_coder_joins_the_planner_or_starts_alone(tales: TaleWorld) -> None:
    joined = tales.coders.planner("planner")
    gone = tales.coders.planner("gone", dismissed=True)
    first, one = tales.approved_tale(name="one", planner=joined)
    second, two = tales.approved_tale(name="two", planner=gone)

    [session] = tales.run(one, "-y").prompts
    [alone] = tales.run(two, "-y").prompts

    assert f"session=planner, bead={first})" in session
    assert f"%id(bead={second})" in alone


def test_a_failed_session_attach_keeps_the_bead(
    tales: TaleWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agent import launch_cwd

    bead, ref = tales.approved_tale(planner=tales.coders.planner())
    working = launch_cwd.launch_agents_from_cwd
    tried: list[str] = []

    def launch(prompt: str, **options: Any) -> Any:
        tried.append(prompt)
        if "session=" in prompt:
            raise RuntimeError("the session cannot be joined")
        return working(prompt, **options)

    monkeypatch.setattr("sase.agent.launch_cwd.launch_agents_from_cwd", launch)

    ran = tales.run(ref, "-y")

    assert ran.code == 0, ran.text
    assert len(tried) == 2
    assert all(f"bead={bead})" in prompt for prompt in tried)
    assert "session=" not in ran.prompts[0]


def test_a_wait_is_part_of_the_prompt(tales: TaleWorld) -> None:
    _bead, ref = tales.approved_tale()

    ran = tales.run(ref, "-y", "-w", "helper")

    assert ran.code == 0, ran.text
    assert "%wait(helper)" in ran.prompts[0]
    assert "waits   helper" in ran.out


def test_a_failed_launch_is_reported_and_can_be_repeated(
    tales: TaleWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    bead, ref = tales.approved_tale()
    with monkeypatch.context() as patch:
        _fail_launches(patch)
        failed = tales.run(ref, "-y")

    assert failed.code == 1
    assert "✓" not in failed.out
    assert f"no coder was started for task {bead}: no workspace" in failed.err
    assert f"sase bead work {ref}" in failed.err

    again = tales.run(ref, "-y")

    assert again.code == 0, again.text
    assert len(again.prompts) == 1


# --- A tale that nobody approved -------------------------------------------------


def test_launching_an_unreviewed_tale_approves_it(tales: TaleWorld) -> None:
    bead = tales.task()
    proposal = tales.proposal(bead)

    shown = tales.run(str(proposal), "-n")
    assert "not approved yet · launching approves it" in shown.out
    assert not (tales.archive / "202612").exists()

    ran = tales.run(str(proposal), "-y")

    assert ran.code == 0, ran.text
    [prompt] = ran.prompts
    assert f"%id(bead={bead})" in prompt
    assert "#coder(plan:202612/work.md)" in prompt
    assert "✓ Approved plan:202612/work.md" in ran.out
    assert (tales.archive / "202612/work.md").is_file()
    assert tales.receipt(proposal).plan_archive_ref == "plan:202612/work.md"


def test_a_coder_that_fails_after_the_approval_can_be_started_again(
    tales: TaleWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal = tales.proposal(tales.task())
    with monkeypatch.context() as patch:
        _fail_launches(patch)
        failed = tales.run(str(proposal), "-y")

    assert failed.code == 1
    assert "✓" not in failed.out
    assert "The plan is approved and committed as plan:202612/work.md" in failed.err
    assert "sase bead work plan:202612/work.md" in failed.err

    again = tales.run("plan:202612/work.md", "-y")

    assert again.code == 0, again.text
    assert len(again.prompts) == 1


DECISION = """\
decisions:
  unused:
    ask: What should happen to the old code?
    choices:
      keep: Keep it
      drop: Drop it
    default: keep
    why: somebody may still need it
"""


def test_the_default_answers_are_listed(tales: TaleWorld) -> None:
    proposal = tales.proposal(tales.task(), extra=DECISION)

    ran = tales.run(str(proposal), "-n")

    assert ran.code == 0, ran.text
    assert "answer  unused = keep (default)" in ran.out


# --- Confirming ------------------------------------------------------------------


@pytest.mark.parametrize("answer", [True, False])
def test_a_person_confirms_or_declines(
    tales: TaleWorld, monkeypatch: pytest.MonkeyPatch, answer: bool
) -> None:
    _bead, ref = tales.approved_tale()
    asked: list[str] = []
    monkeypatch.setattr(
        "sase.bead.cli_work_plan._confirm",
        lambda question: asked.append(question) or answer,
    )
    before = tales.state()

    ran = tales.run(ref)

    assert ran.code == 0
    assert asked == ["Launch this agent? [y/N] "]
    assert len(ran.prompts) == int(answer)
    assert ("Aborted." in ran.out) is not answer
    assert (tales.state() == before) is not answer


def test_without_a_terminal_it_needs_yes(tales: TaleWorld) -> None:
    _bead, ref = tales.approved_tale()

    ran = tales.run(ref)

    assert (ran.code, ran.prompts) == (1, [])
    assert "--yes" in ran.err


def test_an_agent_may_only_preview(
    tales: TaleWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _bead, ref = tales.approved_tale()
    monkeypatch.setenv("SASE_AGENT", "1")

    assert "must be done by the user" in tales.refused(ref, "-y")
    assert tales.run(ref, "-n").code == 0


# --- Options and JSON ------------------------------------------------------------


@pytest.mark.parametrize(
    "option",
    [
        ("--capacity", "2"),
        ("--weight", "0.5"),
        ("--parent", "x-1"),
        ("--artifacts-dir", "/tmp/x"),
        ("--cl-name", "x"),
    ],
)
def test_options_of_an_epic_are_refused(
    tales: TaleWorld, option: tuple[str, str]
) -> None:
    _bead, ref = tales.approved_tale()

    refusal = tales.refused(ref, "-y", *option)

    assert f"{option[0]} only applies to an epic or legend plan" in refusal


def test_no_push_is_refused_only_when_the_plan_would_be_committed(
    tales: TaleWorld,
) -> None:
    _bead, ref = tales.approved_tale()
    proposal = tales.proposal(tales.task(), "fresh")

    assert "--no-push" in tales.refused(str(proposal), "-y", "--no-push")
    assert len(tales.run(ref, "-y", "--no-push").prompts) == 1


def test_json_describes_the_launch(tales: TaleWorld) -> None:
    bead, ref = tales.approved_tale()

    shown = tales.run(ref, "-n", "-j").json
    ran = tales.run(ref, "-j")

    expected = {
        "ok": True,
        "mode": "plan_file",
        "tier": "tale",
        "task_id": bead,
        "plan": ref,
        "project": "proj",
    }
    assert shown == {
        **expected,
        "dry_run": True,
        "launch_state": "dry_run",
        "launched": False,
        "agent_name": "",
        "workspace_num": None,
    }
    assert ran.json == {
        **expected,
        "dry_run": False,
        "launch_state": "launched",
        "launched": True,
        "agent_name": ran.json["agent_name"],
        "workspace_num": ran.json["workspace_num"],
    }
    assert len(ran.prompts) == 1


def test_json_describes_a_refusal(tales: TaleWorld) -> None:
    ran = tales.run(str(tales.proposal(None)), "-j")

    assert ran.code == 1
    assert ran.json["ok"] is False
    assert ran.json["tier"] == "tale"
    assert "names no task bead" in ran.json["error"]


def test_targets_of_different_kinds_run_in_order_until_one_fails(
    tales: TaleWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _bead, ref = tales.approved_tale()
    epic = tales.coders.plan(name="big", tier="epic")
    order: list[str] = []
    monkeypatch.setattr(
        "sase.bead.cli_work_from_plan.work_from_plan_file",
        lambda target, **_options: order.append(str(target)) or _stop(),
    )

    def _stop() -> None:
        from sase.bead.cli_work_from_plan import PlanFileWorkError

        raise PlanFileWorkError("the epic is broken")

    ran = tales.run(ref, str(epic), "some-task", "-y")

    assert ran.code == 1
    assert len(ran.prompts) == 1
    assert order == [str(epic)]
    assert "the epic is broken" in ran.err


# --- The hint of a task launch ---------------------------------------------------


@pytest.mark.parametrize("tier", ["tale", "epic", None])
def test_a_task_launch_points_to_its_approved_tale(
    tales: TaleWorld, capsys: pytest.CaptureFixture[str], tier: str | None
) -> None:
    from sase.bead.cli_work_tale_hint import print_approved_tale_hint

    bead = tales.task()
    proposal = tales.proposal(bead)
    if tier == "epic":
        proposal.write_text(
            proposal.read_text(encoding="utf-8")
            .replace("tier: tale", "tier: epic")
            .replace("bead:", "parent_bead:"),
            encoding="utf-8",
        )
    ref = tales.archived(proposal)
    store = tales.coders.beads.store
    tales.link(bead, ref if tier else "plan:202612/elsewhere.md")
    capsys.readouterr()

    print_approved_tale_hint(store, store.show(bead), project="proj")

    line = (
        "This task has an approved plan. To implement it instead: "
        f"sase bead work {ref}\n"
    )
    assert capsys.readouterr().out == (line if tier == "tale" else "")


def test_a_failed_lookup_prints_no_hint(
    tales: TaleWorld,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from sase.bead.cli_work_tale_hint import print_approved_tale_hint

    def broken(*_args: object) -> None:
        raise OSError("unreadable")

    monkeypatch.setattr(
        "sase.bead.cli_detail_approved_plans.approved_plans_for_detail", broken
    )
    store = tales.coders.beads.store

    print_approved_tale_hint(store, store.show(tales.task()), project="proj")

    assert capsys.readouterr().out == ""
