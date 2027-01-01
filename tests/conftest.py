"""Pytest configuration for sase tests."""

from collections.abc import Iterator
import os
import sys
from pathlib import Path
from typing import Any

import pytest
from sase.plugins import entry_point_snapshot as _entry_point_snapshot
from sase.project_tags.catalog import _clear_project_tag_catalog_cache
from tests._checkout_leak_guard import (
    finish_checkout_leak_guard,
    report_checkout_leak_guard,
    start_checkout_leak_guard,
)
from tests._conftest_environment import (
    _clear_agent_env_vars,
    _clear_console_color_override_env_vars,
    _forbid_bare_git_sdd_init_in_repo_checkout,
    _forbid_init_git_sync_in_repo_checkout,
    _isolate_sase_home,
    _isolate_service_host_registry,
    _pin_terminal_environment,
    _publish_pytest_sandbox,
    _restore_workflow_metadata_derived_caches,
    _restore_working_directory,
    _sandbox_session_home,
    _use_placeholder_directory_map_assets,
    allow_axe_lifecycle_in_tests,
    real_directory_map_assets,
    redirect_sase_home,
)
from tests._conftest_runtime import (
    _clear_config_caches,
    _confine_agent_termination_to_test_children,
    _default_test_llm_cli,
    _freeze_model_alias_defaults,
    _isolate_default_llm_effort,
    _isolate_git_remote_probe,
    _isolate_plugin_config,
    _isolate_runner_limit_override,
    _mock_system_clipboard,
    _pin_configured_timezone,
    _test_llm_bin,
    real_model_alias_defaults,
    real_plugin_config,
    tz_divergence,
)
from tests._conftest_shared import (
    _PatchFactory,
    gate_home,
    make_changespec,  # legacy compatibility fixture alias
    make_patch,
    project_display_case,
)
from tests._plugin_commands_fake import fake_plugin_commands
from tests._sase_global_state_isolation import (
    restore_sase_environment,
    snapshot_sase_environment,
)
from tests._suite_gate import (
    configure_suite_gate,
    record_lease_progress,
    unconfigure_suite_gate,
)
from tests._tmp_leak_guard import (
    check_tmp_env_leak_guard,
    finish_tmp_leak_guard,
    report_tmp_leak_guard,
    start_tmp_env_leak_guard,
    start_tmp_leak_guard,
)

# ``pytester`` is used by ordering-regression tests that run a handful of real
# node IDs through a nested pytest subprocess. The imports above expose the
# split fixture modules to pytest while preserving existing direct imports
# from ``tests.conftest``.
pytest_plugins = [
    "pytester",
    "tests._config_reader_probe",
    "tests._visual_capture_plugin",
]

_REPO_ROOT = Path(__file__).resolve().parents[1]
_HYPOTHESIS_LOCAL_CONSTANTS_ORIGINAL: object | None = None
_TEST_GIT_AUTHOR_NAME = "SASE Test"
_TEST_GIT_AUTHOR_EMAIL = "sase-test@example.invalid"

