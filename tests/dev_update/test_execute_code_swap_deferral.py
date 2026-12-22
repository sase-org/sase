"""How a code-swap wait and its deferral show up while a dev update executes."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from sase.dev_update.code_swap_lock import (
    CodeSwapWait,
    code_swap_advisory_reader_lock,
    code_swap_reader_lock,
)
from sase.dev_update.execute import execute_dev_update
from sase.dev_update.models import (
    DevCommandResult,
    DevReconcileStep,
    DevUpdatePlan,
)
from sase.update_progress.timeline import TimelineModel, walk
from tests.dev_update._execute_helpers import plan
from tests.dev_update._progress_helpers import RecordingProgress, StreamingRunner

_REV_LIST = (
    "git",
    "-C",
    "/repo",
    "rev-list",
    "--left-right",
    "--count",
    "HEAD...origin/main",
)
_MERGE = ("git", "-C", "/repo", "merge", "--ff-only", "origin/main")
_RECONCILE = ("uv", "tool", "install", "sase")
_LEVEL = DevCommandResult(0, stdout="0 0")


class _FakeReader:
    """A recorded ``sase bead work`` reader that a fake sleep can release."""

    def __init__(self) -> None:
        self._lock = code_swap_reader_lock(
            op="bead.work", command=("sase", "bead", "work", "plan.md")
        )
        self.held = False

    def acquire(self) -> None:
        assert self._lock.__enter__().acquired is True
        self.held = True

    def release(self) -> None:
        if self.held:
            self.held = False
            self._lock.__exit__(None, None, None)


def _wait(
    *,
    on_sleep: Callable[[], None] = lambda: None,
    on_wait: Callable[[str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> CodeSwapWait:
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds
        on_sleep()

    return CodeSwapWait(
        timeout_seconds=3.0,
        on_wait=on_wait,
        cancel_check=cancel_check,
        clock=lambda: now[0],
        sleep=sleep,
    )


def _reconcile_plan() -> DevUpdatePlan:
    return plan(
        reconcile=(
            DevReconcileStep(
                kind="uv_tool_install",
                label="Reinstall uv-tool editable Python packages",
                command=_RECONCILE,
            ),
        )
    )


def _rows(model: TimelineModel) -> dict[str, tuple[str, str | None]]:
    return {row.id: (row.status, row.detail) for _, row in walk(model.snapshot())}


def test_wait_is_shown_on_the_merge_step_and_cleared() -> None:
    model = TimelineModel()
    reader = _FakeReader()
    seen: list[str] = []
    frames: list[dict[str, tuple[str, str | None]]] = []

    def on_sleep() -> None:
        frames.append(_rows(model))
        reader.release()

    reader.acquire()
    try:
        result = execute_dev_update(
            plan(),
            run=StreamingRunner(),
            progress=model,
            wait=_wait(on_sleep=on_sleep, on_wait=seen.append),
        )
    finally:
        reader.release()

    assert result.changed is True
    assert result.deferred is False
    status, detail = frames[0]["merge"]
    assert status == "running"
    assert detail is not None and detail.startswith("waiting for sase bead work (pid ")
    assert frames[0]["merge:/repo"] == ("pending", None)
    # The caller's own hook still runs.
    assert detail == f"waiting for {seen[0]}"
    assert _rows(model)["merge"] == ("done", "")


@pytest.mark.parametrize("cancelled", [False, True])
def test_unfinished_wait_warns_without_running_git(cancelled: bool) -> None:
    model = TimelineModel()
    runner = StreamingRunner()
    with code_swap_reader_lock(op="bead.work", command=("sase", "bead", "work")):
        result = execute_dev_update(
            _reconcile_plan(),
            run=runner,
            progress=model,
            wait=_wait(cancel_check=(lambda: True) if cancelled else None),
        )

    assert runner.calls == []
    assert result.deferred is True
    assert result.changed is False
    assert result.outcomes[0].status == "failed"
    reason = result.outcomes[0].reason
    assert reason.startswith("deferred: ")
    assert ("cancelled" in reason) is cancelled
    rows = _rows(model)
    assert rows["merge"] == ("warned", reason)
    assert rows["merge:/repo"] == ("skipped", "deferred · not updated")


def test_deferral_without_a_wait_leaves_no_checking_row() -> None:
    progress = RecordingProgress()
    with code_swap_reader_lock(op="bead.work", command=("sase", "bead", "work")):
        result = execute_dev_update(plan(), run=StreamingRunner(), progress=progress)

    assert result.deferred is True
    assert ("start", "merge:/repo", None, "checking…") in progress.events
    assert progress.finishes("merge:/repo") == [
        ("finish", "merge:/repo", "skipped", "deferred · not updated")
    ]


def test_real_failure_is_not_a_deferral() -> None:
    runner = StreamingRunner({_MERGE: DevCommandResult(1, stderr="no fast-forward")})

    result = execute_dev_update(plan(), run=runner)

    assert result.outcomes[0].status == "failed"
    assert result.deferred is False


def test_checkout_made_current_during_the_first_wait_still_reconciles() -> None:
    reader = _FakeReader()
    model = TimelineModel()
    runner = StreamingRunner({_REV_LIST: _LEVEL})
    reader.acquire()
    try:
        result = execute_dev_update(
            _reconcile_plan(),
            run=runner,
            progress=model,
            wait=_wait(on_sleep=reader.release),
        )
    finally:
        reader.release()

    assert [outcome.status for outcome in result.outcomes] == ["updated"]
    assert _RECONCILE in [command for command, _ in runner.calls]
    assert _rows(model)["merge:/repo"] == ("done", "already current")


def test_checkout_made_current_during_the_lock_wait_still_reconciles() -> None:
    reader = _FakeReader()
    runner = StreamingRunner(
        sequences={_REV_LIST: [DevCommandResult(0, stdout="0 2"), _LEVEL]}
    )

    waits: list[str] = []

    def run(argv, **kwargs):  # type: ignore[no-untyped-def]
        # The blocker arrives only after the first wait found nothing.
        if tuple(argv) == _REV_LIST and not waits:
            reader.acquire()
        return runner(argv, **kwargs)

    try:
        result = execute_dev_update(
            _reconcile_plan(),
            run=run,
            wait=_wait(on_sleep=reader.release, on_wait=waits.append),
        )
    finally:
        reader.release()

    assert len(waits) == 1
    assert runner.sequences[_REV_LIST] == []
    assert [outcome.status for outcome in result.outcomes] == ["updated"]
    assert _RECONCILE in [command for command, _ in runner.calls]


@pytest.mark.parametrize("with_policy", [False, True])
def test_current_checkout_without_an_actual_wait_still_fails(
    with_policy: bool,
) -> None:
    runner = StreamingRunner({_REV_LIST: _LEVEL})
    policy = _wait() if with_policy else None
    with code_swap_advisory_reader_lock(op="agent.runner", command=("agent",)):
        result = execute_dev_update(_reconcile_plan(), run=runner, wait=policy)

    assert result.outcomes[0].reason == "/repo: already current"
    assert result.deferred is False
    assert _RECONCILE not in [command for command, _ in runner.calls]
