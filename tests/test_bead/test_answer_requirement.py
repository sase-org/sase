"""The answer requirement: stamp, receipt, refusals, and how they read."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sase.bead import cli as bead_cli
from sase.bead.cli_detail_json import issue_to_wire_dict
from sase.bead.model import Issue, IssueType, Status
from sase.bead.project import BeadProject
from sase.bead.return_codec import return_from_dict, return_to_wire_dict
from sase.core.bead_mutation_facade import (
    CloseRequiresAnswerError,
    CloseRequiresReturnError,
    DoneCloseRefusedError,
)
from sase.main.parser import create_parser
from tests.test_bead._task_close_fixture import PLAIN_SLUG, STAMPED_BRIDGE_SLUG

pytestmark = pytest.mark.usefixtures("stamped_task_registry")

DIGEST = "sha256:" + "0123456789abcdef" * 4
OTHER_DIGEST = "sha256:" + "f" * 64


def _question(project_dir: Path, slug: str = PLAIN_SLUG) -> str:
    with BeadProject(project_dir) as project:
        return project.create(
            "How do I pair the gateway?",
            IssueType.TASK,
            description="Answer with `ask-tool answer`.",
            task_type=slug,
            size="small",
            creation_reason="Answer-requirement test bead",
            close_requires_answer=True,
        ).id


def _record(
    project_dir: Path,
    bead_id: str,
    *,
    outcome: str = "done",
    answer_digest: str | None = None,
) -> Issue:
    with BeadProject(project_dir) as project:
        return project.record_return(
            bead_id,
            outcome=outcome,
            summary="Answered",
            verify="Open the answer",
            no_evidence="The answer is the evidence",
            answer_digest=answer_digest,
        )


def _show(project_dir: Path, bead_id: str) -> Issue:
    with BeadProject(project_dir) as project:
        return project.show(bead_id)


def test_only_the_creator_sets_the_requirement(project_dir: Path) -> None:
    question = _show(project_dir, _question(project_dir))
    assert question.close_requires_answer is True
    assert question.close_requires_return is False
    assert issue_to_wire_dict(question)["close_requires_answer"] is True

    with BeadProject(project_dir) as project:
        plain = project.create(
            "Plain task",
            IssueType.TASK,
            task_type=PLAIN_SLUG,
            size="small",
            creation_reason="No answer needed",
        )
    assert plain.close_requires_answer is False
    assert "close_requires_answer" not in issue_to_wire_dict(plain)


@pytest.mark.parametrize("path", ["close", "update"])
def test_a_done_close_without_an_answer_is_refused(
    project_dir: Path, path: str
) -> None:
    bead_id = _question(project_dir)
    _record(project_dir, bead_id)
    with BeadProject(project_dir) as project:
        with pytest.raises(CloseRequiresAnswerError) as refused:
            if path == "close":
                project.close([bead_id])
            else:
                project.update(bead_id, status=Status.CLOSED.value)
    assert refused.value.bead_id == bead_id
    sentence = str(refused.value)
    assert sentence.startswith(f"cannot done-close {bead_id} without an answer: ")
    assert "answer command in its description" in sentence
    assert _show(project_dir, bead_id).status is Status.OPEN

    _record(project_dir, bead_id, answer_digest=DIGEST)
    with BeadProject(project_dir) as project:
        project.close([bead_id])
    assert _show(project_dir, bead_id).status is Status.CLOSED


def test_the_answer_is_asked_for_before_the_return(project_dir: Path) -> None:
    bead_id = _question(project_dir, STAMPED_BRIDGE_SLUG)
    with BeadProject(project_dir) as project:
        with pytest.raises(DoneCloseRefusedError) as refused:
            project.close([bead_id])
    assert isinstance(refused.value, CloseRequiresAnswerError)
    assert not isinstance(refused.value, CloseRequiresReturnError)


@pytest.mark.parametrize("outcome", ["partial", "declined"])
def test_an_honest_non_answer_closes(project_dir: Path, outcome: str) -> None:
    bead_id = _question(project_dir)
    _record(project_dir, bead_id, outcome=outcome)
    with BeadProject(project_dir) as project:
        project.close([bead_id])
    assert _show(project_dir, bead_id).status is Status.CLOSED


def test_a_later_return_keeps_the_receipt(project_dir: Path) -> None:
    bead_id = _question(project_dir)
    _record(project_dir, bead_id, answer_digest=DIGEST)
    for sent, kept in ((None, DIGEST), (OTHER_DIGEST, OTHER_DIGEST)):
        recorded = _record(project_dir, bead_id, answer_digest=sent)
        stored = _show(project_dir, bead_id)
        assert recorded.return_record == stored.return_record
        assert stored.return_record is not None
        assert stored.return_record.answer_digest == kept


@pytest.mark.parametrize(
    "command",
    [
        ("close", "{id}"),
        ("close", "{id}", "--note", "Verified the answer"),
        ("update", "{id}", "--status", "closed"),
    ],
)
def test_cli_refusals_read_as_one_sentence_and_exit_2(
    project_dir: Path, capsys: pytest.CaptureFixture[str], command: tuple[str, ...]
) -> None:
    bead_id = _question(project_dir)
    argv = ["bead", *(part.format(id=bead_id) for part in command)]
    args = create_parser().parse_args(argv)
    handler = (
        bead_cli.handle_bead_close
        if command[0] == "close"
        else bead_cli.handle_bead_update
    )
    with pytest.raises(SystemExit) as stopped:
        handler(args)
    assert stopped.value.code == 2
    error = capsys.readouterr().err
    assert f"Error: cannot done-close {bead_id} without an answer: " in error
    assert "close_requires_answer" not in error


def test_return_option_stores_and_shows_the_receipt(
    project_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bead_id = _question(project_dir)
    base = ["bead", "return", bead_id, "-o", "done", "-s", "Answered"]
    base += ["-v", "Open the answer", "-n", "The answer is the evidence"]
    parser = create_parser()

    with pytest.raises(SystemExit) as stopped:
        bead_cli.handle_bead_return(
            parser.parse_args([*base, "-a", "Run the pair command"])
        )
    assert stopped.value.code == 1
    error = capsys.readouterr().err
    assert "answer_digest" in error
    assert "Run the pair command" not in error

    bead_cli.handle_bead_return(parser.parse_args([*base, "--answer-digest", DIGEST]))
    stored = _show(project_dir, bead_id)
    record = issue_to_wire_dict(stored)["return"]
    assert isinstance(record, dict)
    assert record["answer_digest"] == DIGEST
    assert json.loads(json.dumps(record)) == record

    from tests.test_bead.test_return_record import _detail

    assert f"Answer: {DIGEST}" in _detail(stored)


def test_a_return_without_a_receipt_keeps_its_old_shape(project_dir: Path) -> None:
    record = _record(project_dir, _question(project_dir)).return_record
    assert record is not None
    payload = return_to_wire_dict(record)
    assert "answer_digest" not in payload
    assert return_from_dict(payload) == record
