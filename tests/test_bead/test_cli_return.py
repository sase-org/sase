"""CLI coverage for ``sase bead return``."""

from __future__ import annotations

import json
import re
from pathlib import Path
from unittest.mock import patch

import pytest

from sase.bead import cli as bead_cli
from sase.bead.model import Issue, IssueType, ReturnOutcome, Status
from sase.bead.project import BeadProject
from sase.main.parser import create_parser


def _create_issue(project_dir: Path, title: str = "Return target") -> Issue:
    with BeadProject(project_dir) as project:
        return project.create(title, IssueType.PLAN)


def _operations(project_dir: Path, issue_id: str) -> list[str]:
    stream_path = project_dir / f"sdd/beads/events/streams/{issue_id}.jsonl"
    return [
        json.loads(line)["operation"]
        for line in stream_path.read_text().splitlines()
        if line.strip()
    ]


def _return_argv(
    issue_id: str,
    *,
    outcome: str = "done",
    summary: str = "Landed the CLI round trip",
    verify: str = "just check and sase bead show",
    evidence: list[str] | None = None,
    no_evidence: str | None = None,
) -> list[str]:
    argv = [
        "bead",
        "return",
        issue_id,
        "-o",
        outcome,
        "-s",
        summary,
        "-v",
        verify,
    ]
    if no_evidence is not None:
        argv.extend(["-n", no_evidence])
    else:
        refs = evidence if evidence is not None else ["abcdef1"]
        for ref in refs:
            argv.extend(["-e", ref])
    return argv


def _run_return(argv: list[str]) -> None:
    args = create_parser().parse_args(argv)
    bead_cli.handle_bead_return(args)


def test_return_parser_accepts_its_documented_argument_shapes() -> None:
    parser = create_parser(only="bead")

    args = parser.parse_args(
        [
            "bead",
            "return",
            "sase-ab.1",
            "-o",
            "done",
            "-s",
            "Landed the CLI round trip",
            "-v",
            "just check",
            "-e",
            "abcdef1",
            "-e",
            "https://example.test/pr/1",
        ]
    )
    assert args.id == "sase-ab.1"
    assert args.outcome == "done"
    assert args.summary == "Landed the CLI round trip"
    assert args.verify == "just check"
    assert args.evidence == ["abcdef1", "https://example.test/pr/1"]
    assert args.no_evidence is None

    none = parser.parse_args(
        [
            "bead",
            "return",
            "sase-ab.1",
            "--outcome",
            "partial",
            "--summary",
            "Blocked on the pin",
            "--verify",
            "Re-run after the pin moves",
            "--no-evidence",
            "No store mutation to cite yet",
        ]
    )
    assert none.outcome == "partial"
    assert none.no_evidence == "No store mutation to cite yet"
    assert none.evidence is None


def test_return_parser_requires_the_evidence_group_and_core_flags() -> None:
    parser = create_parser(only="bead")
    required = [
        "bead",
        "return",
        "sase-ab.1",
        "-o",
        "done",
        "-s",
        "summary",
        "-v",
        "verify",
    ]
    with pytest.raises(SystemExit):
        parser.parse_args(required)
    with pytest.raises(SystemExit):
        parser.parse_args([*required, "-e", "abcdef1", "-n", "why"])
    with pytest.raises(SystemExit):
        parser.parse_args(["bead", "return", "sase-ab.1", "-e", "abcdef1"])
    with pytest.raises(SystemExit):
        parser.parse_args([*required, "-e", "abcdef1", "-o", "nope"])


def test_return_parser_help_lists_sorted_short_flags() -> None:
    from tests.main.parser_help_helpers import (
        assert_metavar_option_documented,
        flat_help,
        parser_for,
    )

    help_out = flat_help(parser_for(("sase", "bead", "return")).format_help())
    # Every option takes a value, and argparse renders those differently by
    # version: 3.12 prints "-e REF, --evidence REF" where 3.13+ prints
    # "-e, --evidence REF". Accept both so Master Gate (3.12) stays green.
    options = (
        ("-a", "--answer-digest", "DIGEST"),
        ("-e", "--evidence", "REF"),
        ("-n", "--no-evidence", "REASON"),
        ("-o", "--outcome", "OUTCOME"),
        ("-s", "--summary", "TEXT"),
        ("-v", "--verify", "TEXT"),
    )
    for short, long, metavar in options:
        assert_metavar_option_documented(help_out, short, long, metavar)
    assert "@<path>" not in help_out
    flag_order = []
    for short, long, metavar in options:
        match = re.search(rf"{short}(?: {metavar})?, {long} {metavar}", help_out)
        assert match is not None, long
        flag_order.append(match.start())
    assert flag_order == sorted(flag_order)


