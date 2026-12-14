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
    assert "Choose a single project" in err
    assert not (tmp_path / STAGED_HANDOFF_FILENAME).exists()
    assert not (tmp_path / STAGING_RESERVATION_FILENAME).exists()


@pytest.mark.parametrize("token", ["plan", "code", "epic", "commit", "mon", "esc"])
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