_PLAN_CHAIN_GOLDEN_TEST_FILES = frozenset(
    Path(path)
    for path in (
        "tests/test_plan_rejection_response.py",
        "tests/test_tui_plan_approval_archive.py",
        "tests/test_tui_plan_epic_approval.py",
        "tests/test_plan_approval_modal_title.py",
        "tests/test_approve_options_modal_capacity.py",
        "tests/test_approve_options_modal_state.py",
        "tests/test_approve_options_modal_wait.py",
        "tests/test_approve_options_modal_weight.py",
        "tests/test_plan_approve_cli.py",
        "tests/test_plan_approve_cli_command.py",
        "tests/test_plan_approve_cli_epic.py",
        "tests/test_plan_approve_cli_selector.py",
        "tests/main/test_parser_plan.py",
        "tests/test_plan_utils.py",
        "tests/test_axe_run_agent_exec_killed_iteration.py",
        "tests/test_axe_run_agent_exec_plan_followup_approval_effort.py",
        "tests/test_axe_run_agent_exec_plan_followup_approval_plan_refs.py",
        "tests/test_axe_run_agent_exec_plan_followup_approvals.py",
        "tests/test_axe_run_agent_exec_plan_followup_coder_prompt.py",
        "tests/test_axe_run_agent_exec_plan_followup_model_selection.py",
        "tests/test_axe_run_agent_exec_plan_epic_refs.py",
        "tests/test_axe_run_agent_exec_plan_chat_paths.py",
        "tests/test_epic_approval.py",
        "tests/test_followup_prompt_helpers.py",
        "tests/test_axe_run_agent_exec_plan_followup_questions.py",
        "tests/plan_chain_golden/test_marker_and_loop_golden.py",
        "tests/plan_chain_golden/test_plan_approval_response_golden.py",
    )
)


@pytest.hookimpl(hookwrapper=True, trylast=True)
def pytest_runtest_protocol(
    item: pytest.Item, nextitem: pytest.Item | None
) -> Iterator[None]:
    """Restore ambient env state before detector after-snapshots run."""
    environment = snapshot_sase_environment()
    yield
    restore_sase_environment(environment)


def pytest_configure(config: pytest.Config) -> None:
    """Acquire host-global worker tokens for an xdist controller."""
    from tests._config_reader_probe import register_config_reader_probe
    from tests._legacy_visual_update import reject_legacy_visual_update_option

    reject_legacy_visual_update_option(config)
    configure_suite_gate(config)
    register_config_reader_probe(config)


def pytest_unconfigure(config: pytest.Config) -> None:
    """Release host-global worker tokens held by an xdist controller."""
    unconfigure_suite_gate(config)


def pytest_sessionstart(session: pytest.Session) -> None:
    """Snapshot the system temp directory before any test runs."""
    record_lease_progress("session")
    start_tmp_leak_guard(session)
    start_checkout_leak_guard(session)


def pytest_collection_finish(session: pytest.Session) -> None:
    """Note collection as suite-gate progress so a hung run is distinguishable."""
    record_lease_progress("collection")


@pytest.fixture(scope="session", autouse=True)
def _disable_detach_scope_by_default() -> Iterator[None]:
    """Keep ordinary tests from spawning real transient systemd scopes.

    These names must stay in ``_ENV_KEYS_TO_IGNORE``. The per-test env
    snapshot runs before session fixtures on the first test; restoring that
    snapshot would otherwise drop the guards and leak systemd-run wrapping
    into later tests when the suite itself runs inside a SASE-owned cgroup.
    """
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setenv("SASE_DETACH_SCOPE_DISABLE", "1")
    monkeypatch.setenv("SASE_AXE_DISABLE_SYSTEMD_SCOPE", "1")
    try:
        yield
    finally:
        monkeypatch.undo()


@pytest.fixture(scope="session", autouse=True)
def _disable_plugin_commands_by_default() -> Iterator[None]:
    """Keep tests hermetic against developer-installed command plugins.

    This name must stay in ``_ENV_KEYS_TO_IGNORE`` for the same reason as the
    detach guards above. Feature tests for plugin commands unset it
    explicitly with ``monkeypatch.delenv("SASE_DISABLE_PLUGIN_COMMANDS")``.
    """
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setenv("SASE_DISABLE_PLUGIN_COMMANDS", "1")
    try:
        yield
    finally:
        monkeypatch.undo()


