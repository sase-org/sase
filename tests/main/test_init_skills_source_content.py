"""Tests asserting shipped skill sources keep their documented guidance."""

from __future__ import annotations

import re

import pytest

from sase.macro.loader import get_sase_package_skills_dir
from sase.macro.loader_parsing import parse_yaml_front_matter
from tests.main.init_skills_handler_helpers import collapse_whitespace


def test_sase_changespecs_skill_source_is_retired() -> None:
    skills_dir = get_sase_package_skills_dir()
    assert not (skills_dir / "sase_changespecs.md").exists()
    from sase.macro.loader import load_skills_from_package

    assert "skill/sase_changespecs" not in load_skills_from_package()


def test_sase_patches_skill_teaches_canonical_commands() -> None:
    body = (get_sase_package_skills_dir() / "sase_patches.md").read_text(
        encoding="utf-8"
    )
    assert "sase patch current -f markdown" in body
    assert "sase patch search" in body
    assert "sase changespec" not in body
    assert "--changespec" not in body


def test_gate_skill_sources_do_not_reference_v1_contract() -> None:
    """Generated gate guidance must use the query-driven v2 interface."""
    skills_dir = get_sase_package_skills_dir()

    for skill_name in ("sase_gate", "sase_notify", "sase_run"):
        body = (skills_dir / f"{skill_name}.md").read_text(encoding="utf-8")
        for stale_phrase in (
            "sase notify create --gate",
            "sase notify wait",
            "choice_id",
            "selected_extra_ids",
        ):
            assert stale_phrase not in body


def test_sase_plan_skill_does_not_expose_internal_model_aliases() -> None:
    """Planning guidance describes behavior without exposing routing internals."""
    src = get_sase_package_skills_dir() / "sase_plan.md"
    body = src.read_text(encoding="utf-8")

    for internal_name in (
        "worker",
        "cheap",
        "cheaper",
        "cheapest",
        "smart",
        "smartest",
        "xsmall_worker",
        "small_worker",
        "medium_worker",
        "large_worker",
        "xlarge_worker",
    ):
        assert internal_name not in body


def test_sase_plan_skill_shows_the_research_entry() -> None:
    src = get_sase_package_skills_dir() / "sase_plan.md"
    body = src.read_text(encoding="utf-8")
    flat = collapse_whitespace(body)

    assert "SASE derives your plan's links" not in flat
    assert "If a report shaped the plan, name it" in flat
    assert (
        "research:\n  - ref: research:202612/held_launch_unproven.md\n    why: " in body
    )
    assert '"Lead research report" is not' in flat
    assert "Leave `research:` out if no report shaped the plan" in flat


def test_sase_plan_skill_teaches_the_commit_opt_out() -> None:
    src = get_sase_package_skills_dir() / "sase_plan.md"
    flat = collapse_whitespace(src.read_text(encoding="utf-8"))

    assert "`expect_commit: false`" in flat
    assert "only when that work just runs commands or verifies state" in flat
    assert "say why in the tale body or the phase `description`" in flat
    assert "typed `NO_COMMIT_REASON`" in flat
    assert "`large` and `xlarge` phases launch with `#plan`" in flat
    assert "`xsmall`, `small`, or `medium` phase" in flat


def test_sase_questions_skill_documents_copy_schema_and_authoring_rules() -> None:
    src = get_sase_package_skills_dir() / "sase_questions.md"
    front_matter, body = parse_yaml_front_matter(src.read_text(encoding="utf-8"))
    flat = collapse_whitespace(body)

    assert front_matter is not None
    assert '"copy": [' in body
    assert '"label": "Chrome settings"' in body
    for guidance in (
        "Declare `copy` for every path, URL, command, ID, or other exact value",
        "in the order the user should paste them",
        "Label long or opaque values; labels are limited to 48 characters",
        "Short values should also appear in the prose",
        "Prefer one runnable command",
        "Do not split one decision into several questions",
        "at most 20 unique items, each up to 4 KiB",
        "indexed error before staging the question",
    ):
        assert guidance in flat


