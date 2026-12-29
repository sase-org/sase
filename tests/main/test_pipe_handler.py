"""Tests for ``sase pipe`` staging, CLI guards, and JSON shape."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sase.agent.pending_handoff import PIPE_PENDING_MARKER
from sase.agent.staged_handoff import (
    STAGED_HANDOFF_FILENAME,
    STAGING_RESERVATION_FILENAME,
)
from sase.main.parser import create_parser
from sase.main.pipe_handler import handle_pipe_command
from tests.main.parser_help_helpers import (
    assert_metavar_option_documented,
    flat_help,
    parser_for,
)
from tests.monitor._fixtures import make_starter_agent


def _write_meta(artifacts_dir: Path, **fields: Any) -> None:
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    payload = {"name": "agent_session", "pid": 1, **fields}
    (artifacts_dir / "agent_meta.json").write_text(
        json.dumps(payload), encoding="utf-8"
    )


def _run_pipe(
    monkeypatch: pytest.MonkeyPatch,
    artifacts_dir: Path,
    prompt: str,
    **kwargs: Any,
) -> int:
    monkeypatch.setenv("SASE_AGENT", "1")
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts_dir))
    with pytest.raises(SystemExit) as exit_info:
        handle_pipe_command(prompt, **kwargs)
    return int(exit_info.value.code or 0)


def test_pipe_help_documents_flags_example_and_turn_warning() -> None:
    help_text = flat_help(parser_for(("sase", "pipe")).format_help())

    assert "returns after staging" in help_text
    assert "successor starts after host completion" in help_text
    assert "-f, --fresh" in help_text
    assert "-j, --json" in help_text
    assert_metavar_option_documented(help_text, "-m", "--model", "MODEL")
    assert_metavar_option_documented(help_text, "-n", "--name", "TOKEN")
    assert_metavar_option_documented(help_text, "-r", "--reason", "TEXT")
    assert "sase pipe 'implement the approved plan'" in help_text
    args = create_parser().parse_args(
        ["pipe", "do the rest", "-f", "-j", "-m", "opus", "-n", "review", "-r", "why"]
    )
    assert args.command == "pipe"
    assert args.prompt == "do the rest"
    assert args.fresh is True
    assert args.json is True
    assert args.model == "opus"
    assert args.name == "review"
    assert args.reason == "why"


def test_pipe_help_options_are_alphabetical() -> None:
    help_text = parser_for(("sase", "pipe")).format_help()
    flags = [flag for flag in ("-f", "-j", "-m", "-n", "-r") if flag in help_text]
    assert flags == ["-f", "-j", "-m", "-n", "-r"]


def test_pipe_outside_an_agent_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("SASE_AGENT", raising=False)
    monkeypatch.delenv("SASE_ARTIFACTS_DIR", raising=False)
    with pytest.raises(SystemExit) as exit_info:
        handle_pipe_command("continue")
    assert exit_info.value.code == 1
    err = capsys.readouterr().err
    assert "`sase pipe` is only available inside a sase agent" in err


def test_pipe_rejects_empty_or_whitespace_prompt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write_meta(tmp_path)
    monkeypatch.setenv("SASE_AGENT", "1")
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(tmp_path))
    with pytest.raises(SystemExit) as exit_info:
        handle_pipe_command("   \n")
    assert exit_info.value.code == 1
    assert "prompt must not be empty" in capsys.readouterr().err
    assert not (tmp_path / PIPE_PENDING_MARKER).exists()


@pytest.mark.parametrize("prompt", ["+bob-cli +sase do x", "%auto +a\n+b do x"])
def test_pipe_rejects_side_by_side_project_tags(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    prompt: str,
) -> None:
    _write_meta(tmp_path)

    assert _run_pipe(monkeypatch, tmp_path, prompt) == 1
    err = " ".join(capsys.readouterr().err.split())
    assert "side-by-side project tags cannot be piped" in err
    assert "literal text" in err
    assert "Choose a single project" not in err
    assert not (tmp_path / STAGED_HANDOFF_FILENAME).exists()
    assert not (tmp_path / STAGING_RESERVATION_FILENAME).exists()


@pytest.mark.parametrize(
    ("prompt", "token"),
    [
        ("+sase do x", "+sase"),
        ("\n  +sase do x", "+sase"),
        ("+ssae do x", "+ssae"),
        ("#plan do x", "#plan"),
        ("#plan: do x\nand y", "#plan"),
        ("#fork:other do x", "#fork:other"),
        ("#git:home do x", "#git:home"),
        ("%model:opus do x", "%model:opus"),
        ("%i(x, session=y)\ndo x", "%i(x, session=y)"),
        ("%auto\ndo x", "%auto"),
        ("%{a | b} do x", "%{a | b}"),
    ],
)
def test_pipe_refuses_a_prompt_that_opens_with_launch_syntax(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    prompt: str,
    token: str,
) -> None:
    _write_meta(tmp_path)

    assert _run_pipe(monkeypatch, tmp_path, prompt) == 1
    err = " ".join(capsys.readouterr().err.split())
    assert f"opens with launch syntax: {token} The successor" in err
    assert "--model, --name, and --fresh" in err
    assert "backticks" in err
    assert not (tmp_path / STAGED_HANDOFF_FILENAME).exists()
    assert not (tmp_path / STAGING_RESERVATION_FILENAME).exists()


@pytest.mark.parametrize(
    "prompt",
    [
        "# Heading\n\ndo x",
        "#412 is still open",
        "#not_a_macro_name do x",
        "+1 to the last review",
        "100% of the tests pass",
        "%d is the format",
        "`+sase` needs a fix",
        "`#plan` needs a fix",
        "```\n+sase\n```",
        "Review how +sase and +bob-cli use #plan and %auto",
        "do x\n---\n+a +b y",
    ],
)
def test_pipe_stages_text_that_only_looks_like_launch_syntax(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    prompt: str,
) -> None:
    _write_meta(tmp_path)

    assert _run_pipe(monkeypatch, tmp_path, prompt, json_output=True) == 0
    record = json.loads((tmp_path / STAGED_HANDOFF_FILENAME).read_text())
    assert record["payload"]["prompt"] == prompt
    assert json.loads(capsys.readouterr().out)["prompt"] == prompt


@pytest.mark.parametrize(
    "token", ["plan", "code", "epic", "commit", "mon", "gate", "esc"]
)
def test_pipe_rejects_reserved_name_tokens(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    token: str,
) -> None:
    _write_meta(tmp_path)
    monkeypatch.setenv("SASE_AGENT", "1")
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(tmp_path))
    with pytest.raises(SystemExit) as exit_info:
        handle_pipe_command("continue", name=token)
    assert exit_info.value.code == 1
    err = capsys.readouterr().err
    assert "reserved suffix" in err
    assert token in err
    assert not (tmp_path / PIPE_PENDING_MARKER).exists()


def test_pipe_rejects_invalid_name_token_characters(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write_meta(tmp_path)
    monkeypatch.setenv("SASE_AGENT", "1")
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(tmp_path))
    with pytest.raises(SystemExit) as exit_info:
        handle_pipe_command("continue", name="foo-bar")
    assert exit_info.value.code == 1
    assert "invalid --name token" in capsys.readouterr().err
    assert not (tmp_path / PIPE_PENDING_MARKER).exists()


def test_pipe_accepts_review_name_token(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_meta(tmp_path)
    code = _run_pipe(monkeypatch, tmp_path, "continue", name="review")
    assert code == 0
    record = json.loads(
        (tmp_path / STAGED_HANDOFF_FILENAME).read_text(encoding="utf-8")
    )
    assert record["payload"]["name_token"] == "review"


def test_pipe_accepts_retired_q_name_token(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_meta(tmp_path)
    code = _run_pipe(monkeypatch, tmp_path, "continue", name="q")
    assert code == 0
    record = json.loads(
        (tmp_path / STAGED_HANDOFF_FILENAME).read_text(encoding="utf-8")
    )
    assert record["payload"]["name_token"] == "q"


def test_pipe_refuses_when_next_link_exceeds_chain_bound(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write_meta(tmp_path, pipe_depth=8)
    monkeypatch.setenv("SASE_AGENT", "1")
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(tmp_path))
    monkeypatch.setattr(
        "sase.main.pipe_handler.get_max_agent_pipe_chain",
        lambda: 8,
    )
    with pytest.raises(SystemExit) as exit_info:
        handle_pipe_command("continue")
    assert exit_info.value.code == 1
    err = capsys.readouterr().err
    assert "max_agent_pipe_chain=8" in err
    assert "chain length reached: 8" in err
    assert not (tmp_path / PIPE_PENDING_MARKER).exists()


def test_pipe_json_shape_and_stage_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write_meta(tmp_path, pipe_depth=1)
    monkeypatch.setattr(
        "sase.main.pipe_handler.get_max_agent_pipe_chain",
        lambda: 8,
    )
    code = _run_pipe(
        monkeypatch,
        tmp_path,
        "finish the review",
        json_output=True,
        fresh=True,
        model="opus",
        name="review",
        reason="hand off",
    )
    assert code == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert "Staged pipe handoff" in captured.err
    assert payload["schema_version"] == 1
    assert payload["command"] == "pipe"
    assert payload["agent"] == "agent_session"
    assert payload["prompt"] == "finish the review"
    assert payload["reason"] == "hand off"
    assert payload["model"] == "opus"
    assert payload["name"] == "review"
    assert payload["fresh"] is True
    assert payload["pipe_depth"] == 1
    assert payload["next_pipe_depth"] == 2
    assert payload["max_agent_pipe_chain"] == 8
    record = json.loads(
        (tmp_path / STAGED_HANDOFF_FILENAME).read_text(encoding="utf-8")
    )
    assert record["payload"]["prompt"] == "finish the review"
    assert record["payload"]["fresh"] is True
    assert record["payload"]["name_token"] == "review"
    assert record["payload"]["pipe_depth"] == 1


def _caller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, **meta: Any
) -> Path:
    """Create the calling agent in a real project artifact tree."""
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    return Path(make_starter_agent("proj", "20261222120000", name, **meta))


def _stage_named(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    artifacts_dir: Path,
    *,
    json_output: bool,
) -> str:
    """Stage ``--name review`` and return stdout with its whitespace collapsed."""
    code = _run_pipe(
        monkeypatch, artifacts_dir, "go on", name="review", json_output=json_output
    )
    assert code == 0
    record = json.loads((artifacts_dir / STAGED_HANDOFF_FILENAME).read_text())
    assert record["payload"]["name_token"] == "review"
    return " ".join(capsys.readouterr().out.split())


@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
@pytest.mark.parametrize("taken", [False, True], ids=["free", "taken"])
@pytest.mark.parametrize(
    ("caller", "meta"),
    [("foo", {}), ("foo--code", {"agent_session": "foo", "role_suffix": "--code"})],
    ids=["plain-agent", "code-member"],
)
def test_pipe_previews_the_successor_name(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caller: str,
    meta: dict[str, str],
    taken: bool,
    json_output: bool,
) -> None:
    artifacts_dir = _caller(tmp_path, monkeypatch, caller, **meta)
    if meta:
        make_starter_agent(
            "proj",
            "20261222110000",
            "foo--plan",
            agent_session="foo",
            workflow_name="foo",
            role_suffix="--plan",
        )
    if taken:
        make_starter_agent("proj", "20261222110001", "foo--review", agent_session="foo")

    out = _stage_named(monkeypatch, capsys, artifacts_dir, json_output=json_output)

    expected = "foo--review_2" if taken else "foo--review"
    if json_output:
        payload = json.loads(out)
        assert payload["name"] == "review"
        assert payload["successor"] == expected
    else:
        assert f"to {expected} " in out
        assert ("(foo--review is taken)" in out) is taken


@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
@pytest.mark.parametrize("failure", ["outside-project-tree", "lookup-error"])
def test_pipe_stages_without_an_available_preview(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure: str,
    json_output: bool,
) -> None:
    if failure == "lookup-error":
        artifacts_dir = _caller(tmp_path, monkeypatch, "foo")

        def _unreadable(*_args: object, **_kwargs: object) -> None:
            raise OSError("unreadable index")

        monkeypatch.setattr(
            "sase.agent.named_successor.resolve_named_successor_plan", _unreadable
        )
    else:
        artifacts_dir = tmp_path
        _write_meta(artifacts_dir)

    out = _stage_named(monkeypatch, capsys, artifacts_dir, json_output=json_output)

    if json_output:
        payload = json.loads(out)
        assert (payload["name"], payload["successor"]) == ("review", None)
    else:
        assert "to <session>--review " in out
        assert "is taken" not in out


def test_unnamed_pipe_json_has_no_successor_name(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    artifacts_dir = _caller(tmp_path, monkeypatch, "foo")
    assert _run_pipe(monkeypatch, artifacts_dir, "go on", json_output=True) == 0
    payload = json.loads(capsys.readouterr().out)
    assert (payload["name"], payload["successor"]) == (None, None)


def test_pipe_rich_summary_describes_staged_handoff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write_meta(tmp_path)
    code = _run_pipe(
        monkeypatch,
        tmp_path,
        "keep going",
        reason="context is spent",
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "Staged pipe handoff" in out
    assert "after this turn completes" in out
    assert "keep going" in out
    assert "context is spent" in out
    assert "last output before the agent runner is killed" not in out
    assert "`/sase_final`" in out
    assert (tmp_path / STAGED_HANDOFF_FILENAME).is_file()


def test_pipe_stages_without_kill(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write_meta(tmp_path)
    monkeypatch.setenv("SASE_AGENT", "1")
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(tmp_path))
    with pytest.raises(SystemExit) as exit_info:
        handle_pipe_command("finish the review", reason="hand off")
    assert exit_info.value.code == 0
    assert not (tmp_path / PIPE_PENDING_MARKER).exists()
    assert not (tmp_path / STAGING_RESERVATION_FILENAME).exists()
    record = json.loads(
        (tmp_path / STAGED_HANDOFF_FILENAME).read_text(encoding="utf-8")
    )
    assert record["kind"] == "pipe"
    assert record["successor_workspace"] == "inherit"
    assert record["carry_allowed"] is True
    assert record["payload"]["prompt"] == "finish the review"
    assert record["payload"]["reason"] == "hand off"
    out = capsys.readouterr().out
    assert "Staged pipe handoff" in out
    assert "`/sase_final`" in out
    assert "last output before the agent runner is killed" not in out


def test_flag_enabled_pipe_json_prints_staged_on_stderr(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write_meta(tmp_path)
    monkeypatch.setenv("SASE_AGENT", "1")
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(tmp_path))
    with pytest.raises(SystemExit) as exit_info:
        handle_pipe_command("finish the review", json_output=True)
    assert exit_info.value.code == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["command"] == "pipe"
    assert payload["prompt"] == "finish the review"
    assert "Staged pipe handoff" in captured.err
    assert (tmp_path / STAGED_HANDOFF_FILENAME).is_file()


def test_empty_prompt_releases_pipe_reservation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_meta(tmp_path)
    monkeypatch.setenv("SASE_AGENT", "1")
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(tmp_path))
    with pytest.raises(SystemExit) as exit_info:
        handle_pipe_command("   \n")
    assert exit_info.value.code == 1
    assert not (tmp_path / STAGING_RESERVATION_FILENAME).exists()
    assert not (tmp_path / STAGED_HANDOFF_FILENAME).exists()
