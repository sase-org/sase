"""Tests for sase.completion.build against the real sase argparse tree."""

from __future__ import annotations

from collections.abc import Iterator

from sase.completion.build import build_spec
from sase.completion.kinds import ValueKind
from sase.completion.model import CommandSpec
from sase.main.parser import create_parser


def _all_commands(root: CommandSpec) -> Iterator[CommandSpec]:
    yield root
    for child in root.subcommands:
        yield from _all_commands(child)


def _by_path(root: CommandSpec, path: tuple[str, ...]) -> CommandSpec:
    return next(command for command in _all_commands(root) if command.path == path)


def test_alias_collapses_changespec_into_patch() -> None:
    spec = build_spec()
    names = [
        command.name
        for command in _all_commands(spec.root)
        if command.path == ("patch",)
    ]
    assert names == ["patch"]

    patch = _by_path(spec.root, ("patch",))
    assert patch.aliases == ()
    assert "changespec" not in {command.name for command in _all_commands(spec.root)}


def test_compat_command_aliases_are_omitted_from_spec() -> None:
    spec = build_spec()
    names = {command.name for command in _all_commands(spec.root)}
    assert _by_path(spec.root, ("patch",)).aliases == ()
    assert _by_path(spec.root, ("proc",)).aliases == ()
    assert _by_path(spec.root, ("stitch",)).aliases == ()
    assert _by_path(spec.root, ("artifact",)).aliases == ()
    assert "changespec" not in names  # legacy command alias
    assert "task" not in names
    assert "vcs" not in names
    assert "artifact-file" not in names
    assert {"patch", "proc", "stitch", "artifact"} <= names


def test_compat_option_strings_are_omitted_from_spec() -> None:
    spec = build_spec()
    strings = {
        option_string
        for command in _all_commands(spec.root)
        for option in command.options
        for option_string in option.strings
    }
    assert "--patch" in strings
    assert "--changespec" not in strings  # legacy option alias
    assert "--cl" not in strings


def test_tui_tab_omits_legacy_choices() -> None:
    spec = build_spec()
    tui = _by_path(spec.root, ("tui",))
    tab = next(option for option in tui.options if option.dest == "tab")
    assert tab.choices is not None
    assert "artifacts" in tab.choices
    assert "agents" in tab.choices
    assert "services" in tab.choices
    assert "axe" not in tab.choices
    assert "changespecs" not in tab.choices  # legacy tab alias
    assert "patches" not in tab.choices


def test_hidden_subcommands_are_absent() -> None:
    spec = build_spec()
    names = {command.name for command in _all_commands(spec.root)}
    assert "helper-bridge" not in names
    assert "bgcmd-launch" not in names
    assert "_supervise" not in names

    editor = _by_path(spec.root, ("editor",))
    assert editor.subcommands == ()


def test_mutex_groups_found() -> None:
    spec = build_spec()
    total = sum(len(command.mutex_groups) for command in _all_commands(spec.root))
    # 26 = 20 baseline + the `sase agent auto-restart run` target group
    # + the `sase footprint export` output/preview group
    # + the `sase agent hijack` cancel/explain/now group
    # + the `sase bead return` evidence/no-evidence group
    # + the `sase stats project` fetch/no-fetch group
    # + the `sase reboot resume` name/all group.
    assert total == 26