@pytest.mark.parametrize("outcome", ["done", "partial", "declined"])
def test_return_records_every_outcome_without_changing_status(
    project_dir: Path,
    capsys: pytest.CaptureFixture[str],
    outcome: str,
) -> None:
    issue = _create_issue(project_dir)
    status_before = issue.status

    _run_return(_return_argv(issue.id, outcome=outcome))

    output = capsys.readouterr().out
    assert f"Return recorded: {issue.id} — {outcome}" in output
    with BeadProject(project_dir) as project:
        stored = project.show(issue.id)
    assert stored.status is status_before
    assert stored.return_record is not None
    assert stored.return_record.outcome is ReturnOutcome(outcome)
    assert "return_recorded" in _operations(project_dir, issue.id)
    assert "issue_updated" not in _operations(project_dir, issue.id)


def test_return_records_repeated_evidence_refs(project_dir: Path) -> None:
    issue = _create_issue(project_dir)
    refs = ["abcdef1", "https://example.test/pr/1"]

    _run_return(_return_argv(issue.id, evidence=refs))

    with BeadProject(project_dir) as project:
        stored = project.show(issue.id)
    assert stored.return_record is not None
    assert list(stored.return_record.evidence) == refs
    assert stored.return_record.no_evidence is None


def test_return_records_a_no_evidence_reason(project_dir: Path) -> None:
    issue = _create_issue(project_dir)
    reason = "No store mutation to cite yet"

    _run_return(_return_argv(issue.id, no_evidence=reason))

    with BeadProject(project_dir) as project:
        stored = project.show(issue.id)
    assert stored.return_record is not None
    assert stored.return_record.evidence == ()
    assert stored.return_record.no_evidence == reason


def test_return_replaces_an_open_record(project_dir: Path) -> None:
    issue = _create_issue(project_dir)
    _run_return(_return_argv(issue.id, outcome="done", evidence=["abcdef1"]))

    _run_return(
        _return_argv(
            issue.id,
            outcome="partial",
            summary="Blocked on the pin",
            verify="Re-run after the pin moves",
            no_evidence="No store mutation to cite yet",
        )
    )

    with BeadProject(project_dir) as project:
        stored = project.show(issue.id)
    assert stored.status is Status.OPEN
    assert stored.return_record is not None
    assert stored.return_record.outcome is ReturnOutcome.PARTIAL
    assert stored.return_record.no_evidence == "No store mutation to cite yet"
    assert stored.return_record.evidence == ()
    assert _operations(project_dir, issue.id).count("return_recorded") == 2


def test_return_commits_after_publication(project_dir: Path) -> None:
    issue = _create_issue(project_dir)

    with patch("sase.bead.cli_crud_return.auto_commit_bead_store") as auto_commit:
        _run_return(_return_argv(issue.id))

    auto_commit.assert_called_once_with(
        f"chore(beads): return {issue.id}",
        push_after_commit=False,
        already_locked=False,
    )


def test_closed_bead_refuses_a_return_without_writing(
    project_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    issue = _create_issue(project_dir)
    with BeadProject(project_dir) as project:
        project.close([issue.id], reason="done", resolution="done")

    with patch("sase.bead.cli_crud_return.auto_commit_bead_store") as auto_commit:
        with pytest.raises(SystemExit) as exc_info:
            _run_return(_return_argv(issue.id))

    assert exc_info.value.code == 1
    err = capsys.readouterr().err
    assert err.startswith("Error: ")
    assert "closed" in err
    auto_commit.assert_not_called()
    with BeadProject(project_dir) as project:
        stored = project.show(issue.id)
    assert stored.status is Status.CLOSED
    assert stored.return_record is None
    assert "return_recorded" not in _operations(project_dir, issue.id)


def test_unknown_id_refuses_without_writing(
    project_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    issue = _create_issue(project_dir)

    with patch("sase.bead.cli_crud_return.auto_commit_bead_store") as auto_commit:
        with pytest.raises(SystemExit) as exc_info:
            _run_return(_return_argv("sase-nope"))

    assert exc_info.value.code == 1
    assert "issue not found: sase-nope" in capsys.readouterr().err
    auto_commit.assert_not_called()
    with BeadProject(project_dir) as project:
        assert project.show(issue.id).return_record is None


def test_invalid_evidence_refuses_without_writing(
    project_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    issue = _create_issue(project_dir)

    with patch("sase.bead.cli_crud_return.auto_commit_bead_store") as auto_commit:
        with pytest.raises(SystemExit) as exc_info:
            _run_return(_return_argv(issue.id, evidence=["not-a-ref"]))

    assert exc_info.value.code == 1
    assert capsys.readouterr().err.startswith("Error: ")
    auto_commit.assert_not_called()
    with BeadProject(project_dir) as project:
        stored = project.show(issue.id)
    assert stored.return_record is None
    assert stored.status is Status.OPEN