@pytest.fixture(scope="session", autouse=True)
def _configure_test_git_identity(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[None]:
    """Give every test-created git repository a deterministic commit identity.

    Also turns off automatic maintenance: after a commit, git forks a detached
    ``git maintenance run --auto`` that creates and removes
    ``.git/objects/maintenance.lock`` in the background, which races any test
    that copies or lists a repository it just committed to.
    """
    config_path = tmp_path_factory.mktemp("git-identity") / "gitconfig"
    config_path.write_text(
        "\n".join(
            (
                "[user]",
                f"\tname = {_TEST_GIT_AUTHOR_NAME}",
                f"\temail = {_TEST_GIT_AUTHOR_EMAIL}",
                "[commit]",
                "\tgpgsign = false",
                "[maintenance]",
                "\tauto = false",
                "[gc]",
                "\tauto = 0",
                "",
            )
        ),
        encoding="utf-8",
    )

    monkeypatch = pytest.MonkeyPatch()
    for key in tuple(os.environ):
        if (
            key == "GIT_CONFIG_COUNT"
            or key.startswith("GIT_CONFIG_KEY_")
            or key.startswith("GIT_CONFIG_VALUE_")
        ):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config_path))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", str(config_path))
    monkeypatch.setenv("GIT_AUTHOR_NAME", _TEST_GIT_AUTHOR_NAME)
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", _TEST_GIT_AUTHOR_EMAIL)
    monkeypatch.setenv("GIT_COMMITTER_NAME", _TEST_GIT_AUTHOR_NAME)
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", _TEST_GIT_AUTHOR_EMAIL)
    try:
        yield
    finally:
        monkeypatch.undo()


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    """Heartbeat the worker-token grant when a test call completes."""
    if report.when == "call":
        record_lease_progress("call")


def pytest_sessionfinish(session: pytest.Session) -> None:
    """Fail the run when the suite leaked system temp-directory entries."""
    _restore_hypothesis_local_constant_prescan()
    finish_tmp_leak_guard(session)
    finish_checkout_leak_guard(session)