def test_reboot_resume_target_and_write_policy() -> None:
    import json
    import shlex
    import shutil
    import subprocess
    import tempfile
    from pathlib import Path

    from sase.completion.command_line_grammar import CommandLineGrammar
    from sase.completion.emit_bash import emit_bash

    spec = build_spec()
    root = spec.root
    reboot = _by_path(root, ("reboot",))
    options = {option.dest: option for option in reboot.options}
    assert set(options["dry_run"].strings) == {"-n", "--dry-run"}
    assert set(options["wait"].strings) == {"-w", "--wait"}
    assert options["wait"].takes_value is True
    assert options["wait"].value_hint == "duration"
    assert set(options["yes"].strings) == {"-y", "--yes"}
    assert reboot.writes is True
    assert len(reboot.run_policy) == 1
    assert reboot.run_policy[0].policy == "foreground"
    assert reboot.run_policy[0].when == {"absent": ["dry_run"]}

    resume = _by_path(root, ("reboot", "resume"))
    assert resume.mutex_groups == (("name", "all"),)
    assert resume.positionals[0].kind is ValueKind.AGENT
    assert resume.writes and not _by_path(root, ("reboot", "status")).writes

    grammar = CommandLineGrammar.from_spec_json(json.dumps(spec.to_json()))
    assert grammar.resolve("reboot", len("reboot"))["run_policy"]["policy"] == (
        "foreground"
    )
    assert (
        grammar.resolve("reboot -w 30m", len("reboot -w 30m"))["run_policy"]["policy"]
        == "foreground"
    )
    assert grammar.resolve("reboot -n", len("reboot -n"))["run_policy"]["policy"] == (
        "proc"
    )
    assert (
        grammar.resolve("reboot --dry-run", len("reboot --dry-run"))["run_policy"][
            "policy"
        ]
        == "proc"
    )
    status_ctx = grammar.resolve("reboot status", len("reboot status"))
    assert status_ctx["run_policy"]["policy"] == "proc"
    assert status_ctx["writes"] is False
    resume_ctx = grammar.resolve("reboot resume foo", len("reboot resume foo"))
    assert resume_ctx["run_policy"]["policy"] == "proc"
    assert resume_ctx["writes"] is True

    # Actual completion candidates for subcommands and action/subcommand flags.
    sub_items = {
        item["display"] for item in grammar.complete("reboot ", len("reboot "))["items"]
    }
    assert {"resume", "status"} <= sub_items
    flag_items = {
        item["display"]
        for item in grammar.complete("reboot --", len("reboot --"))["items"]
    }
    assert {"--dry-run", "--wait", "--yes"} <= flag_items
    after_wait = {
        item["display"]
        for item in grammar.complete("reboot -w 30m --", len("reboot -w 30m --"))[
            "items"
        ]
    }
    assert {"--dry-run", "--yes"} <= after_wait and "--wait" not in after_wait
    status_flags = {
        item["display"]
        for item in grammar.complete("reboot status --", len("reboot status --"))[
            "items"
        ]
    }
    assert "--json" in status_flags
    resume_flags = {
        item["display"]
        for item in grammar.complete("reboot resume --", len("reboot resume --"))[
            "items"
        ]
    }
    assert "--all" in resume_flags

    bash = shutil.which("bash")
    if bash is not None:
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "sase.bash"
            script.write_text(emit_bash(spec), encoding="utf-8")

            def _bash_complete(words: list[str]) -> set[str]:
                quoted = " ".join(shlex.quote(word) for word in words)
                line = " ".join(words)
                snippet = (
                    f"set +e\n"
                    f"source {shlex.quote(str(script))}\n"
                    f"COMP_WORDS=({quoted})\n"
                    f"COMP_CWORD={len(words) - 1}\n"
                    f"COMP_LINE={shlex.quote(line)}\n"
                    f"COMP_POINT=${{#COMP_LINE}}\n"
                    f"_sase\n"
                    f"printf '%s\\n' \"${{COMPREPLY[@]}}\"\n"
                )
                completed = subprocess.run(
                    [bash, "--norc", "--noprofile", "-c", snippet],
                    check=False,
                    capture_output=True,
                    text=True,
                )
                assert completed.returncode == 0, completed.stderr
                return {ln for ln in completed.stdout.splitlines() if ln}

            assert {"resume", "status"} <= _bash_complete(["sase", "reboot", ""])
            assert {"-n", "--dry-run", "-w", "--wait", "-y", "--yes"} <= (
                _bash_complete(["sase", "reboot", "-"])
            )
            assert {"-j", "--json"} <= _bash_complete(["sase", "reboot", "status", "-"])
            assert {"-a", "--all"} <= _bash_complete(["sase", "reboot", "resume", "-"])


