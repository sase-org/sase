"""Prompt-pane finalizer inventory worker tests."""

from __future__ import annotations

import asyncio
import gc
import inspect
import threading
import weakref
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import cast
from unittest.mock import patch

from textual.app import App, ComposeResult
from textual.widget import Widget
from textual.worker import Worker, WorkerState

from sase.ace.tui.widgets._file_completion_workers import (
    FileCompletionWorkerMixin,
    FinalizerInventoryWorkerResult,
)
from sase.ace.tui.widgets.prompt_text_area import PromptTextArea
from sase.finalizers.catalog import _FinalizerCatalogBuild, _FinalizerCatalogEntry
from tests.ace.tui._gc_cycles import measure_cycle_garbage_async

from .test_finalizer_completion import SAMPLE_FINALIZERS

_FINALIZER_RESULT_TYPE = (
    "sase.ace.tui.widgets._file_completion_worker_results."
    "FinalizerInventoryWorkerResult"
)
_KNOWN_ENTRY = _FinalizerCatalogBuild(
    status="ok",
    entries=(_FinalizerCatalogEntry(value="commit", provider_ref="builtin@commit"),),
)


def test_cold_finalizer_snapshot_schedules_one_threaded_worker() -> None:
    text_area = PromptTextArea()

    with patch.object(type(text_area), "run_worker") as run_worker:
        text_area._schedule_finalizer_inventory_load()
        text_area._schedule_finalizer_inventory_load()

    assert text_area._finalizer_inflight is True
    run_worker.assert_called_once()
    assert inspect.iscoroutinefunction(run_worker.call_args.args[0])
    assert run_worker.call_args.kwargs["group"] == "prompt-finalizers"
    assert run_worker.call_args.kwargs.get("thread", False) is False


async def test_mount_warms_finalizer_inventory_off_the_ui_thread() -> None:
    from ._completion_helpers import CompletionTestApp

    app = CompletionTestApp()
    with patch.object(PromptTextArea, "run_worker") as run_worker:
        async with app.run_test():
            groups = [call.kwargs.get("group") for call in run_worker.call_args_list]
            assert "prompt-finalizers" in groups


def test_app_override_skips_the_config_worker() -> None:
    text_area = PromptTextArea()
    fake_app = SimpleNamespace(finalizer_inventory=lambda: (SAMPLE_FINALIZERS, True))

    with (
        patch.object(PromptTextArea, "app", fake_app),
        patch.object(PromptTextArea, "run_worker") as run_worker,
    ):
        text_area._schedule_finalizer_inventory_load()
        state = text_area._finalizer_inventory_state()

    run_worker.assert_not_called()
    assert state[0] == "warm"


def test_stale_finalizer_result_does_not_refresh_a_non_final_menu() -> None:
    text_area = PromptTextArea()
    text_area._file_completion_active = True
    text_area._completion_kind = "directive_arg"
    text_area.load_text("%wait:coder")
    text_area.cursor_location = (0, len("%wait:coder"))

    with patch.object(text_area, "_refresh_file_completion_from_cursor") as refresh:
        text_area._apply_finalizer_inventory_result(
            FinalizerInventoryWorkerResult(rows=SAMPLE_FINALIZERS, available=True)
        )

    refresh.assert_not_called()
    assert text_area._finalizer_available is True


def test_warm_result_refreshes_an_open_finalizer_menu() -> None:
    text_area = PromptTextArea()
    text_area._file_completion_active = True
    text_area._completion_kind = "directive_arg"
    text_area.load_text("%final:")
    text_area.cursor_location = (0, len("%final:"))

    with patch.object(text_area, "_refresh_file_completion_from_cursor") as refresh:
        text_area._apply_finalizer_inventory_result(
            FinalizerInventoryWorkerResult(rows=SAMPLE_FINALIZERS, available=True)
        )

    refresh.assert_called_once()


def test_worker_error_marks_catalog_unavailable() -> None:
    text_area = PromptTextArea()
    text_area._finalizer_inflight = True
    worker = SimpleNamespace(
        name="prompt-finalizers",
        group="prompt-finalizers",
        result=None,
    )
    event = cast(
        Worker.StateChanged,
        SimpleNamespace(worker=worker, state=WorkerState.ERROR),
    )

    with patch.object(text_area, "_refresh_file_completion_from_cursor"):
        text_area.on_worker_state_changed(event)

    assert text_area._finalizer_inflight is False
    assert text_area._finalizer_available is False
    assert text_area._finalizer_inventory == ()