@pytest.fixture
def stamped_task_registry(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """Install stamped and unstamped task types for return policy tests."""

    from tests.test_bead._task_close_fixture import install_stamped_task_registry
    from sase.task_types.registry import reset_task_type_registry_cache

    cli_dir = Path(sys.executable).parent
    monkeypatch.setenv(
        "PATH",
        os.pathsep.join((str(cli_dir), os.environ.get("PATH", ""))),
    )
    registry = install_stamped_task_registry(monkeypatch)
    try:
        yield registry
    finally:
        reset_task_type_registry_cache()


def pytest_runtest_setup(item: pytest.Item) -> None:
    """Snapshot the per-test TMPDIR env-leak guard baseline before ``item`` runs."""
    start_tmp_env_leak_guard(item)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(
    item: pytest.Item, nextitem: pytest.Item | None
) -> Iterator[None]:
    """Fail ``item`` if it leaked TMPDIR/SASE_PYTEST_TMP_REDIRECTED past teardown.

    Runs as a hookwrapper so the check fires strictly after this item's own
    fixture teardown (including ``monkeypatch``'s automatic restoration) has
    completed, regardless of where this hook's fixtures would otherwise land
    relative to ``monkeypatch`` in the teardown stack.
    """
    yield
    check_tmp_env_leak_guard(item)


def pytest_terminal_summary(
    terminalreporter: pytest.TerminalReporter, config: pytest.Config
) -> None:
    """Name any leaked system temp-directory entries in the summary."""
    report_tmp_leak_guard(config, terminalreporter)
    report_checkout_leak_guard(config, terminalreporter)


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(
    config: pytest.Config,
    items: list[pytest.Item],
) -> None:
    """Attach the named plan/questions golden harness marker."""
    _disable_hypothesis_local_constant_prescan_for_collect_only(config)
    for item in items:
        path = Path(item.path)
        try:
            relpath = path.relative_to(_REPO_ROOT) if path.is_absolute() else path
        except ValueError:
            continue
        if relpath in _PLAN_CHAIN_GOLDEN_TEST_FILES:
            item.add_marker(pytest.mark.plan_chain_golden)


def _disable_hypothesis_local_constant_prescan_for_collect_only(
    config: pytest.Config,
) -> None:
    """Avoid Hypothesis' local-constant scan in collection-only diagnostics."""
    global _HYPOTHESIS_LOCAL_CONSTANTS_ORIGINAL

    if not bool(getattr(config.option, "collectonly", False)):
        return
    if "hypothesis" not in sys.modules:
        return
    if _HYPOTHESIS_LOCAL_CONSTANTS_ORIGINAL is not None:
        return
    try:
        from hypothesis.internal.conjecture import providers
    except ImportError:
        return

    _HYPOTHESIS_LOCAL_CONSTANTS_ORIGINAL = providers._get_local_constants

    def _cached_local_constants_only() -> object:
        return providers._local_constants

    providers._get_local_constants = _cached_local_constants_only


def _restore_hypothesis_local_constant_prescan() -> None:
    """Restore Hypothesis internals after a collection-only diagnostics run."""
    global _HYPOTHESIS_LOCAL_CONSTANTS_ORIGINAL

    if _HYPOTHESIS_LOCAL_CONSTANTS_ORIGINAL is None:
        return
    try:
        from hypothesis.internal.conjecture import providers
    except ImportError:
        _HYPOTHESIS_LOCAL_CONSTANTS_ORIGINAL = None
        return
    providers._get_local_constants = _HYPOTHESIS_LOCAL_CONSTANTS_ORIGINAL
    _HYPOTHESIS_LOCAL_CONSTANTS_ORIGINAL = None


@pytest.fixture(autouse=True)
def _scrub_ambient_tui_profiling_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep TUI tests independent of ambient profiling env.

    Agent shells export ``SASE_TUI_PERF=1`` and ``SASE_TUI_GC_CENSUS=1``,
    and the tmux launcher seeds ``SASE_TUI_TRACE=1`` through
    ``_PROFILING_ENV_DEFAULTS``. All three are read ambiently
    (perf probe coverage, trace spans, GC census), so a leaked value flips
    assertions that expect the probes off. Tests that need them opt in with
    ``monkeypatch.setenv``. ``SASE_TUI_PERF_PATH`` is excluded: no test
    fails with it set, and every user sets it explicitly.
    """
    for key in ("SASE_TUI_PERF", "SASE_TUI_GC_CENSUS", "SASE_TUI_TRACE"):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture(autouse=True)
def _reset_plugin_entry_point_snapshots() -> Iterator[None]:
    """Drop boot-time plugin snapshots so first-wins state cannot leak."""
    _entry_point_snapshot._SNAPSHOTS.clear()
    _entry_point_snapshot._WARNED_GROUPS.clear()
    yield
    _entry_point_snapshot._SNAPSHOTS.clear()
    _entry_point_snapshot._WARNED_GROUPS.clear()


@pytest.fixture(autouse=True)
def _reset_project_tag_catalog_cache() -> Iterator[None]:
    """Drop the process-global tag catalog snapshot after each test.

    Every full-app test warms a catalog at startup, and the empty-projects
    ``+home`` test leaves a temp-dir catalog behind. Without a reset, later
    tests in the same worker can render ``#git:home`` as ``+home`` depending
    on test order. The visual suite's monkeypatch pin restores itself on
    teardown, so this trailing clear keeps working with it.
    """
    yield
    _clear_project_tag_catalog_cache()


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--sase-update-agents-goldens",
        action="store_true",
        default=False,
        help="Update agents-sync Markdown goldens instead of asserting them.",
    )
    parser.addoption(
        "--sase-update-visual-snapshots",
        action="store_true",
        default=False,
        help=(
            "Retired: use `just fix-tui-screenshots` instead of writing "
            "goldens from pytest."
        ),
    )
    parser.addoption(
        "--sase-visual-artifact-dir",
        default=".pytest_cache/sase-visual",
        help="Directory for ACE visual snapshot failure artifacts.",
    )
