"""``sase run`` defers to a code swap before it starts and retries swap fallout."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
import fcntl
import os
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from sase.dev_update.code_swap_lock import (
    _ENV_CODE_SWAP_LOCK_FD,
    code_swap_lock_path,
    code_swap_readers_active,
    code_swap_writer_lock,
)
from tests._workspace_provider_helpers import _patch_workflow_metadata, git_metadata


class _Stop(Exception):
    """Stands in for the re-exec, which never returns."""


def _launch(
    monkeypatch: pytest.MonkeyPatch,
    *,
    launch_error: BaseException | Callable[..., object],
    retry: Any,
) -> list[dict[str, Any]]:
    from sase.main.query_handler import _launch

    monkeypatch.delenv("SASE_AGENT", raising=False)
    _patch_workflow_metadata(monkeypatch, git_metadata)
    emitted: list[dict[str, Any]] = []
    with ExitStack() as stack:
        stack.enter_context(
            patch.object(_launch, "defer_launch_for_code_swap", lambda _argv: None)
        )
        stack.enter_context(
            patch.object(_launch, "retry_launch_after_code_swap", retry)
        )
        stack.enter_context(
            patch(
                "sase.agent.prompt_inputs.missing_required_input_names",
                return_value=[],
            )
        )
        stack.enter_context(
            patch(
                "sase.macro.unresolved.scan_query_for_unresolved_references",
                return_value=(),
            )
        )
        stack.enter_context(
            patch.object(_launch, "launch_agents_from_cwd", side_effect=launch_error)
        )
        stack.enter_context(
            patch(
                "sase.ops.commands.run.emit_run_launch_result",
                side_effect=lambda **kwargs: emitted.append(kwargs),
            )
        )
        _launch.launch_query("do work")
    return emitted


def test_deferral_runs_before_the_launch_reads_or_records_anything() -> None:
    from sase.main.query_handler import _launch

    calls: list[list[str]] = []

    def fake_defer(argv: list[str]) -> None:
        calls.append(argv)
        raise _Stop

    with (
        patch.object(_launch, "defer_launch_for_code_swap", fake_defer),
        patch("sase.ops.cli.load_request") as load_request,
        pytest.raises(_Stop),
    ):
        _launch.launch_query("do work")

    assert calls and calls[0][1:3] == ["-m", "sase"]
    load_request.assert_not_called()


def test_swap_skew_launch_failure_is_offered_to_the_retry_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[BaseException] = []

    def fake_retry(exc: BaseException, argv: list[str]) -> None:
        seen.append(exc)
        raise _Stop

    error = ImportError("cannot import name 'BeforeSpawnCallback'")
    with pytest.raises(_Stop):
        _launch(monkeypatch, launch_error=error, retry=fake_retry)

    assert seen == [error]


def test_failure_the_retry_declines_is_reported_as_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[BaseException] = []

    with pytest.raises(SystemExit) as exc_info:
        _launch(
            monkeypatch,
            launch_error=RuntimeError("no workspace available"),
            retry=lambda exc, _argv: seen.append(exc),
        )

    assert exc_info.value.code == 1
    assert [str(exc) for exc in seen] == ["no workspace available"]


def test_partial_multi_prompt_launch_is_never_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.agent.multi_prompt_launcher import MultiPromptPartialLaunchError

    seen: list[BaseException] = []
    error = MultiPromptPartialLaunchError([], RuntimeError("second segment failed"))

    with (
        patch(
            "sase.agent.partial_launch.rollback_partial_launch_results",
            return_value=type(
                "Rollback", (), {"terminated_pids": [], "released_workspaces": []}
            )(),
        ),
        pytest.raises(SystemExit),
    ):
        _launch(
            monkeypatch,
            launch_error=error,
            retry=lambda exc, _argv: seen.append(exc),
        )

    assert seen == []


# -- the guarded-exec lock handoff ---------------------------------------------


@pytest.fixture
def handed_off_lock(monkeypatch: pytest.MonkeyPatch) -> Iterator[int]:
    """Leave this process as the guarded-exec bootstrap's exec would."""
    path = code_swap_lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
    fcntl.flock(fd, fcntl.LOCK_SH)
    os.set_inheritable(fd, True)
    monkeypatch.setenv(_ENV_CODE_SWAP_LOCK_FD, str(fd))
    yield fd
    try:
        os.close(fd)
    except OSError:  # The launch adopted it, so the launch closed it.
        pass


