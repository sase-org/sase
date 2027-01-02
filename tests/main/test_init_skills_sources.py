"""Tests for shipped ``sase init skills`` source discovery."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.main import init_skills_handler
from sase.main.init_skills_handler import (
    _get_target_path,
    get_skill_target_providers,
    handle_init_skills_command,
)
from sase.macro.loader import get_sase_package_skills_dir, load_skills_from_package
from sase.macro.loader_parsing import parse_yaml_front_matter
from tests.main.init_skills_handler_helpers import collapse_whitespace, make_args


@pytest.fixture(autouse=True)
def _disable_prettier_for_skill_generation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """These generation tests assert content, not Prettier integration."""

    monkeypatch.setattr(init_skills_handler, "_prettier_available", lambda: False)


@pytest.mark.parametrize(
    ("skill_name", "expected_phrases"),
    [
        (
            "sase_agents_status",
            (
                "sase agent list -j",
                "sase agent show <name>",
                "artifacts_dir",
                "cite the artifact paths",
            ),
        ),
        (
            "sase_chats",
            (
                "sase chat list -j",
                "sase chat show",
                "/sase_agents_status",
                "draft/live",
            ),
        ),
        (
            "sase_escalate",
            (
                "sase agent escalate -r 'need a stronger model'",
                "-q, --questions JSON",
                "-p, --plan FILE",
                "-r, --reason TEXT",
                "reports **Staged**",
                "finish through `/sase_final`",
                "ask with `/sase_questions` instead of escalating",
                "mutually exclusive",
                "already_escalated",
            ),
        ),
        (
            "sase_gate",
            (
                "beautiful, robust, and powerful custom notification gates",
                "dangerous or irreversible command",
                '"query": "(restart AND verify) OR reject"',
                '"default_selected": true',
                '"feedback": "required"',
                '"groups": [',
                '"panel": "deployments"',
                '"panel_icon": "🚀"',
                "`presentation.origin_agent`",
                "`presentation.copy`",
                "`y` opens the copy panel",
                "sase gate create --turn",
                "sase gate wait",
                "gate turn",
                "Print the descriptor, then stop",
                "next.output",
                "Never poll bundle files directly",
                "Never run bundle commands by hand",
                "Automatic resolution is forbidden for custom gates",
            ),
        ),
        (
            "sase_patches",
            (
                "sase patch current -f markdown",
                "sase patch search '<query>' -f markdown",
                "Patches can carry a `REFS:` section",
                "sase patch ref add --patch <name>",
                "project.patch_refs",
            ),
        ),
        (
            "sase_memory_read",
            (
                "sase memory read",
                "--reason",
                "## Children",
            ),
        ),
        (
            "sase_memory_write",
            (
                "An **approved plan you are implementing**",
                "Plan approval alone authorizes nothing",
                "accepted memory decision",
                "inherited from its epic",
                'Do not write "do not edit memory" disclaimers',
                "/sase_new_task",
                "File a `memory` task bead",
                "PROPOSED FOLLOW-UP:",
                "memory_change_uncovered",
                "sase memory init",
                "Remember that every token in context either helps or hurts us",
            ),
        ),
        (
            "sase_handoff",
            (
                "sase pipe 'implement the approved plan'",
                "--reason 'hand off to a coding pass' --model opus",
                "the pipe was not handed off",
                "keep polling that same session",
                "Do not hand off for",
                "use `/sase_monitor` instead",
                "use `/sase_run` instead",
                "-f, --fresh",
                "-m, --model MODEL",
                "-n, --name TOKEN",
                "The handoff prompt reaches the successor literally",
                "max_agent_pipe_chain",
                "After a successful handoff, do not keep working, poll, or wait",
                "reports **Staged**",
                "finish through `/sase_final`",
                "host-configured escalation",
                "/sase_escalate",
            ),
        ),
        (
            "sase_monitor",
            (
                "sase monitor start",
                "reports `Staged`",
                "must run to completion",
                "Finish through `/sase_final`",
                "Do not poll",
                "--profile verify",
                "--timeout 45m",
                "-- just check",
                "--next 'Fix anything just check reported",
                "--model '@small'",
                "-m, --model MODEL",
                "Requires `--next`",
                "`%model` text inside `--next` stays literal",
                "-- sleep 300",
                "--start-status 'SLEEPING FOR 300s'",
                "--stop-status 'SLEPT FOR 300s'",
                "--weight 0",
                "-w, --weight 0",
                "Never pass `-w 0`",
                "holds no runner capacity",
                "When no profile supplies labels",
                "present tense",
                "past tense",
                "20 characters",
                "WAITING <id>",
                "WATCHING CI",
                "--label '<id> prerequisite'",
                "sase bead dep add",
                "--start-status COLLECTING",
                "--stop-status COLLECTED",
                "-- ./collect-diagnostics.sh",
                "Omit `--next`",
                "sase monitor list",
                "--all",
                "sase monitor show <id>",
                "--follow",
                "sase monitor stop <id>",
                "do not launch their recorded follow-up agent",
                "previous conversation through `#fork:<agent session>`",
                "path to the retained captured log",
                "--idle-timeout DURATION",
                "-o, --next-output auto|tail|file|none",
                "`--reason` and `--next` text reaches the follow-up literally",
                "Use `-m/--model` to select the follow-up agent's model",
                "If the command fails or times out, the follow-up still launches",
            ),
        ),
        (
            "sase_new_task",
            (
                "sase memory read sase_beads.md",
                "sase memory read sase_sizes.md",
                "sase_artifacts.md",
                "sase artifact create",
                "sase bead search "
                "'symbol|filename|command|error-fragment' --regex --type task",
                "sase bead +1 <task-id>",
                "Do not create a task",
                "same underlying defect/root cause or desired remediation",
                "retired umbrella",
                "forbids `+1`",
                "Do not `+1` or reopen them",
                "node-specific task bead named for the failing node ID",
                "sase bead list --type task --since 1w --status all",
                "created in the last week",
                "sase bead list --type plan --tier epic --status in_progress",
                "DISCOVERED ISSUE:",
                "If both the duplicate and active-epic branches apply, record both",
                'sase bead create -T "task(<slug>)"',
                "sase artifact link add bead:<task-id> related",
                "--size <size>",
                "Default to\n   `large`",
            ),
        ),
        (
            "sase_notify",
            (
                "sase notify list -j",
                "sase notify show --id",
                "interaction_requests/<kind>/<request-id>/request.json",
                "sase gate create",
                "sase gate wait",
                "CustomGate",
                "/sase_gate",
                '"silent": true',
            ),
        ),
        (
            "sase_plan",
            (
                "sase memory read sase_sizes.md",
                "Use `tale`",
                "Use `epic`",
                "Use `legend`",
                "Choose the smallest tier that fits; if one epic suffices or no fitting pre-existing research exists, write `tier: epic`.",
                "unique slug ID",
                "Authoring a tale plan is `large` work; authoring an epic or legend plan is `xlarge` work.",
                "`tier: <tier>`",
                "`<tier>` is `tale`, `epic`, or `legend`",
                "Tale frontmatter must declare `size: xsmall | small | medium`",
                "When the user asks for a `large`/`xlarge` tale",
                "set top-level `model:`",
                "Never copy the planner's own model",
                "Legend frontmatter must also omit top-level `expect_commit`, declare `research:`",
                ">= 2` `xlarge` phases",
                "Plan Decisions",
                "only when the answer changes the tier, size, phase graph, or architecture",
                "Never embed a decision you should make yourself",
                "do not re-ask the epic's DECISIONS",
                "If the planned work would leave a memory note stating something false",
                "/sase_memory_write",
                "sase plan validate sase_plan_<name>.md --explain",
                "sase plan validate sase_plan_<name>.md",
                "expected schema and all diagnostics",
                "Do not propose a plan that has not passed validation",
                "sase plan propose sase_plan_<name>.md",
                "reports **Staged**",
                "Nothing starts until your turn ends",
                "finish through `/sase_final`",
                "the proposal was not handed off",
                "Do not poll response files yourself.",
                "/sase_escalate",
            ),
        ),
        (
            "sase_questions",
            (
                "sase questions '<json>'",
                "Put your recommended option first",
                "embed a Plan Decision",
                "staged a question gate",
                "the questions were not handed off",
                "Do not poll question request or response files",
                "question gate turn",
                "Your turn ends as `DONE`",
                "launches a follow-up agent",
                "reports **Staged**",
                "finish through `/sase_final`",
                "/sase_escalate",
            ),
        ),
        (
            "sase_project",
            (
                "sase project list --json",
                "effective_project_name",
                "sase project current",
                "sase project tree",
                "sase project set-current <project>",
                "sase project disable <project>",
                "sase project alias list",
                "/sase_run",
                "/sase_repo",
            ),
        ),
        (
            "sase_repo",
            (
                "sase repo open sase-github",
                "sase repo open dotdrop",
                "sase repo open gh:pallets/click",
                "sase repo open gh:steveyegge/beads",
                "Use that printed path as the only path",
                "Do not web-fetch",
                "raw.githubusercontent.com",
                "GitHub issue and PR discussions",
                "sase repo list",
                "sase repo log",
                "sase artifact read",
            ),
        ),
        (
            "sase_run",
            (
                "sase launch request",
                '"status": "staged"',
                '"staged_id"',
                "does not return a terminal approval outcome",
                "%i(reviewer, session=parent)",
                "Do not run `sase run`",
                "#git:home",
                "%w(",
                "sase macro list",
                "%macros_enabled:false",
                "Do not preflight with `sase macro expand`",
                "Put the reference at the start of its `---` segment",
                "max_slots_exceeded",
                "interaction_requests/launch/<request-id>/",
            ),
        ),
        (
            "sase_var",
            (
                "sase var set KEY=VALUE",
                "sase var get --format json",
                "sase var get '<build>'",
                "sase var list",
                "1,024 total nodes",
                "Map keys are stored and displayed in sorted order",
                "%id:build-@",
                '{{ agents["build"].result_path }}',
                "Telegram completion message",
                "sase var set STOP=1",
                "only affects later `%repeat` / `%r` slots",
            ),
        ),
    ],
)
def test_shipped_skill_source_is_discoverable_for_all_skill_providers(
    skill_name: str,
    expected_phrases: tuple[str, ...],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Shipped ``skill: true`` sources render to every deployable provider."""
    src = get_sase_package_skills_dir() / f"{skill_name}.md"
    assert src.is_file(), f"missing skill source: {src}"

    front_matter, body = parse_yaml_front_matter(src.read_text(encoding="utf-8"))
    assert front_matter is not None
    assert front_matter.get("name") == skill_name
    assert front_matter.get("skill") is True
    assert front_matter.get("description")
    assert body.strip(), "skill body must not be empty"
    # Compare on collapsed whitespace: prose phrases straddle line breaks that
    # move whenever the Markdown prose width changes.
    flat_body = collapse_whitespace(body)
    for phrase in expected_phrases:
        assert collapse_whitespace(phrase) in flat_body

    monkeypatch.setattr(init_skills_handler, "get_use_chezmoi", lambda: False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")

    with pytest.raises(SystemExit) as exc:
        handle_init_skills_command(make_args())
    assert exc.value.code == 0

    providers = get_skill_target_providers(True)
    assert providers, "expected at least one registered llm provider"

    for provider in providers:
        target = _get_target_path(provider, skill_name, use_chezmoi=False)
        assert target.exists(), f"{skill_name} not generated for provider {provider}"
        rendered = collapse_whitespace(target.read_text(encoding="utf-8"))
        for phrase in expected_phrases:
            assert collapse_whitespace(phrase) in rendered


def test_skill_sources_do_not_mention_auto_autonomy_policy() -> None:
    """Agents are never told their autonomy through generated skills."""
    skills_dir = get_sase_package_skills_dir()
    for source in sorted(skills_dir.glob("*.md")):
        assert "%auto" not in source.read_text(encoding="utf-8"), (
            f"Agents are never told their autonomy: {source.name} contains `%auto`"
        )


def test_retired_artifact_file_skill_source_is_not_packaged() -> None:
    skill_name = "sase_artifact_file"

    assert not (get_sase_package_skills_dir() / f"{skill_name}.md").exists()
    assert f"skill/{skill_name}" not in load_skills_from_package()


def test_renamed_handoff_skill_source_replaces_pipe() -> None:
    assert (get_sase_package_skills_dir() / "sase_handoff.md").is_file()
    assert not (get_sase_package_skills_dir() / "sase_pipe.md").exists()
    skills = load_skills_from_package()
    assert "skill/sase_handoff" in skills
    assert "skill/sase_pipe" not in skills


def test_docs_macro_bundled_skills_table_matches_packaged_sources() -> None:
    docs_path = Path(__file__).resolve().parents[2] / "docs/reference/macros/fields.md"
    table_names: list[str] = []
    in_table = False
    for line in docs_path.read_text(encoding="utf-8").splitlines():
        if line == "### Bundled Skills":
            in_table = True
            continue
        if in_table and line.startswith("## "):
            break
        if in_table and line.startswith("| `"):
            table_names.append(line.split("|", 2)[1].strip().strip("`"))

    source_names = sorted(
        path.stem
        for path in get_sase_package_skills_dir().glob("*.md")
        if path.name != "SKILL.frame.template.md"
    )
    assert table_names == source_names