def test_sase_repo_skill_description_covers_web_fetches() -> None:
    """The always-visible skill trigger closes the repository web-fetch loophole."""
    src = get_sase_package_skills_dir() / "sase_repo.md"
    front_matter, _body = parse_yaml_front_matter(src.read_text(encoding="utf-8"))

    assert front_matter is not None
    description = str(front_matter.get("description", ""))
    assert "web-fetching a repo's files or history" in description
    assert "raw.githubusercontent.com" in description
    assert "GitHub API" in description


def test_repo_and_memory_skills_teach_reading_an_opened_projects_memory() -> None:
    """Opened repos and other projects are read through ``sase memory read -p``."""
    skills_dir = get_sase_package_skills_dir()
    repo_body = (skills_dir / "sase_repo.md").read_text(encoding="utf-8")
    memory_text = (skills_dir / "sase_memory_read.md").read_text(encoding="utf-8")
    memory_fm, memory_body = parse_yaml_front_matter(memory_text)

    assert memory_fm is not None
    memory_desc = collapse_whitespace(str(memory_fm.get("description", "")))
    assert "other SASE projects" in memory_desc
    assert "without opening its repo" in memory_desc

    flat_repo = collapse_whitespace(repo_body)
    flat_memory = collapse_whitespace(memory_body)

    assert "before reading or editing" in flat_repo
    assert 'sase memory read -p <project> AGENTS.md -r "<why>"' in flat_repo
    assert "Read that file" not in flat_repo
    assert "Do not open `AGENTS.md` by hand instead" in flat_repo
    assert "reference material about that repo" in flat_repo

    assert "sase memory read -p" in flat_memory
    assert "AGENTS.md" in flat_memory
    assert "Foreign `type: core` notes" in flat_memory
    assert "Core memory cannot be read" not in flat_memory
    assert "(cd <path>" not in flat_memory


@pytest.mark.parametrize("skill_name", ["sase_git_commit"])
def test_commit_skill_sources_do_not_reference_legacy_bead_flag(
    skill_name: str,
) -> None:
    """Commit skills should rely on SASE_BEAD_ID rather than a commit flag."""
    src = get_sase_package_skills_dir() / f"{skill_name}.md"
    body = src.read_text(encoding="utf-8")
    assert "--bead-id" not in body
    assert "sase bead list --status=in_progress" not in body


def test_sase_new_task_duplicate_detection_stays_query_scoped() -> None:
    """Duplicate detection permits only search, a bounded sweep, and epic lists."""
    src = get_sase_package_skills_dir() / "sase_new_task.md"
    front_matter, body = parse_yaml_front_matter(src.read_text(encoding="utf-8"))
    flat = collapse_whitespace(body)

    assert front_matter is not None
    assert (
        "sase bead search 'symbol|filename|command|error-fragment' --regex --type task"
        in flat
    )
    assert re.search(r"sase bead list --type task(?! --since)", flat) is None
    assert re.search(r"sase bead list --type task[^`]*--format full", flat) is None
    assert "sase bead list --type plan --tier epic" in flat
    assert "sase flag new <key>" in flat


def test_sase_new_task_retired_umbrella_routes_to_related_task() -> None:
    """Retired umbrella tasks should not keep receiving corroborating ``+1`` reports."""
    src = get_sase_package_skills_dir() / "sase_new_task.md"
    front_matter, body = parse_yaml_front_matter(src.read_text(encoding="utf-8"))
    flat = collapse_whitespace(body)

    assert front_matter is not None
    assert "retired umbrella" in flat
    assert "closed task whose close reason declares it retired and forbids `+1`" in flat
    assert "Do not `+1` or reopen them" in flat
    assert "Route the report to step 7 instead" in flat
    assert "node-specific task bead named for the failing node ID" in flat
    assert (
        "sase artifact link add bead:<new-task-id> related "
        'bead:<retired-task-id> "<how it bears on this task>"'
    ) in flat