def _writer_can_swap() -> bool:
    with code_swap_writer_lock() as writer:
        return writer.acquired


def test_launch_without_a_handoff_takes_no_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(_ENV_CODE_SWAP_LOCK_FD, raising=False)
    seen: list[bool] = []

    with (
        patch(
            "sase.dev_update.code_swap_lock.code_swap_reader_lock",
            side_effect=AssertionError("a plain sase run takes no lock"),
        ),
        pytest.raises(SystemExit),
    ):
        _launch(
            monkeypatch,
            launch_error=RuntimeError("no workspace available"),
            retry=lambda _exc, _argv: seen.append(_writer_can_swap()),
        )

    assert seen == [True]


@pytest.mark.parametrize(
    "error", [RuntimeError("stale wire"), ImportError("cannot import name 'X'")]
)
def test_handed_off_lock_is_released_before_a_failed_launch_may_wait(
    monkeypatch: pytest.MonkeyPatch, handed_off_lock: int, error: Exception
) -> None:
    held_while_launching: list[bool] = []
    free_before_retry: list[bool] = []

    def fail(*_args: object, **_kwargs: object) -> None:
        held_while_launching.append(not _writer_can_swap())
        assert os.get_inheritable(handed_off_lock) is False
        assert _ENV_CODE_SWAP_LOCK_FD not in os.environ
        raise error

    def fake_retry(_exc: BaseException, _argv: list[str]) -> None:
        free_before_retry.append(_writer_can_swap())
        raise _Stop

    with pytest.raises(_Stop):
        _launch(monkeypatch, launch_error=fail, retry=fake_retry)

    assert held_while_launching == [True]
    assert free_before_retry == [True]
    assert code_swap_readers_active() is None


def _refuse_launch(
    monkeypatch: pytest.MonkeyPatch, *, reexec: Any
) -> list[dict[str, Any]]:
    """Run a handed-off launch whose re-exec returns; it must not spawn."""
    from sase.main.query_handler import _launch

    emitted: list[dict[str, Any]] = []
    monkeypatch.setattr(_launch, "reexec_after_code_swap", reexec)
    with (
        patch.object(
            _launch,
            "launch_agents_from_cwd",
            side_effect=AssertionError("a refused launch must not spawn"),
        ),
        patch("sase.ops.cli.load_request") as load_request,
        patch(
            "sase.ops.commands.run.emit_run_launch_result",
            side_effect=lambda **kwargs: emitted.append(kwargs),
        ),
        pytest.raises(SystemExit) as exc_info,
    ):
        _launch.launch_query("do work")
    assert exc_info.value.code == 1
    load_request.assert_not_called()
    return emitted


def test_handoff_after_a_swap_reruns_fresh_without_the_lock_and_never_spawns(
    monkeypatch: pytest.MonkeyPatch, handed_off_lock: int
) -> None:
    from sase.main.query_handler import _launch

    reexecs: list[tuple[str, bool]] = []
    monkeypatch.setattr(_launch, "code_swap_since_boot", lambda: True)

    emitted = _refuse_launch(
        monkeypatch,
        reexec=lambda _argv, *, reason: reexecs.append((reason, _writer_can_swap())),
    )

    assert reexecs == [("a code swap completed after this command started", True)]
    assert [entry["success"] for entry in emitted] == [False]
    assert "No agent was started" in emitted[0]["message"]


def test_refused_handoff_waits_outside_the_lock_and_never_spawns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    active: list[str] = []
    waits: list[tuple[str, list[str]]] = []

    @contextmanager
    def refused(**_kwargs: object) -> Iterator[SimpleNamespace]:
        active.append("lock")
        try:
            yield SimpleNamespace(acquired=False, blocked_by="sase dev update (pid 7)")
        finally:
            active.clear()

    monkeypatch.setenv(_ENV_CODE_SWAP_LOCK_FD, "not-an-fd")
    monkeypatch.setattr("sase.dev_update.code_swap_lock.code_swap_reader_lock", refused)

    emitted = _refuse_launch(
        monkeypatch,
        reexec=lambda _argv, *, reason: waits.append((reason, list(active))),
    )

    assert waits == [("a code swap is in progress: sase dev update (pid 7)", [])]
    assert "sase dev update (pid 7)" in emitted[0]["message"]
