"""Tests for the hints shown when an agent invents a ``sase bead`` verb."""

from __future__ import annotations

import shlex

import pytest

from sase.main.bead_verb_hints import BEAD_VERB_HINTS
from sase.main.parser import create_parser
from sase.main.parser_root_help import root_subparser_action

_PLACEHOLDERS = {
    "<epic-id>..": "sase-1..",
    "<id>": "sase-1",
    "<text>": "some text",
    "<why>": "some reason",
}


def _run(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[object, str]:
    with pytest.raises(SystemExit) as exit_info:
        create_parser(only="bead").parse_args(argv)
    captured = capsys.readouterr()
    assert captured.out == ""
    return exit_info.value.code, captured.err


@pytest.mark.parametrize(
    ("verbs", "commands"),
    [
        (
            ("notes", "comments", "journal"),
            ('sase bead read <id> -r "<why>"', 'sase bead note <id> "<text>"'),
        ),
        (
            ("children", "descendants"),
            ('sase bead read "<epic-id>.." -r "<why>"',),
        ),
        (
            ("deps", "tree"),
            ("sase bead dep list <id>", "sase bead dep tree <id>"),
        ),
        (("status", "view", "get"), ('sase bead read <id> -r "<why>"',)),
        (("query", "find"), ("sase bead search <text>",)),
        (("prime", "help"), ("sase bead onboard", "sase bead -h")),
    ],
)
def test_invented_verb_names_the_right_command(
    verbs: tuple[str, ...],
    commands: tuple[str, ...],
    capsys: pytest.CaptureFixture[str],
) -> None:
    for verb in verbs:
        code, err = _run(["bead", verb, "sase-1", "--json"], capsys)

        assert code == 2
        error, *suggestions = err.splitlines()
        assert error == f"sase bead: error: there is no {verb!r} verb; use:"
        assert len(suggestions) == len(commands)
        for suggestion, command in zip(suggestions, commands, strict=True):
            assert suggestion.endswith(f" {command}")
        assert "usage:" not in err
        assert "choose from" not in err


def test_hint_survives_root_options_and_help_flag(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, err = _run(["-p", "bead", "notes", "-h"], capsys)

    assert code == 2
    assert err.startswith("sase bead: error: there is no 'notes' verb")


def test_other_unknown_verbs_keep_the_argparse_message(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, err = _run(["bead", "frobnicate"], capsys)

    assert code == 2
    assert "invalid choice: 'frobnicate'" in err


def test_hinted_words_are_still_usable_as_values() -> None:
    args = create_parser(only="bead").parse_args(["bead", "search", "notes"])

    assert args.bead_subcommand == "search"


def test_hints_never_shadow_a_real_verb() -> None:
    bead_parser = root_subparser_action(create_parser(only="bead")).choices["bead"]

    assert not BEAD_VERB_HINTS.keys() & root_subparser_action(bead_parser).choices


def test_every_suggested_command_parses() -> None:
    parser = create_parser(only="bead")
    for command in {line for hints in BEAD_VERB_HINTS.values() for _, line in hints}:
        argv = [_PLACEHOLDERS.get(token, token) for token in shlex.split(command)][1:]
        if argv[-1] == "-h":
            continue
        assert parser.parse_args(argv).command == "bead", command
