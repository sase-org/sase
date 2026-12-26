"""Runtime and configuration isolation fixtures shared by the test suite."""

from collections.abc import Iterator
import os
from pathlib import Path
import threading
from unittest.mock import patch

import pytest

_CONFIG_TOKEN_REFRESH_JOIN_TIMEOUT_SECONDS = 2.0


@pytest.fixture(scope="session")
def _test_llm_bin(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Provide a harmless CLI stub for default-provider autodetection tests."""
    bin_dir = tmp_path_factory.mktemp("llm-bin")
    claude = bin_dir / "claude"
    claude.write_text(
        "#!/bin/sh\n"
        'if [ "${1:-}" = "--version" ]; then\n'
        "  printf 'Claude Code test stub\\n'\n"
        "  exit 0\n"
        "fi\n"
        "printf 'Claude Code test stub\\n' >&2\n"
        "exit 0\n",
        encoding="utf-8",
    )
    claude.chmod(0o755)
    return bin_dir


@pytest.fixture(autouse=True)
def _default_test_llm_cli(monkeypatch: pytest.MonkeyPatch, _test_llm_bin: Path) -> None:
    """Keep tests deterministic on CI hosts without provider CLIs installed."""
    path = os.environ.get("PATH", "")
    monkeypatch.setenv("PATH", f"{_test_llm_bin}{os.pathsep}{path}")


@pytest.fixture(autouse=True)
def _confine_agent_termination_to_test_children(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    """Never let a test signal a process it did not start.

    Cleanup-transaction tests run agents with invented pids (111, 12345). The
    durable stage terminates the pid it is given, which would signal whatever
    real process holds that number. Only descendants of the pytest process, and
    the fake runners this test launched through ``launch_runner`` (which stay
    targets after they die and their orphans are reparented), are real terminate
    targets; any other pid reports ``already_stopped``.
    """
    from sase.agent import user_kill
    from sase.agent.process_tree import descendants_of, read_process_table
    from tests._agent_process_tree_helpers import LAUNCHED_RUNNER_PIDS

    real_terminate = user_kill.terminate_agent_processes
    LAUNCHED_RUNNER_PIDS.clear()

    def guarded(pid: int, **kwargs: object) -> user_kill.AgentTerminationResult:
        if pid not in LAUNCHED_RUNNER_PIDS and pid not in descendants_of(
            [os.getpid()], read_process_table()
        ):
            return user_kill.AgentTerminationResult(True, "already_stopped", pid, pid)
        return real_terminate(pid, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(user_kill, "terminate_agent_processes", guarded)
    yield
    LAUNCHED_RUNNER_PIDS.clear()


@pytest.fixture(autouse=True)
def _isolate_default_llm_effort(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent ambient config/state from forcing a default effort in tests."""
    monkeypatch.setattr("sase.llm_provider.config._get_default_effort", lambda: None)
    monkeypatch.setattr(
        "sase.llm_provider.config._get_temporary_default_effort", lambda now: None
    )


@pytest.fixture(autouse=True)
def _freeze_model_alias_defaults(
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> Iterator[None]:
    """Use test-owned model-alias defaults unless a test asks for the real file."""
    from tests._model_alias_defaults_fixture import install_frozen_model_alias_defaults

    if "real_model_alias_defaults" not in request.fixturenames:
        install_frozen_model_alias_defaults(monkeypatch)
    yield


@pytest.fixture
def real_model_alias_defaults() -> Iterator[None]:
    """Exercise the packaged ``models.yml`` manifest instead of the fixture."""
    from sase.llm_provider import model_alias_policy

    model_alias_policy._load_model_alias_defaults.cache_clear()
    yield
    model_alias_policy._load_model_alias_defaults.cache_clear()


@pytest.fixture(autouse=True)
def _isolate_runner_limit_override(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent ambient machine-wide runner state from changing tests."""
    monkeypatch.setattr(
        "sase.config.runner_limit_override.get_active_runner_limit_override",
        lambda now=None: None,
    )
    monkeypatch.setattr(
        "sase.ace.tui.modals.models_panel.get_active_runner_limit_override",
        lambda now=None: None,
    )


@pytest.fixture(autouse=True)
def _isolate_git_remote_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the suite off the network: no test may run ``ssh -T git@github.com``.

    Consumers resolve ``probe_git_remote_auth`` through its module at call time,
    so this answers ``unknown`` (never a credential failure) for all of them. A
    test of the probe itself imports the real function at module import time.
    """
    monkeypatch.setattr(
        "sase.service.ssh_agent.probe_git_remote_auth", lambda _env: "unknown"
    )


@pytest.fixture(autouse=True)
def _mock_system_clipboard(request: pytest.FixtureRequest):
    """Prevent tests from touching the real system clipboard / X11 display."""
    if request.node.get_closest_marker("real_clipboard"):
        yield
        return

    with patch("sase.core.clipboard._clipboard_commands", return_value=[]):
        yield


def _drain_config_token_refresh(
    *, timeout: float = _CONFIG_TOKEN_REFRESH_JOIN_TIMEOUT_SECONDS
) -> None:
    """Invalidate the token generation and stop the long-lived revalidator.

    The module pointer is cleared only when the observed worker has exited.
    A timed-out join leaves a still-live worker registered and raises so a
    later test cannot inherit a silently orphaned single-flight slot.
    """
    import time as _time

    from sase.config import _cache as config_cache
    from sase.config import core as config_core

    with config_cache._current_config_token_cache_lock:
        config_cache._reset_current_config_token_cache_locked()
        thread = config_cache._current_config_token_refresh_thread
        stop = config_cache._config_token_revalidator_stop
        wake = config_cache._config_token_revalidator_wake
    skipped_join = thread is None or thread is threading.current_thread()
    if stop is not None and thread is not threading.current_thread():
        stop.set()
    if wake is not None and thread is not threading.current_thread():
        try:
            wake.set()
        except Exception:
            pass
    if thread is not None and thread is not threading.current_thread():
        # The getter registers the thread under the lock and starts it after
        # releasing the lock. Joining in that window raises "cannot join
        # thread before it is started", so wait (bounded by the join timeout)
        # for the registering caller to start it before joining.
        deadline = _time.perf_counter() + timeout
        while thread.ident is None and _time.perf_counter() < deadline:
            _time.sleep(0.001)
        remaining = max(0.0, deadline - _time.perf_counter())
        if thread.ident is None:
            # Never started: stop is already set, so a late start exits
            # immediately instead of orphaning. Treat as drained once the
            # registering caller can no longer leave a live worker behind.
            with config_cache._current_config_token_cache_lock:
                if config_cache._current_config_token_refresh_thread is thread:
                    config_cache._current_config_token_refresh_thread = None
                    config_cache._config_token_revalidator_stop = None
                    config_cache._config_token_revalidator_wake = None
            return
        thread.join(timeout=remaining)
    with config_cache._current_config_token_cache_lock:
        if config_cache._current_config_token_refresh_thread is not thread:
            return
        if thread is not None and thread.is_alive():
            if skipped_join:
                return
            raise RuntimeError(
                f"{config_core.CONFIG_TOKEN_REFRESH_THREAD_NAME} did not exit "
                f"within {timeout}s; leaving the live worker registered"
            )
        config_cache._current_config_token_refresh_thread = None
        config_cache._config_token_revalidator_stop = None
        config_cache._config_token_revalidator_wake = None


def _clear_function_cache(cached: object) -> None:
    """Clear a functools cache when the object still exposes ``cache_clear``.

    Yield teardown of ``_clear_config_caches`` runs while the test's
    ``monkeypatch`` is still active (it is owned by ``_isolate_sase_home``).
    Tests often replace these helpers with lambdas, so the live module
    attribute cannot be assumed to be the original cached function.
    """
    cache_clear = getattr(cached, "cache_clear", None)
    if callable(cache_clear):
        cache_clear()


def _clear_notification_tab_style_caches_if_loaded() -> None:
    """Clear TUI notification-tab style caches without importing TUI modules."""
    import sys

    module = sys.modules.get("sase.ace.tui.widgets.notification_tab_style")
    if module is None:
        return
    _clear_function_cache(getattr(module, "_configured_tab_styles_for_token", None))
    _clear_function_cache(getattr(module, "_indicator_max_counts_for_token", None))


def _clear_notification_delivery_caches_if_loaded() -> None:
    """Clear the token-cached delivery rules without importing them early."""
    import sys

    module = sys.modules.get("sase.notifications.delivery")
    if module is None:
        return
    _clear_function_cache(getattr(module, "_delivery_rules_for_token", None))


def _clear_notification_snapshot_cache_if_loaded() -> None:
    """Drop memoized notification snapshots without importing the facade early."""
    import sys

    module = sys.modules.get("sase.core.notification_store_facade")
    if module is None:
        return
    invalidate = getattr(module, "invalidate_notification_snapshot_cache", None)
    if callable(invalidate):
        invalidate()


def _clear_associated_plan_sheet_caches_if_loaded() -> None:
    """Drop accepted-plan sheets and their signatures keyed by test plan paths.

    Plan enrichment memoizes each plan file's sheet and its signature by path.
    Tests write those plans under per-test temp directories, so a leftover
    signature would let a later test reuse a sheet it never loaded.
    """
    import sys

    module = sys.modules.get("sase.ace.tui.models._agent_associated_plan_summary")
    if module is not None:
        for name in (
            "_ASSOCIATED_PLAN_SHEET_CACHE",
            "_ASSOCIATED_PLAN_SHEET_SIGNATURES",
        ):
            cache = getattr(module, name, None)
            if isinstance(cache, dict):
                cache.clear()
    peek_module = sys.modules.get("sase.ace.tui.models._agent_associated_plan_cache")
    if peek_module is not None:
        clear_peek = getattr(
            peek_module, "clear_agent_plan_enrichment_peek_cache", None
        )
        if callable(clear_peek):
            clear_peek()


def _clear_lazy_syntax_caches_if_loaded() -> None:
    """Drop syntax-highlight render caches warmed by earlier tests.

    These bounded caches hold highlighted text and rendered segments for
    whatever file content earlier tests displayed, so later tests would
    otherwise start on a hit or a miss depending on test order.
    """
    import sys

    module = sys.modules.get("sase.ace.tui.util.lazy_syntax")
    if module is None:
        return
    for name in (
        "_segment_cache_by_content_and_style",
        "_measurement_cache_by_content_and_style",
        "_highlight_cache_by_content",
    ):
        cache = getattr(module, name, None)
        if isinstance(cache, dict):
            cache.clear()


def _clear_project_display_caches_if_loaded() -> None:
    """Drop project display snapshots and freshness tokens from earlier tests.

    Both maps are keyed by each test's isolated projects root, so without a
    reset they keep growing across the suite (hundreds of stale homes per
    worker) and a later test can inherit an earlier test's snapshot. The
    humanize memo is retired the same way an invalidation retires it.
    """
    import sys

    module = sys.modules.get("sase._project_display_cache")
    if module is None:
        return
    lock = getattr(module, "_PROJECT_DISPLAY_NAME_CACHE_LOCK", None)
    if lock is None:
        return
    with lock:
        for name in (
            "_PROJECT_DISPLAY_NAME_CACHE",
            "_PROJECT_DISPLAY_FRESHNESS_TOKENS",
        ):
            cache = getattr(module, name, None)
            if isinstance(cache, dict):
                cache.clear()
    bump = getattr(module, "_bump_humanize_cache", None)
    if callable(bump):
        bump()


def _clear_tui_session_memos_if_loaded() -> None:
    """Drop TUI process memos that otherwise carry one test's session into the next.

    - prebuilt deck bodies: rendered strips for an earlier test's cards;
    - stranded-toast baselines: a later test's first report would toast as
      a transition instead of setting its quiet baseline;
    - the gate-notification index: an identity memo that pins an earlier
      test's notification snapshot.
    """
    import sys

    deferred = sys.modules.get("sase.ace.tui.widgets.decks.panel_view_deferred")
    if deferred is not None:
        prebuilt = getattr(deferred, "_prebuilt_bodies", None)
        if isinstance(prebuilt, dict):
            prebuilt.clear()

    toasts = sys.modules.get("sase.ace.tui.actions.agents._stranded_toasts")
    if toasts is not None:
        seen = getattr(toasts, "_SEEN_LEAVES", None)
        if isinstance(seen, dict):
            seen.clear()

    enter_index = sys.modules.get("sase.ace.tui.actions.agents._agent_enter_index")
    if enter_index is not None:
        for name in ("_INDEX_CACHE_REF", "_INDEX_CACHE"):
            if hasattr(enter_index, name):
                setattr(enter_index, name, None)


def _stop_footprint_flusher_if_loaded() -> None:
    """Stop the process-wide Footprint flush thread and drop its pending hits.

    The first counted TUI action starts a daemon that wakes every minute for
    the life of the worker. Left running, it reads the generation file during
    a later test, which fails tests that forbid file I/O on any thread, and it
    writes an earlier test's hits under the later test's home.
    """
    import sys

    module = sys.modules.get("sase.footprint._tui")
    if module is None:
        return
    reset = getattr(module, "_reset_for_tests", None)
    if callable(reset):
        reset()


def _clear_artifacts_tab_cache_if_loaded() -> None:
    """Drop the process-wide Artifacts tab descriptors and retire their refresher.

    ``resolve_artifacts_subtabs`` serves its last descriptors immediately and
    rebuilds them on a daemon thread when the provider source token changes,
    so without a reset one test's provider discovery (or a refresh thread it
    started that publishes after its patches are gone) answers a later test's
    first lookup. The reset bumps the cache epoch, which also stops an
    in-flight refresh from publishing into the next test.
    """
    import sys

    module = sys.modules.get("sase.ace.tui.artifact_tabs")
    if module is None:
        return
    reset = getattr(module, "reset_artifacts_subtabs_cache", None)
    if callable(reset):
        reset()


def _capture_derived_config_cache_helpers() -> tuple[object, object, object]:
    """Bind the real cached helpers before tests replace their names."""
    from sase.llm_provider import config as llm_provider_config
    from sase.llm_provider import launch_alias_overrides
    from sase.llm_provider._registry_state import provider_cli_available

    return (
        llm_provider_config._get_model_aliases_for_token,
        launch_alias_overrides._parse_env_value,
        provider_cli_available,
    )


_DERIVED_CONFIG_CACHE_HELPERS: tuple[object, object, object] | None = None


def _derived_config_cache_helpers() -> tuple[object, object, object]:
    """Return the original cached helpers captured on first isolation setup."""
    global _DERIVED_CONFIG_CACHE_HELPERS
    if _DERIVED_CONFIG_CACHE_HELPERS is None:
        _DERIVED_CONFIG_CACHE_HELPERS = _capture_derived_config_cache_helpers()
    return _DERIVED_CONFIG_CACHE_HELPERS


def reset_process_feature_flags() -> None:
    """Unpin the process feature-flag snapshot so the next read re-resolves.

    Installation is deliberately once-per-process, so nothing in ``src``
    resets a pinned snapshot and this seam belongs to the test harness.
    """
    from sase.feature_flags import snapshot as flag_snapshot

    with flag_snapshot._lock:
        flag_snapshot._snapshot = None
        flag_snapshot._installed = False
        flag_snapshot._cleanup_request = None
        flag_snapshot._cleanup_running = False
        flag_snapshot._override_stack.clear()
        flag_snapshot._cli_values.clear()


def _stop_orphaned_proc_observers_if_loaded() -> None:
    """Stop leaked ACE proc observers without importing the TUI into every test."""
    import sys

    module = sys.modules.get("sase.ace.tui.proc_observer")
    if module is None:
        return
    stop = getattr(module, "stop_orphaned_proc_observers", None)
    if callable(stop):
        stop()


def _drain_header_enrichment_services_if_loaded(
    *, timeout: float = _CONFIG_TOKEN_REFRESH_JOIN_TIMEOUT_SECONDS
) -> None:
    """Join header-enrichment resolvers without importing the TUI into every test."""
    import sys

    module = sys.modules.get(
        "sase.ace.tui.widgets.prompt_panel._agent_display_header_worker"
    )
    if module is None:
        return
    live_services = getattr(module, "_live_services", None)
    if not callable(live_services):
        return
    errors: list[str] = []
    for service in live_services():
        try:
            service.drain(timeout=timeout)
        except RuntimeError as exc:
            errors.append(str(exc))
    if errors:
        raise RuntimeError("; ".join(errors))


def _drain_config_producers_then_refresh(
    *, timeout: float = _CONFIG_TOKEN_REFRESH_JOIN_TIMEOUT_SECONDS
) -> None:
    """Finish header resolvers before joining ``sase-config-token-refresh``."""
    _drain_header_enrichment_services_if_loaded(timeout=timeout)
    _drain_config_token_refresh(timeout=timeout)


def _reset_derived_config_caches() -> None:
    """Drop process-global config, identity, and derived layer caches."""
    from sase.config import core as config_core
    from sase.config import file_hooks as file_hooks_config
    from sase.artifact_providers import reset_artifact_provider_registry_cache
    from sase.config import mentor as mentor_config
    from sase._linked_repo_identity import reset_repo_identity_caches
    from sase.repo_inventory import reset_repo_inventory_memo

    reset_repo_identity_caches()
    # Explicit per-test drop of any command-scoped inventory memo (also
    # cleared via reset_repo_identity_caches above).
    reset_repo_inventory_memo()
    reset_artifact_provider_registry_cache()
    reset_process_feature_flags()
    _stop_orphaned_proc_observers_if_loaded()
    _clear_notification_tab_style_caches_if_loaded()
    _clear_notification_delivery_caches_if_loaded()
    _clear_notification_snapshot_cache_if_loaded()
    _clear_associated_plan_sheet_caches_if_loaded()
    _clear_lazy_syntax_caches_if_loaded()
    _clear_project_display_caches_if_loaded()
    _clear_tui_session_memos_if_loaded()
    _stop_footprint_flusher_if_loaded()
    _clear_artifacts_tab_cache_if_loaded()
    _drain_config_producers_then_refresh()
    config_core.clear_config_cache()
    for cached in _derived_config_cache_helpers():
        _clear_function_cache(cached)

    mentor_config._mentor_profiles_cache_token = None
    mentor_config._mentor_profiles_cache_value = None
    mentor_config._local_profile_names_cache_token = None
    mentor_config._local_profile_names_cache_value = None

    file_hooks_config._file_hooks_cache_token = None
    file_hooks_config._file_hooks_cache_value = None
    file_hooks_config._file_hook_diagnostics_cache_value = None


@pytest.fixture(autouse=True)
def _isolate_plugin_config(
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> None:
    """Keep plugin-contributed ``sase_config`` layers out of default tests.

    Tests assert bundled defaults. A required plugin's ``default_config.yml``
    (for example ``ace.tribes.research`` from sase-research-artifacts) must
    not change suite expectations just because that plugin is installed.
    Request ``real_plugin_config`` to exercise the production merge.
    """
    if "real_plugin_config" not in request.fixturenames:
        monkeypatch.setenv("SASE_DISABLE_PLUGIN_CONFIG", "1")


@pytest.fixture
def real_plugin_config(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Load installed plugin ``sase_config`` layers into merged config."""
    monkeypatch.delenv("SASE_DISABLE_PLUGIN_CONFIG", raising=False)
    monkeypatch.delenv("SASE_DISABLE_PLUGINS", raising=False)
    _reset_derived_config_caches()
    yield
    _reset_derived_config_caches()


@pytest.fixture(autouse=True)
def _clear_config_caches(
    _isolate_sase_home: None,
    _isolate_plugin_config: None,
) -> Iterator[None]:
    """Isolate the process-global config cache around each test.

    Setup runs after ``_isolate_sase_home`` has redirected ``CONFIG_DIR`` and
    ``_isolate_plugin_config`` has decided whether plugin ``sase_config``
    layers belong, so a leftover reader cannot install a host-path token or
    a plugin layer into the successor's generation. Teardown stops orphaned
    ``sase-ace-proc-observer`` threads, drains header-enrichment resolvers,
    drains ``sase-config-token-refresh``, and clears derived caches again
    before monkeypatch restores host paths.
    """
    _reset_derived_config_caches()
    yield
    _reset_derived_config_caches()


@pytest.fixture(autouse=True)
def _pin_configured_timezone() -> Iterator[None]:
    """Pin the configured timezone to ``America/New_York`` for every test.

    Production resolves an unset ``timezone`` config to the host system tz (see
    :func:`sase.core.time.get_timezone`), which would make wall-clock rendering
    host-dependent — Eastern on a dev machine, UTC on CI — and break the visual
    snapshots and every ``get_timezone()``-relative assertion. Pinning the
    process cache here keeps all tests on one deterministic clock regardless of
    host. Tests that exercise timezone resolution or divergence (see
    ``tz_divergence``) reset and re-pin as needed.

    The cache is reset by poking the module global directly, mirroring how
    ``_clear_config_caches`` resets the config caches.
    """
    from zoneinfo import ZoneInfo

    from sase.core import time as core_time

    core_time._cached_timezone = ZoneInfo("America/New_York")
    yield
    core_time._cached_timezone = None


@pytest.fixture
def tz_divergence() -> Iterator[None]:
    """Force configured tz (``America/New_York``) ≠ system tz (``UTC``).

    Reproduces the production bug class where the host's system timezone differs
    from the configured ``timezone``: bare ``datetime.now()`` / ``.astimezone()``
    / ``datetime.fromtimestamp()`` observe UTC while :func:`get_timezone` /
    :func:`local_now` observe Eastern. The system tz is restored on teardown.

    Uses a private :class:`pytest.MonkeyPatch` for ``TZ`` so teardown cannot
    revert other fixtures' patches on the shared ``monkeypatch`` fixture.
    """
    import time as _time
    from zoneinfo import ZoneInfo

    from sase.core import time as core_time

    scoped = pytest.MonkeyPatch()
    scoped.setenv("TZ", "UTC")
    _time.tzset()
    core_time._cached_timezone = ZoneInfo("America/New_York")
    try:
        yield
    finally:
        scoped.undo()
        _time.tzset()
        core_time._cached_timezone = ZoneInfo("America/New_York")