async def test_worker_task_uses_the_cached_catalog_builder() -> None:
    text_area = PromptTextArea()
    captured: list[object] = []

    with patch.object(type(text_area), "run_worker") as run_worker:
        text_area._schedule_finalizer_inventory_load()
        captured.append(run_worker.call_args.args[0])

    task = captured[0]
    assert inspect.iscoroutinefunction(task)
    catalog = _FinalizerCatalogBuild(
        status="ok",
        entries=(
            _FinalizerCatalogEntry(value="commit", provider_ref="builtin@commit"),
        ),
    )
    with patch(
        "sase.finalizers.catalog.build_finalizer_completion_catalog",
        return_value=catalog,
    ) as builder:
        result = await task()

    builder.assert_called_once()
    assert isinstance(result, FinalizerInventoryWorkerResult)
    assert result.available is True
    assert result.rows[0]["value"] == "commit"


def _pool_worker_name() -> str | None:
    """Read the pooled thread's Textual worker name without copying context."""
    from textual.worker import active_worker

    try:
        worker = active_worker.get()
    except LookupError:
        return None
    return str(worker.name)


class _FinalizerInventoryWidget(FileCompletionWorkerMixin, Widget):
    """Minimal Textual host for the prompt-finalizers worker boundary."""

    def __init__(self) -> None:
        super().__init__()
        self._file_completion_active = False
        self._completion_kind = ""
        self._finalizer_inventory: tuple[dict[str, object], ...] | None = None
        self._finalizer_available = False
        self._finalizer_inflight = False
        self._terminal = asyncio.Event()
        self._terminal_names: frozenset[str] = frozenset()
        self._worker_ref: weakref.ref[object] | None = None
        self._result_ref: weakref.ref[object] | None = None

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        self._prompt_worker_hook(event)
        if event.state not in (
            WorkerState.SUCCESS,
            WorkerState.ERROR,
            WorkerState.CANCELLED,
        ):
            return
        if event.worker.group == "prompt-finalizers":
            self._worker_ref = weakref.ref(event.worker)
            result = event.worker.result
            self._result_ref = weakref.ref(result) if result is not None else None
        if event.worker.name in self._terminal_names:
            self._terminal.set()


class _FinalizerInventoryApp(App[None]):
    def compose(self) -> ComposeResult:
        yield _FinalizerInventoryWidget()


def _run_isolated(run: Callable[[asyncio.AbstractEventLoop], object]) -> None:
    loop = asyncio.new_event_loop()
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="finalizer-gc")
    loop.set_default_executor(executor)
    try:
        loop.run_until_complete(run(loop))
    finally:
        loop.run_until_complete(loop.shutdown_default_executor())
        loop.run_until_complete(loop.shutdown_asyncgens())
        loop.close()


async def _assert_finalizer_worker_releases_pool(
    loop: asyncio.AbstractEventLoop,
    *,
    fail_builder: bool,
) -> None:
    ui_thread = threading.get_ident()
    build_threads: list[int] = []

    def builder() -> _FinalizerCatalogBuild:
        build_threads.append(threading.get_ident())
        if fail_builder:
            raise RuntimeError("catalog boom")
        return _KNOWN_ENTRY

    baseline = await loop.run_in_executor(None, _pool_worker_name)
    app = _FinalizerInventoryApp()
    with patch(
        "sase.finalizers.catalog.build_finalizer_completion_catalog",
        side_effect=builder,
    ):
        async with app.run_test() as pilot:
            widget = app.query_one(_FinalizerInventoryWidget)
            widget._terminal = asyncio.Event()
            widget._terminal_names = frozenset({"prompt-finalizers"})
            widget._schedule_finalizer_inventory_load()
            widget._schedule_finalizer_inventory_load()
            await widget._terminal.wait()
            await pilot.pause()

            post = await loop.run_in_executor(None, _pool_worker_name)
            assert build_threads == [build_threads[0]]
            assert len(build_threads) == 1
            assert build_threads[0] != ui_thread
            assert widget._finalizer_inflight is False
            if fail_builder:
                assert widget._finalizer_available is False
                assert widget._finalizer_inventory == ()
            else:
                assert widget._finalizer_available is True
                assert widget._finalizer_inventory is not None
                assert widget._finalizer_inventory[0]["value"] == "commit"
            assert post == baseline

            worker_ref = widget._worker_ref
            result_ref = widget._result_ref
            assert worker_ref is not None
            gc.collect()
            assert worker_ref() is None
            assert result_ref is None or result_ref() is None

            async def reuse() -> None:
                widget._terminal = asyncio.Event()
                widget._terminal_names = frozenset({"trivial-reuse"})
                widget.run_worker(lambda: None, name="trivial-reuse", thread=True)
                await widget._terminal.wait()
                await pilot.pause()

            report = await measure_cycle_garbage_async(reuse, warmup=0, repeat=1)
            assert report.count(_FINALIZER_RESULT_TYPE) == 0, report.describe()


def test_finalizer_worker_restores_pool_and_releases_result() -> None:
    _run_isolated(
        lambda loop: _assert_finalizer_worker_releases_pool(loop, fail_builder=False)
    )


def test_failing_finalizer_builder_clears_pool_and_marks_unavailable() -> None:
    _run_isolated(
        lambda loop: _assert_finalizer_worker_releases_pool(loop, fail_builder=True)
    )