def test_kind_resolution_precedence_on_real_tree() -> None:
    spec = build_spec()
    show = _by_path(spec.root, ("bead", "show"))
    id_positional = next(p for p in show.positionals if p.dest == "ids")
    assert id_positional.kind is ValueKind.BEAD


def test_relation_show_slug_is_artifact_relation_kinded() -> None:
    spec = build_spec()
    show = _by_path(spec.root, ("artifact", "link", "relation", "show"))
    slug_positional = next(p for p in show.positionals if p.dest == "slug")
    assert slug_positional.kind is ValueKind.ARTIFACT_RELATION


def test_usage_provider_filters_are_provider_kinded() -> None:
    spec = build_spec()
    for path in (("usage", "list"), ("usage", "pace"), ("usage", "refresh")):
        command = _by_path(spec.root, path)
        provider = next(
            option for option in command.options if option.dest == "provider"
        )
        assert provider.kind is ValueKind.PROVIDER


def test_flag_key_positionals_are_flag_kinded() -> None:
    spec = build_spec()
    flag_group = _by_path(spec.root, ("flag",))
    assert [child.name for child in flag_group.subcommands] == [
        "disable",
        "enable",
        "list",
        "new",
        "show",
    ]
    for name in ("disable", "enable", "new", "show"):
        command = _by_path(spec.root, ("flag", name))
        flag_key = next(
            positional
            for positional in command.positionals
            if positional.dest == "flag_key"
        )
        assert flag_key.kind is ValueKind.FLAG, name


def test_default_list_child_recorded() -> None:
    spec = build_spec()
    bead = _by_path(spec.root, ("bead",))
    assert bead.default_child == "list"


def test_root_help_actions_present() -> None:
    spec = build_spec()
    strings = {s for option in spec.root.options for s in option.strings}
    assert {"-h", "--help"} <= strings
    assert {"-H", "--full-help"} <= strings
    assert {"-f", "--enable-feature"} <= strings
    assert {"-F", "--disable-feature"} <= strings
    assert {"-p", "--print-command"} <= strings


def test_root_print_command_option_is_boolean() -> None:
    spec = build_spec()
    option = next(
        option for option in spec.root.options if option.dest == "print_command"
    )

    assert option.strings == ("-p", "--print-command")
    assert option.takes_value is False
    assert option.repeatable is False
    assert option.kind is None


def test_subparser_auto_help_option_present() -> None:
    spec = build_spec()
    bead = _by_path(spec.root, ("bead",))
    strings = {s for option in bead.options for s in option.strings}
    assert "-h" in strings


def test_remainder_positional_marked() -> None:
    spec = build_spec()
    proc_run = _by_path(spec.root, ("proc", "run"))
    assert any(p.is_remainder for p in proc_run.positionals)


def test_static_choices_need_no_kind() -> None:
    spec = build_spec()
    show = _by_path(spec.root, ("bead", "show"))
    format_option = next(option for option in show.options if option.dest == "format")
    assert format_option.choices is not None
    assert format_option.kind is None


def test_suppressed_option_is_kept_and_flagged_hidden() -> None:
    spec = build_spec()
    create = _by_path(spec.root, ("stitch", "create"))
    file_option = next(option for option in create.options if option.dest == "file")
    assert file_option.hidden is True


def test_visible_option_is_not_flagged_hidden() -> None:
    spec = build_spec()
    show = _by_path(spec.root, ("bead", "show"))
    format_option = next(option for option in show.options if option.dest == "format")
    assert format_option.hidden is False


def test_no_summary_exceeds_sixty_characters() -> None:
    spec = build_spec()
    for command in _all_commands(spec.root):
        assert len(command.summary) <= 60
        for option in command.options:
            assert len(option.summary) <= 60
        for positional in command.positionals:
            assert len(positional.summary) <= 60


def test_build_spec_does_not_mutate_the_parser() -> None:
    parser = create_parser(only=None)
    before = len(parser._actions)

    build_spec(parser)

    assert len(parser._actions) == before
