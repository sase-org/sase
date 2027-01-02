"""Tests for non-root CLI parser help rendering."""

from __future__ import annotations

import re

import pytest

from sase.main.parser import create_parser
from tests.main.parser_help_helpers import (
    assert_metavar_option_documented as _assert_metavar_option_documented,
)
from tests.main.parser_help_helpers import flat_help, help_subcommand_rows, parser_for


def test_agents_help_renders_sorted_subcommands() -> None:
    """A formerly unsorted help view renders its user-facing rows sorted."""
    agents_parser = parser_for(("sase", "agent"))
    expected_commands = {
        "archive",
        "artifacts",
        "auto-restart",
        "drain",
        "escalate",
        "escalation",
        "hijack",
        "hold",
        "index",
        "kill",
        "list",
        "load",
        "names",
        "persist-cleanup",
        "persist-directive",
        "persist-hijack",
        "persist-recover",
        "prompts",
        "readopt",
        "recover",
        "restart",
        "revert",
        "search",
        "show",
        "sync",
        "tab",
        "tribe",
        "url",
        "wait",
    }

    help_commands = help_subcommand_rows(agents_parser.format_help(), expected_commands)

    assert help_commands == sorted(expected_commands)
    assert (
        "{archive,artifacts,auto-restart,drain,escalate,escalation,hijack,hold,index,kill,list,load,names,persist-cleanup,"
        "persist-directive,persist-hijack,persist-recover,prompts,readopt,recover,restart,"
        "revert,search,show,sync,tab,tribe,url,wait}" in agents_parser.format_help()
    )


def test_agent_prompts_help_documents_group_and_validation_flags() -> None:
    prompts = parser_for(("sase", "agent", "prompts"))
    validate_help = flat_help(
        parser_for(("sase", "agent", "prompts", "validate")).format_help()
    )

    assert "{list,migrate,show,validate}" in prompts.format_help()
    assert "-j, --json" in validate_help
    _assert_metavar_option_documented(validate_help, "-m", "--month", "YYYYMM")
    _assert_metavar_option_documented(validate_help, "-p", "--project", "PROJECT")
    assert "-s, --show-warnings" in validate_help


def test_agent_escalation_help_documents_read_only_report_options() -> None:
    group = parser_for(("sase", "agent", "escalation"))
    list_help = flat_help(
        parser_for(("sase", "agent", "escalation", "list")).format_help()
    )

    assert "{list}" in group.format_help()
    assert "-j, --json" in list_help
    _assert_metavar_option_documented(list_help, "-s", "--since", "DURATION")


def test_axe_parser_has_no_ensure_watchdog() -> None:
    axe_parser = parser_for(("sase", "axe"))
    status_help = flat_help(parser_for(("sase", "axe", "status")).format_help())
    expected_commands = {
        "batch",
        "job",
        "maintenance",
        "restart",
        "routine",
        "status",
        "start",
        "stop",
    }

    help_commands = help_subcommand_rows(axe_parser.format_help(), expected_commands)

    assert help_commands == sorted(expected_commands)
    assert (
        "{batch,job,maintenance,restart,routine,start,status,stop}"
        in axe_parser.format_help()
    )
    with pytest.raises(KeyError):
        parser_for(("sase", "axe", "ensure"))
    assert "Alias of `sase scheduler status`" in status_help
    assert "-j, --json" in status_help
    assert "machine-readable JSON object" in status_help


def test_axe_job_and_routine_public_commands_keep_hidden_legacy_aliases() -> None:
    job = create_parser().parse_args(
        ["axe", "job", "run", "hook_checks", "--routine", "hooks", "-V"]
    )
    chop = create_parser().parse_args(
        ["axe", "chop", "run", "hook_checks", "--lumberjack", "hooks", "--chop-verbose"]
    )
    routine = create_parser().parse_args(["axe", "routine", "run", "hooks"])
    lumberjack = create_parser().parse_args(["axe", "lumberjack", "run", "hooks"])

    assert job.axe_subcommand == "job"
    assert job.axe_chop_subcommand == "run"
    assert job.chop_name == "hook_checks"
    assert job.routine == "hooks"
    assert job.lumberjack is None
    assert job.chop_verbose is True
    assert chop.axe_subcommand == "chop"
    assert chop.lumberjack == "hooks"
    assert chop.chop_verbose is True
    assert routine.axe_subcommand == "routine"
    assert routine.axe_lumberjack_subcommand == "run"
    assert routine.lumberjack_name == "hooks"
    assert lumberjack.axe_subcommand == "lumberjack"
    assert lumberjack.lumberjack_name == "hooks"