def test_sase_sudo_skill_teaches_reviewed_request_contract() -> None:
    """The sudo skill keeps agents on the typed request path."""
    src = get_sase_package_skills_dir() / "sase_sudo.md"
    front_matter, body = parse_yaml_front_matter(src.read_text(encoding="utf-8"))
    flat = collapse_whitespace(body)

    assert front_matter is not None
    assert front_matter["skill"] is True
    assert front_matter["name"] == "sase_sudo"
    assert "reviewed privileged execution" in front_matter["description"]
    assert "Never ask Bryan for a password" in flat
    assert "Never run raw `sudo`, `doas`, `pkexec`, `su`" in flat
    assert "sase sudo request" in body
    assert '"output_to_agent": "none"' in body
    assert '"machine": "apollo"' in body
    assert "Do not fall back to raw sudo" in flat
    assert "Run `sase sudo request` in the foreground" in flat
    assert "Never invoke it with a yield window, a background flag" in flat
    assert (
        'When the descriptor says `"status": "staged"`, nothing starts until this '
        "turn ends" in flat
    )
    assert "Finish through `/sase_final`" in flat
    assert "Do not wait for your own staged gate" in flat
    assert "the gate was not created" in flat
    assert "does not mean the gate was created" in flat
    assert "argv[0] must be an absolute path the requesting user cannot modify" in flat
    assert "not writable, not owned by that user" in flat
    assert "In practice, a root-owned system binary" in flat
    assert "even after `chmod a-w`" in flat
    assert "A `sase sudo request` rejection is policy, not an obstacle" in flat
    assert "never read SASE's validator source" in flat
    assert "Prefer direct system commands batched with `stop_on_failure`" in flat
    assert "install it root-owned into a fresh root-owned directory" in flat
    assert "Bryan reviews and approves twice" in flat


@pytest.mark.parametrize("skill_name", ["sase_git_commit"])
def test_commit_skill_sources_reject_legacy_sase_commit_cli(skill_name: str) -> None:
    """Commit skill sources must not recommend the removed ``sase commit`` CLI."""
    src = get_sase_package_skills_dir() / f"{skill_name}.md"
    body = src.read_text(encoding="utf-8")
    assert "sase commit" not in body


def test_git_commit_skill_invokes_observable_wrapper() -> None:
    """The git commit skill should call the wrapper, not raw ``sase commit``."""
    src = get_sase_package_skills_dir() / "sase_git_commit.md"
    body = src.read_text(encoding="utf-8")
    flat = collapse_whitespace(body)
    assert "Commit changes via the `sase_git_commit` wrapper" in flat
    assert "records skill invocation evidence" in flat
    assert "sase_git_commit -M .sase/commit_message.md" in body
    assert "Repo-relative path (file or directory) to leave out of this commit" in body
    assert "fails loudly rather than quietly committing a mistyped path" in body
    assert "deleted only after a successful commit" in body
    assert "Do not preemptively stash, fast-forward, pull, or hand-sync" in body
    assert "`2`: A rebase is paused for a real conflict" in body
    assert "sase_git_commit --resume" in body
    assert "git-ignored" in body
    assert "delegates to `sase stitch create`" in body
    assert "-B {keep,close}` / `--bead-action {keep,close}" in body
    assert "Required when `$SASE_BEAD_ID`" in body
    assert "is set. `keep` leaves the assigned bead unchanged" in body
    assert "proposals must use `-B keep`" in body
    assert "phase and plan beads are never auto-closed" not in flat
    assert (
        "failed lifecycle validation or close publication must be resolved explicitly"
        in flat
    )
    assert "explicit host instruction naming `/sase_git_commit`" in flat
    assert "the provider-neutral `/sase_final` flow is not such an instruction" in flat
    assert "A `commit` action in a `/sase_final` manifest is declarative" in flat
    assert "`builtin@commit` executes the corresponding `sase stitch create`" in flat
    assert "sase commit -M" not in body
    assert "-M commit_message.md" not in body
    assert "sase commit --resume" not in body
    assert "sase commit" not in body
    assert "sase stitch create -M" not in body


