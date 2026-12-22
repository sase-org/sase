"""``sase update`` waits for a running launch, says so, and defers cleanly."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import replace
from functools import partial
import io
import json
from pathlib import Path
import re
from typing import Any

import pytest
from rich.console import Console

import sase.dev_update.journal as journal_mod
from sase.dev_update.code_swap_lock import code_swap_reader_lock
from sase.dev_update.models import DevCommandResult, DevUpdatePlan
from sase.main.update_handler import handle_update_command
from sase.main.update_handler_wait import cli_code_swap_wait
from sase.main.update_render import render_dev_update_result
from sase.update_progress import LiveTimelineRenderer, UpdateProgressSession
from sase.uv_tool.runner import parse_uv_output
from tests.dev_update._execute_helpers import plan
from tests.dev_update._progress_helpers import StreamingRunner
from tests.main.update_command_helpers import (
    _DEV_RECEIPT,
    _args,
    _console,
    _dev_result,
    _install,
    _inventory,
    _record,
    _text,
    _versions,
)

_NOTICE = "sase: waiting up to 10m for sase bead work (pid "
_SGR = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


class _Launch:
    """A running ``sase bead work`` plus the fake clock the CLI waits on."""

    def __init__(self) -> None:
        self._lock = code_swap_reader_lock(
            op="bead.work", command=("sase", "bead", "work", "plan.md")
        )
        assert self._lock.__enter__().acquired is True
        self._held = True
        self.now = 0.0
        self.on_sleep: Callable[[], None] = lambda: None

    def finish(self) -> None:
        if self._held:
            self._held = False
            self._lock.__exit__(None, None, None)

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        self.on_sleep()


@pytest.fixture
def launch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Launch]:
    monkeypatch.setattr(
        journal_mod, "DEV_UPDATE_JOURNAL", str(tmp_path / "dev_update.jsonl")
    )
    running = _Launch()
    yield running
    running.finish()


def _update(
    tmp_path: Path,
    launch: _Launch,
    *,
    out: Console,
    err: Console,
    runner: StreamingRunner,
    sessions: list[UpdateProgressSession] | None = None,
    **args: bool,
) -> int:
    def session(**kwargs: Any) -> UpdateProgressSession:
        kwargs.pop("err", None)
        built = UpdateProgressSession(
            err, log_dir=tmp_path, clock=lambda: 0.0, **kwargs
        )
        if sessions is not None:
            sessions.append(built)
        return built

    def plan_update(_records: object, **_kwargs: object) -> DevUpdatePlan:
        return plan()

    return handle_update_command(
        _args(**args),
        console=out,
        err_console=err,
        probe_fn=lambda: _install(tmp_path, _DEV_RECEIPT),
        run_fn=lambda argv, **_kwargs: parse_uv_output("Nothing to upgrade"),
        inventory_fn=lambda: _inventory(
            _record("sase", role="host", source_root="/repo")
        ),
        plan_dev_update_fn=plan_update,
        run_dev_update_fn=runner,
        scheduler_running_fn=lambda: False,
        version_fn=_versions,
        clock=lambda: 0.0,
        progress_session_factory=session,
        code_swap_wait_fn=partial(
            cli_code_swap_wait, clock=lambda: launch.now, sleep=launch.sleep
        ),
    )


@pytest.mark.parametrize("mode", ["plain", "quiet", "json"])
def test_update_proceeds_once_the_launch_finishes(
    tmp_path: Path,
    launch: _Launch,
    capsys: pytest.CaptureFixture[str],
    mode: str,
) -> None:
    launch.on_sleep = launch.finish
    out, err, runner = _console(), _console(), StreamingRunner()

    code = _update(
        tmp_path,
        launch,
        out=out,
        err=err,
        runner=runner,
        **({} if mode == "plain" else {mode: True}),
    )

    assert code == 0
    assert launch.now == 1.0
    assert ("git", "-C", "/repo", "merge", "--ff-only", "origin/main") in [
        command for command, _ in runner.calls
    ]
    assert _text(err).count(_NOTICE) == 1
    assert _NOTICE not in _text(out)
    stdout = capsys.readouterr().out
    if mode == "json":
        payload = json.loads(stdout)
        assert payload["changed"] is True
        assert payload["dev"]["deferred"] is False


def test_live_timeline_shows_the_wait_on_the_running_step(
    tmp_path: Path, launch: _Launch
) -> None:
    stream = io.StringIO()
    err = Console(file=stream, width=200, force_terminal=True)
    sessions: list[UpdateProgressSession] = []
    frames: list[str] = []

    def on_sleep() -> None:
        renderer = sessions[0]._renderer
        assert isinstance(renderer, LiveTimelineRenderer)
        frame = _console()
        frame.print(renderer.frame())
        frames.append(_text(frame))
        launch.finish()

    launch.on_sleep = on_sleep
    code = _update(
        tmp_path,
        launch,
        out=_console(),
        err=err,
        runner=StreamingRunner(),
        sessions=sessions,
    )

    assert code == 0
    assert "Fast-forward checkouts" in frames[0]
    assert "waiting for sase bead work (pid " in frames[0]
    # The timeline already says it, so no extra line is printed over it.
    assert _NOTICE not in _SGR.sub("", stream.getvalue())


@pytest.mark.parametrize("mode", ["plain", "quiet", "json"])
def test_launch_that_never_finishes_defers(
    tmp_path: Path,
    launch: _Launch,
    capsys: pytest.CaptureFixture[str],
    mode: str,
) -> None:
    out, err, runner = _console(), _console(), StreamingRunner()

    code = _update(
        tmp_path,
        launch,
        out=out,
        err=err,
        runner=runner,
        **({} if mode == "plain" else {mode: True}),
    )

    assert code == 1
    assert launch.now == 600.0
    assert runner.calls == []
    stderr = _text(err)
    assert stderr.count(_NOTICE) == 1
    assert "✗" not in stderr
    assert "checking…" not in stderr
    if mode == "json":
        payload = json.loads(capsys.readouterr().out)
        assert payload["changed"] is False
        assert payload["dev"]["deferred"] is True
        package = payload["dev"]["packages"][0]
        assert package["status"] == "failed"
        assert package["reason"].startswith("deferred: sase bead work (pid ")
    else:
        assert "Dev update deferred · nothing changed" in stderr
        assert "Dev update failed" not in stderr


def test_ctrl_c_while_waiting_changes_nothing(tmp_path: Path, launch: _Launch) -> None:
    def interrupt() -> None:
        raise KeyboardInterrupt

    launch.on_sleep = interrupt
    out, err, runner = _console(), _console(), StreamingRunner()

    code = _update(tmp_path, launch, out=out, err=err, runner=runner)

    assert code == 130
    assert runner.calls == []
    assert "Interrupted" in _text(err)


@pytest.mark.parametrize(
    ("deferred", "color", "summary"),
    [
        (True, "\x1b[33m", "Dev update deferred · nothing changed"),
        (False, "\x1b[31m", "Dev update failed in 2.0s · 1 failed"),
    ],
)
def test_panel_tells_a_deferral_from_a_failure(
    deferred: bool, color: str, summary: str
) -> None:
    base = _dev_result(plan(), changed=False)
    result = replace(
        base,
        deferred=deferred,
        outcomes=tuple(
            replace(outcome, status="failed", reason="why") for outcome in base.outcomes
        ),
    )
    stream = io.StringIO()
    render_dev_update_result(
        result,
        elapsed=2.0,
        quiet=False,
        console=Console(
            file=stream, width=120, force_terminal=True, color_system="standard"
        ),
        failed=True,
    )

    text = stream.getvalue()
    assert text.startswith(f"{color}╭")
    assert summary in _SGR.sub("", text)
    assert ("✗" in text) is not deferred
    assert ("⚠" in text) is deferred