def test_agent_tribe_help_uses_public_tribe_vocabulary() -> None:
    tribe_parser = parser_for(("sase", "agent", "tribe"))
    set_help = flat_help(parser_for(("sase", "agent", "tribe", "set")).format_help())
    args = create_parser().parse_args(
        ["agent", "tribe", "set", "--name", "worker", "--tribe", "review"]
    )

    assert "{list,set,unset}" in tribe_parser.format_help()
    _assert_metavar_option_documented(set_help, "-n", "--name", "NAME")
    _assert_metavar_option_documented(set_help, "-t", "--tribe", "TRIBE")
    assert "--tag" not in set_help
    assert args.tribe == "review"


def test_project_current_help_documents_resolution_and_json() -> None:
    project_parser = parser_for(("sase", "project"))
    current_help = flat_help(parser_for(("sase", "project", "current")).format_help())

    expected = {
        "add",
        "alias",
        "create",
        "current",
        "disable",
        "enable",
        "list",
        "set-current",
        "set-state",
        "show",
        "suggest",
        "tree",
    }
    assert (
        "{add,alias,create,current,disable,enable,list,set-current,set-state,show,suggest,tree}"
        in project_parser.format_help()
    )
    assert "current" in help_subcommand_rows(project_parser.format_help(), expected)
    assert "-j, --json" in current_help
    assert "current project" in current_help
    assert "VCS macro MRU" in current_help
    assert "Launch an agent" in current_help
    assert "sase project set-current" in current_help
    assert "no separate set command" not in current_help
    assert "sase project current --json" in current_help


def test_project_create_help_documents_human_only_and_options() -> None:
    create_help = flat_help(parser_for(("sase", "project", "create")).format_help())

    assert "-c, --check" in create_help
    _assert_option_pair_documented(create_help, "-d", "--description")
    _assert_option_pair_documented(create_help, "-O", "--option")
    _assert_option_pair_documented(create_help, "-v", "--visibility")
    assert "/sase_gate" in create_help
    assert "SASE_PROJECT_CREATE_BYPASS" in create_help
    assert "gh:OWNER/NAME" in create_help


def test_project_suggest_help_documents_owner_refresh_and_json() -> None:
    suggest_help = flat_help(parser_for(("sase", "project", "suggest")).format_help())

    assert "-a, --all" in suggest_help
    assert "-j, --json" in suggest_help
    _assert_option_pair_documented(suggest_help, "-o", "--owner")
    assert "-r, --refresh" in suggest_help
    assert "cache-first" in suggest_help
    assert "sase project add REF" in suggest_help


def _assert_option_pair_documented(help_text: str, short: str, long: str) -> None:
    """Check both spellings without depending on argparse's metavar layout."""
    assert re.search(rf"(?<!\S){re.escape(short)}(?=,|\s)", help_text)
    assert long in help_text


def test_project_set_current_help_documents_project_and_json() -> None:
    set_help = flat_help(parser_for(("sase", "project", "set-current")).format_help())

    assert "-j, --json" in set_help
    assert "VCS macro MRU" in set_help
    assert "sase project set-current sase --json" in set_help
    assert "enabled and launchable" in set_help