def test_git_commit_skill_conflict_repair_verifies_target_repository() -> None:
    """Merge-conflict recovery must verify the repaired repository before continuing."""
    src = get_sase_package_skills_dir() / "sase_git_commit.md"
    body = src.read_text(encoding="utf-8")
    flat = collapse_whitespace(body)

    stage_index = body.index("3. **Stage resolved files**")
    verify_index = body.index("4. **Verify the staged resolution**")
    continue_index = body.index("5. **Continue the rebase/merge**")
    clean_index = body.index("6. **Verify the working tree is clean**")
    resume_index = body.index("7. **Finalize the sase stitch create**")
    assert stage_index < verify_index < continue_index < clean_index < resume_index

    assert "target repository's applicable instructions" in flat
    assert "mandatory all-changes gate remains mandatory" in flat
    assert "JSON or Markdown repairs" in flat
    assert (
        "Do not substitute a parent, launch-workspace, or sibling repository's gate"
        in flat
    )
    assert "task runners discovering ancestor configuration" in flat
    assert (
        "If there is no applicable gate, validate the resolved files directly" in flat
    )
    assert "parsing plus relevant schema or invariants" in flat
    assert "JSON artifact-link indexes" in flat
    assert "preserve distinct records and counts" in flat
    assert "detect duplicate identities" in flat
    assert "Parse success alone is insufficient" in flat
    assert (
        "required gate that fails or cannot run because of missing tools or dependencies"
        in flat
    )
    assert "is a verification failure, not an absent gate" in flat
    assert "checks performed and their results" in flat
    assert "repeat steps 1–5 until clean" in flat
    assert "sase_git_commit --resume" in body


def test_sase_final_skill_documents_declaration_commands() -> None:
    """The final declaration skill should stay terminal-action focused."""
    src = get_sase_package_skills_dir() / "sase_final.md"
    front_matter, body = parse_yaml_front_matter(src.read_text(encoding="utf-8"))
    flat = collapse_whitespace(body)

    assert front_matter is not None
    assert front_matter["skill"] is True
    assert front_matter["log_skill_use"] is False
    assert (
        "before every normal response that ends a SASE provider turn"
        in front_matter["description"]
    )
    assert "Root agent only" in front_matter["description"]
    assert "helpers" in front_matter["description"]
    assert "return your result to your parent" in flat
    assert "mandatory for final answers" in flat
    assert "incomplete-status responses" in flat
    assert "Never use it to wait for a command" in flat
    assert "Never end a turn to wait for a command" in flat
    assert (
        "Never submit a declaration while a command you started is still running"
        in flat
    )
    assert "I will wait" not in flat
    assert "replies that intend to resume in a later turn" not in flat
    assert "Every root turn ends through this skill, including handoff turns" in flat
    assert "sase final context -f json" in body
    assert "sase final submit <manifest-file>" in body
    assert "beta" not in flat
    assert "A `commit` action in the manifest is declarative" in flat
    assert (
        "Do not invoke `/sase_git_commit` after reading a required final context"
        in flat
    )
    assert "uncommitted work is lost work" in flat
    assert "does not need the user to ask" in flat
    assert "repository_evidence" in flat
    assert "Every dirty ACE or pager screenshot golden" in flat
    assert "belongs in that repository's commit" in flat
    assert "appears unrelated to your authored source work" in flat
    assert "Inspect unrelated golden updates" in flat
    assert "UNRELATED_SCREENSHOT_UPDATES=<reason>" in body
    assert (
        "No trailer is required when the screenshot changes are part of the work"
        in (flat)
    )
    assert "protected_paths" in flat
    assert "foreign_work" in flat
    assert "unsafe_content" in flat
    assert "belongs_to_another_turn" in flat
    assert "`refuse`" not in body
    assert (
        "If submit reports `stale_final_context`, rerun `sase final context -f json`"
        in flat
    )
    assert "it is not an instruction to run any commit skill manually" in flat
    assert (
        "Do not mutate files or repositories after a successful declaration submit"
        in flat
    )