def test_agent_show_takes_name_positionally(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``sase agent show`` takes NAME positionally; the old -n/--name is gone."""
    show_help = flat_help(parser_for(("sase", "agent", "show")).format_help())
    args = create_parser().parse_args(["agent", "show", "brisk-otter"])

    assert args.name == "brisk-otter"
    assert "usage: sase agent show [-h] NAME" in show_help
    assert "-n" not in show_help
    assert "--name" not in show_help

    with pytest.raises(SystemExit) as missing_name:
        create_parser().parse_args(["agent", "show"])
    assert missing_name.value.code == 2
    assert "the following arguments are required: NAME" in capsys.readouterr().err

    with pytest.raises(SystemExit) as old_option_form:
        create_parser().parse_args(["agent", "show", "-n", "brisk-otter"])
    assert old_option_form.value.code == 2
    assert "unrecognized arguments: -n" in capsys.readouterr().err


def test_agent_restart_takes_name_positionally(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``sase agent restart`` takes NAME positionally; ``-n`` is dry-run."""
    restart_help = flat_help(parser_for(("sase", "agent", "restart")).format_help())
    args = create_parser().parse_args(["agent", "restart", "02p", "-n"])

    assert args.name == "02p"
    assert args.dry_run is True
    assert "NAME" in restart_help
    assert "--dry-run" in restart_help
    assert "sase agent restart 02p" in restart_help

    with pytest.raises(SystemExit) as missing_name:
        create_parser().parse_args(["agent", "restart"])
    assert missing_name.value.code == 2
    assert "the following arguments are required: NAME" in capsys.readouterr().err


def test_run_help_shows_prompt_positional_and_beginner_examples() -> None:
    """``sase run --help`` advertises the prompt and first-run examples."""
    run_help = parser_for(("sase", "run")).format_help()
    args = create_parser().parse_args(["run", "hello"])

    assert "usage: sase run [-h] [PROMPT]" in run_help
    assert "PROMPT" in run_help
    assert (
        'sase run "+home summarize what this repository does; do not change files"'
        in run_help
    )
    assert 'sase run "#fork(agent_name) follow up on the previous result"' in run_help
    assert "sase chat list" in run_help
    assert "--daemon" not in run_help
    assert "--resume" not in run_help
    assert args.prompt == "hello"


def test_pipe_help_documents_prompt_flags_and_turn_warning() -> None:
    """``sase pipe --help`` states that the command ends this turn."""
    pipe_help = flat_help(parser_for(("sase", "pipe")).format_help())
    args = create_parser().parse_args(["pipe", "continue the work", "-n", "review"])

    assert "returns after staging" in pipe_help
    assert "successor starts after host completion" in pipe_help
    assert "-f, --fresh" in pipe_help
    assert "-j, --json" in pipe_help
    _assert_metavar_option_documented(pipe_help, "-m", "--model", "MODEL")
    _assert_metavar_option_documented(pipe_help, "-n", "--name", "TOKEN")
    _assert_metavar_option_documented(pipe_help, "-r", "--reason", "TEXT")
    assert args.prompt == "continue the work"
    assert args.name == "review"


def test_memory_history_help_documents_mark_reviewed() -> None:
    """The history help names the review-watermark flag and its feed-only rule."""
    history_help = flat_help(parser_for(("sase", "memory", "history")).format_help())

    assert "-m, --mark-reviewed" in history_help
    assert "feed mode only" in history_help


def test_memory_help_marks_primary_command_and_init_alias() -> None:
    """Memory help text points users to the new primary command surface."""
    memory_help = flat_help(parser_for(("sase", "memory")).format_help())
    memory_init_help = flat_help(parser_for(("sase", "memory", "init")).format_help())
    memory_list_help = flat_help(parser_for(("sase", "memory", "list")).format_help())
    memory_read_help = flat_help(parser_for(("sase", "memory", "read")).format_help())
    memory_show_help = flat_help(parser_for(("sase", "memory", "show")).format_help())
    memory_log_help = flat_help(parser_for(("sase", "memory", "log")).format_help())
    init_alias_help = flat_help(parser_for(("sase", "init", "memory")).format_help())
    instructions_help = flat_help(parser_for(("sase", "instructions")).format_help())
    instructions_list_help = flat_help(
        parser_for(("sase", "instructions", "list")).format_help()
    )
    instructions_render_help = flat_help(
        parser_for(("sase", "instructions", "render")).format_help()
    )

    assert "{list,readout,render,show,verify}" in instructions_help
    # Options taking a value render differently across argparse versions
    # ("-a NAME, --agent NAME" pre-3.13 vs "-a, --agent NAME" on 3.13+), so
    # only bare flags are asserted here; -a/-f are covered by
    # _assert_metavar_option_documented below, which accepts both renderings.
    for _flag in (
        "-j, --json",
        "-N, --no-cache",
        "-p, --parity",
        "-s, --sections",
    ):
        assert _flag in instructions_render_help
    _assert_metavar_option_documented(instructions_render_help, "-a", "--agent", "NAME")
    _assert_metavar_option_documented(
        instructions_render_help, "-f", "--fact", "KEY=VALUE"
    )

    assert "`sase memory list`" in memory_help
    assert "{history,init,list,log,read,show,web}" in memory_help
    assert "sase memory show generated_skills.md" in memory_help
    assert "`sase instructions list`" in instructions_help
    assert "provider instruction shim status" in instructions_list_help
    assert "sase memory read generated_skills.md --reason" in memory_help
    assert "sase memory log --path generated_skills.md" in memory_help
    assert "sase memory log --id <read-id>" in memory_help
    assert "loaded, referenced, available, and missing memory files" in memory_help
    assert "`sase init memory` is a compatibility alias" in memory_init_help
    assert "-M, --enable-project-memory" in memory_init_help
    assert "is_sase_managed: true" in memory_init_help
    assert "repo_type: project" in memory_init_help
    assert "managed project memory" in memory_init_help
    assert "generated-change source edits" in memory_init_help
    assert "generated-change source edits" in init_alias_help
    assert "loaded @ references" in memory_list_help
    assert "referenced-only plain memory paths" in memory_list_help
    assert "Resolve one or more memory selectors" in memory_read_help
    assert "falling back to ~/sase/memory/" in memory_read_help
    assert "flat note name (generated_skills.md)" in memory_read_help
    _assert_metavar_option_documented(memory_read_help, "-r", "--reason", "REASON")
    assert "Need generated skill context" in memory_read_help
    assert "Identical to `sase memory show`" in memory_read_help
    _assert_metavar_option_documented(
        memory_show_help, "-f", "--format", "{json,markdown,rich}"
    )
    assert "records no audit event" in memory_show_help
    assert "must use" in memory_show_help
    assert "--path MEMORY_PATH" in memory_log_help
    assert "--agent AGENT_NAME" in memory_log_help
    assert "--id READ_ID" in memory_log_help
    assert "--include KIND" in memory_log_help
    assert "sase memory log --id <read-id>" in memory_log_help
    assert "Compatibility alias for `sase memory init`" in init_alias_help
    assert "-M, --enable-project-memory" in init_alias_help
    assert "is_sase_managed: true" in init_alias_help


def test_skills_help_documents_log_command() -> None:
    """Skills help text documents list/init/log/use and public log aliases."""
    skills_help = flat_help(parser_for(("sase", "skill")).format_help())
    skills_init_help = flat_help(parser_for(("sase", "skill", "init")).format_help())
    skills_log_help = flat_help(parser_for(("sase", "skill", "log")).format_help())
    skills_use_help = flat_help(parser_for(("sase", "skill", "use")).format_help())
    init_skills_help = flat_help(parser_for(("sase", "init", "skills")).format_help())

    assert "`sase skill list`" in skills_help
    assert "{init,list,log,use}" in skills_help
    assert "sase skill log --runtime codex" in skills_help
    assert "sase skill use sase_plan --reason" in skills_help
    assert "--agent AGENT_NAME" in skills_log_help
    assert "-a AGENT_NAME" in skills_log_help
    assert "--id USE_ID" in skills_log_help
    assert "-i USE_ID" in skills_log_help
    assert "--json" in skills_log_help
    assert "-j" in skills_log_help
    assert "--runtime RUNTIME" in skills_log_help
    assert "-R RUNTIME" in skills_log_help
    assert "--skill SKILL_NAME" in skills_log_help
    assert "-s SKILL_NAME" in skills_log_help
    assert "sase skill log --id <use-id>" in skills_log_help
    assert "--reason REASON" in skills_use_help
    assert "-y, --yes" in skills_init_help
    assert "-y, --yes" in init_skills_help
    assert skills_init_help.index("--provider PROVIDER") < skills_init_help.index(
        "--yes"
    )
    assert init_skills_help.index("--provider PROVIDER") < init_skills_help.index(
        "--yes"
    )


def test_workspace_open_help_requires_reason() -> None:
    """``sase workspace open --help`` advertises the required reason flag."""
    open_help = flat_help(parser_for(("sase", "workspace", "open")).format_help())

    # The required option appears without brackets in the usage line.
    assert "-r REASON" in open_help
    assert "--reason REASON" in open_help
    assert "Non-empty reason for opening and preparing the workspace" in open_help


def test_repo_open_help_documents_inference_and_required_reason() -> None:
    """``sase repo open --help`` exposes the audited, repo-first UX."""

    open_help = flat_help(parser_for(("sase", "repo", "open")).format_help())

    assert "usage: sase repo open" in open_help
    assert "REPO" in open_help
    _assert_metavar_option_documented(open_help, "-p", "--project", "PROJECT")
    _assert_metavar_option_documented(open_help, "-r", "--reason", "REASON")
    _assert_metavar_option_documented(open_help, "-w", "--workspace", "N")
    assert "defaults to the checkout that contains the current directory" in open_help
    assert "sase repo open chezmoi --reason" in open_help
    assert "another registered SASE project" in open_help
    assert "gh:owner/repo" in open_help
    assert "owner/repo is GitHub shorthand" in open_help
    assert "provisions that project's own plans sidecar" in open_help
    assert "sase repo open dotdrop -r" in open_help
    assert "sase repo open gh:pallets/click -r" in open_help
    assert "sase repo open pallets/click -r" in open_help


def test_repo_init_help_documents_guarded_sidecar_creation() -> None:
    """``sase repo init --help`` exposes its guarded apply controls."""

    init_help = flat_help(parser_for(("sase", "repo", "init")).format_help())

    assert "usage: sase repo init" in init_help
    assert "-c, --check" in init_help
    assert "-d, --diff" in init_help
    assert "-C, --no-commit" in init_help
    assert "interactive, default-no y/yes confirmation" in init_help
    assert "sase repo init --diff --no-commit" in init_help


def test_repo_list_help_documents_scope_workspace_and_examples() -> None:
    """``sase repo list --help`` explains its project/workspace defaults."""

    list_help = flat_help(parser_for(("sase", "repo", "list")).format_help())

    assert "usage: sase repo list" in list_help
    assert "-a, --all" in list_help
    assert "-j, --json" in list_help
    _assert_metavar_option_documented(list_help, "-p", "--project", "PROJECT")
    _assert_metavar_option_documented(list_help, "-w", "--workspace", "N")
    assert "default to the checkout that contains the current directory" in list_help
    assert "sase repo list --workspace 12" in list_help
    assert "sase repo list --all" in list_help


def test_repo_log_help_documents_filters_lookup_and_examples() -> None:
    """``sase repo log --help`` exposes every audited-log filter."""

    log_help = flat_help(parser_for(("sase", "repo", "log")).format_help())

    assert "usage: sase repo log" in log_help
    _assert_metavar_option_documented(log_help, "-a", "--agent", "AGENT_NAME")
    _assert_metavar_option_documented(log_help, "-i", "--id", "OPEN_ID")
    assert "-j, --json" in log_help
    _assert_metavar_option_documented(log_help, "-p", "--project", "PROJECT")
    _assert_metavar_option_documented(log_help, "-r", "--repo", "REPO")
    _assert_metavar_option_documented(log_help, "-w", "--workspace", "N")
    assert "defaults to the checkout that contains the current directory" in log_help
    assert "sase repo log --repo sase-core" in log_help
    assert "sase repo log --id <open-id> --json" in log_help


def test_bead_create_and_update_help_document_at_path() -> None:
    """Free-text bead options document ``@<path>`` and the ``@@`` escape."""

    create_help = flat_help(parser_for(("sase", "bead", "create")).format_help())
    update_help = flat_help(parser_for(("sase", "bead", "update")).format_help())
    note_help = flat_help(parser_for(("sase", "bead", "note")).format_help())
    close_help = flat_help(parser_for(("sase", "bead", "close")).format_help())
    plus_one_help = flat_help(parser_for(("sase", "bead", "+1")).format_help())
    snooze_help = flat_help(parser_for(("sase", "bead", "snooze")).format_help())

    _assert_metavar_option_documented(create_help, "-d", "--description", "DESCRIPTION")
    assert "@<path> reads it from that file" in create_help
    assert "@@ escapes a literal leading @" in create_help
    assert "Free-text values accept @<path>." in create_help
    assert "-d @/tmp/diagnosis.md" in create_help
    _assert_metavar_option_documented(create_help, "-w", "--reason", "REASON")
    assert "-w 'A second agent reproduced dropped retries" in create_help

    _assert_metavar_option_documented(update_help, "-d", "--description", "DESCRIPTION")
    assert "@<path> reads it from that file" in update_help
    _assert_metavar_option_documented(update_help, "-n", "--note", "NOTE")
    assert "@<path> reads it from that file" in update_help

    assert "@<path> attaches a snapshot" in note_help
    assert "sase bead attach" in note_help
    assert "-S, --allow-sensitive" in note_help

    _assert_metavar_option_documented(close_help, "-n", "--note", "NOTE")
    _assert_metavar_option_documented(close_help, "-r", "--reason", "REASON")
    assert "Free-text values accept @<path>." in close_help
    assert "@<path> reads it from that file" in close_help

    _assert_metavar_option_documented(plus_one_help, "-n", "--note", "TEXT")
    assert "@<path> reads it from that file" in plus_one_help

    _assert_metavar_option_documented(snooze_help, "-r", "--reason", "TEXT")
    assert "@<path> reads it from that file" in snooze_help


def test_workspace_help_hides_deprecated_open_alias() -> None:
    """The compatibility parser remains addressable but is not advertised."""

    workspace_help = flat_help(parser_for(("sase", "workspace")).format_help())

    assert "{cleanup,compact,list,migrate,path,repair}" in workspace_help
    assert "open ==SUPPRESS==" not in workspace_help
    assert "Prepare the workspace checkout and print its path" not in workspace_help


def test_workspace_compact_help_documents_project_and_dry_run() -> None:
    compact_help = flat_help(parser_for(("sase", "workspace", "compact")).format_help())

    assert "NUM" in compact_help
    _assert_metavar_option_documented(compact_help, "-p", "--project", "PROJECT")
    assert "-n, --dry-run" in compact_help
    assert "planned compactions" in compact_help
