"""Filesystem and environment isolation fixtures shared by the test suite."""

from collections.abc import Iterator
import itertools
import os
import tempfile
import warnings
from pathlib import Path

import pytest
from sase.directory_map_assets import DIRECTORY_MAP_ASSET_OVERRIDE_ENV
from sase.env_contracts import (
    SASE_BEAD_EVENT_ORIGIN_ENV,
    SASE_LAUNCH_SUBMITTED_AT_ENV,
    WORKSPACE_PIN_ENV_VARS,
)
from sase.service.host_registry import SERVICE_HOST_REGISTRY_DIR_ENV


_REPO_ROOT = Path(__file__).resolve().parents[1]
_REAL_HOST_SASE_CONFIG_DIR = Path.home() / ".config" / "sase"
_REAL_HOST_CHEZMOI_DIR = Path.home() / ".local" / "share" / "chezmoi"
_DIRECTORY_MAP_PLACEHOLDER = (
    _REPO_ROOT / "tests" / "fixtures" / "directory-map-placeholder.bin"
)
_PYTEST_SANDBOX_DIR_ENV_VAR = "SASE_PYTEST_SANDBOX_DIR"
SASE_MODEL_ALIAS_OVERRIDES_ENV = "SASE_MODEL_ALIAS_OVERRIDES"
_CONSOLE_COLOR_OVERRIDE_ENV_VARS = (
    "CLICOLOR",
    "CLICOLOR_FORCE",
    "FORCE_COLOR",
    "NO_COLOR",
)
_DEFAULT_TEST_TERM = "xterm-256color"


def _pin_ambient_terminal_environment() -> None:
    """Give rendering tests a capable terminal before modules construct consoles.

    Agent and ToolRun shells export ``TERM=dumb`` (and sometimes ``NO_COLOR``).
    Rich then disables color and interactivity at import time, so contract
    tests that assume a capable terminal fail in those shells while CI stays
    green.
    """
    os.environ["TERM"] = _DEFAULT_TEST_TERM
    for key in _CONSOLE_COLOR_OVERRIDE_ENV_VARS:
        os.environ.pop(key, None)


_pin_ambient_terminal_environment()

# Variables a ToolRun stage or monitor exports so ``tools/run_silent`` records
# its stage into the enclosing run. A suite launched under either inherits them,
# and any test that then runs ``tools/run_silent`` (often with an intentionally
# failing stage) would append that stage to the real run and its monitor
# diagnostics. Tests that need them set them explicitly.
TOOL_RUN_RECORDING_ENV_VARS = (
    "SASE_TOOL_CONTINUE",
    "SASE_TOOL_PYTHON",
    "SASE_TOOL_RUN_DEMAND",
    "SASE_TOOL_RUN_EVENTS",
    "SASE_TOOL_RUN_ID",
    "SASE_MONITOR_DIAGNOSTICS_DIR",
)


def clear_ambient_tool_run_recording_env_vars() -> None:
    """Scrub enclosing-run recording variables at session start."""
    for key in TOOL_RUN_RECORDING_ENV_VARS:
        os.environ.pop(key, None)


clear_ambient_tool_run_recording_env_vars()


def _is_sase_config_layer_name(name: str) -> bool:
    return name in {"sase.yml", "sase.yaml"} or (
        name.startswith("sase_") and name.endswith((".yml", ".yaml"))
    )


def _assert_not_real_host_sase_config_layer(path: os.PathLike[str] | str) -> None:
    candidate = Path(path)
    try:
        resolved = candidate.resolve(strict=False)
        host_config_dir = _REAL_HOST_SASE_CONFIG_DIR.resolve(strict=False)
        relative = resolved.relative_to(host_config_dir)
    except (OSError, RuntimeError, ValueError):
        return

    if len(relative.parts) == 1 and _is_sase_config_layer_name(relative.name):
        raise AssertionError(
            "pytest attempted to write a real host SASE config layer instead "
            f"of an isolated sandbox path: {resolved}"
        )


@pytest.fixture(autouse=True)
def _forbid_real_host_sase_config_layer_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fail closed if a stale by-value ``CONFIG_DIR`` import targets the host."""
    original_write_text = Path.write_text
    original_write_bytes = Path.write_bytes

    def guarded_write_text(
        self: Path,
        data: str,
        encoding: str | None = None,
        errors: str | None = None,
        newline: str | None = None,
    ) -> int:
        _assert_not_real_host_sase_config_layer(self)
        return original_write_text(self, data, encoding, errors, newline)

    def guarded_write_bytes(self: Path, data: bytes) -> int:
        _assert_not_real_host_sase_config_layer(self)
        return original_write_bytes(self, data)

    monkeypatch.setattr(Path, "write_text", guarded_write_text)
    monkeypatch.setattr(Path, "write_bytes", guarded_write_bytes)


@pytest.fixture(scope="session", autouse=True)
def _pin_terminal_environment() -> Iterator[None]:
    """Keep rendering tests hermetic against the ambient terminal.

    Pins ``TERM`` to a capable value and clears color overrides unless a
    test sets them explicitly. ``TERM`` must stay in ``_ENV_KEYS_TO_IGNORE``:
    the per-test env snapshot runs before session fixtures on the first
    test, and restoring that snapshot would otherwise drop the pin and leak
    ``TERM=dumb`` into later tests.
    """
    scoped = pytest.MonkeyPatch()
    scoped.setenv("TERM", _DEFAULT_TEST_TERM)
    for key in _CONSOLE_COLOR_OVERRIDE_ENV_VARS:
        scoped.delenv(key, raising=False)
    try:
        yield
    finally:
        scoped.undo()


@pytest.fixture(scope="session", autouse=True)
def _sandbox_session_home(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[None]:
    """Undo-proof session baseline for home isolation.

    Owns a private :class:`pytest.MonkeyPatch` pointing ``HOME`` at a
    per-worker tmp directory and ``SASE_HOME`` at its ``.sase`` child.
    Session scope runs before any module-scoped fixture, so module-scoped
    ``AcePageGroup`` fixtures mount under the sandbox instead of the real
    ``~/.sase/logs``. Any stray function-level ``undo()`` falls back to this
    sandbox, never the account home. Undone at session end.

    These names must stay in ``_ENV_KEYS_TO_IGNORE``. The per-test env
    snapshot runs before session fixtures on the first test; restoring that
    snapshot would otherwise drop the sandbox and leak the account home
    into later tests.
    """
    scoped = pytest.MonkeyPatch()
    worker_home = tmp_path_factory.mktemp("session-home")
    sase_home = worker_home / ".sase"
    sase_home.mkdir(parents=True, exist_ok=True)
    scoped.setenv("HOME", str(worker_home))
    scoped.setenv("SASE_HOME", str(sase_home))
    scoped.setenv("XDG_CONFIG_HOME", str(worker_home / ".config"))
    scoped.delenv("SNIPSTOP_CONFIG", raising=False)
    try:
        yield
    finally:
        scoped.undo()


@pytest.fixture(scope="session", autouse=True)
def _publish_pytest_sandbox(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[None]:
    """Publish this worker's sandbox root for in-process and child-process checks."""
    sandbox = tmp_path_factory.getbasetemp().resolve()
    os.environ[_PYTEST_SANDBOX_DIR_ENV_VAR] = str(sandbox)
    try:
        yield
    finally:
        os.environ.pop(_PYTEST_SANDBOX_DIR_ENV_VAR, None)


@pytest.fixture(autouse=True)
def _restore_working_directory(request: pytest.FixtureRequest) -> Iterator[None]:
    """Restore the process working directory after tests that leak it."""
    start_cwd = os.getcwd()
    yield

    try:
        current_cwd = os.getcwd()
    except FileNotFoundError:
        current_cwd = "<deleted>"

    if current_cwd == start_cwd:
        return

    monkeypatch = request.node.funcargs.get("monkeypatch")
    # ``monkeypatch.chdir`` may be restored after this autouse fixture finalizes.
    if monkeypatch is not None and getattr(monkeypatch, "_cwd", None) is not None:
        return

    os.chdir(start_cwd)
    warnings.warn(
        (
            f"{request.node.nodeid} changed the process working directory "
            f"from {start_cwd!r} to {current_cwd!r}; restored it."
        ),
        RuntimeWarning,
        stacklevel=2,
    )


def redirect_sase_home(monkeypatch: pytest.MonkeyPatch, home: Path) -> Path:
    """Redirect all ``~/.sase/...`` expansions to ``home``.

    Intended for tests that touch ``~/.sase/`` state and need
    writes/reads to land inside a tmp_path without each call site
    threading module-level constants.  Patches both :meth:`Path.expanduser`
    and :func:`os.path.expanduser` because different call sites in the
    codebase use different APIs (``Path.expanduser`` only expands the
    leading ``~`` segment, so patching it at the Path level is required
    to redirect multi-segment ``~/.sase/...`` paths).

    Returns ``home`` for convenience.
    """
    home.mkdir(parents=True, exist_ok=True)
    original_path_expanduser = Path.expanduser
    original_os_expanduser = os.path.expanduser
    ambient_home_env = os.environ.get("HOME")

    if home.name == ".sase":
        monkeypatch.setenv("HOME", str(home.parent))
        monkeypatch.setenv("SASE_HOME", "~/.sase")
    else:
        monkeypatch.setenv("SASE_HOME", str(home))
    redirect_home_env = (
        os.environ.get("HOME") if home.name == ".sase" else ambient_home_env
    )

    def _current_sase_home() -> Path:
        if home.name == ".sase":
            return Path.home() / ".sase"
        return home

    def _home_env_overridden() -> bool:
        """True if a test has set HOME to a different value than at setup time."""
        return os.environ.get("HOME") != redirect_home_env

    def _fake_os(path):  # accepts str or os.PathLike
        s = os.fspath(path) if hasattr(path, "__fspath__") else path
        if (
            isinstance(s, str)
            and (s.startswith("~/.sase/") or s == "~/.sase")
            and not _home_env_overridden()
        ):
            current_home = _current_sase_home()
            if s.startswith("~/.sase/"):
                return str(current_home / s[len("~/.sase/") :])
            return str(current_home)
        return original_os_expanduser(path)

    def _fake_path(self: Path) -> Path:
        # Defer when either a test has further patched os.path.expanduser
        # or a test has redirected HOME itself.
        if os.path.expanduser is not _fake_os or _home_env_overridden():
            return original_path_expanduser(self)
        s = str(self)
        if s.startswith("~/.sase/"):
            return _current_sase_home() / s[len("~/.sase/") :]
        if s == "~/.sase":
            return _current_sase_home()
        return original_path_expanduser(self)

    monkeypatch.setattr(os.path, "expanduser", _fake_os)
    monkeypatch.setattr(Path, "expanduser", _fake_path)
    return home


@pytest.fixture(autouse=True)
def _isolate_sase_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[None]:
    """Redirect per-user SASE state/config to per-test tmpdirs.

    Uses a unique directory under this worker's temp parent (not ``tmp_path``)
    so the fake sase home lives alongside, but doesn't pollute, tests that
    iterate over their own ``tmp_path``. Creating the directory with
    ``mkdtemp`` avoids retaining a tmp_path-factory node for every test.
    Yields so ``_clear_config_caches`` can drain the refresh worker while this
    redirect is still active.
    """
    fake_home = Path(
        tempfile.mkdtemp(prefix="home-", dir=tmp_path_factory.getbasetemp())
    )
    redirect_sase_home(monkeypatch, fake_home / ".sase")
    monkeypatch.setenv("SASE_DISABLE_APPROVED_PLAN_WORKER", "1")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(fake_home / ".config"))
    monkeypatch.delenv("SNIPSTOP_CONFIG", raising=False)
    fake_config_dir = fake_home / ".config" / "sase"

    from sase.config import core as config_core
    from sase.config import targets as config_targets

    monkeypatch.setattr(config_core, "CONFIG_DIR", fake_config_dir)
    monkeypatch.setattr(config_targets, "CONFIG_DIR", fake_config_dir)
    yield


@pytest.fixture(autouse=True)
def _restore_workflow_metadata_derived_caches() -> Iterator[None]:
    """Restore VCS-tag caches derived from workspace-provider metadata.

    These globals have no invalidation link back to their source (see
    ``sase.workspace_provider.reset_workflow_metadata_caches``); this is the
    backstop for any test that mutates them directly instead of going
    through that entry point. Snapshot-and-restore, not an unconditional
    clear, so ordinary tests don't pay for a plugin-discovery cache rebuild
    every run.
    """
    from sase.history import prompt_metadata
    from sase.macro import _parsing, _parsing_vcs_refs, _parsing_vcs_tags

    def snapshot() -> tuple[object, ...]:
        return (
            _parsing._VCS_TAG_PATTERN,
            _parsing._VCS_TAG_EMBEDDED_PATTERN,
            _parsing._VCS_REPLACE_PATTERN,
            _parsing_vcs_tags._VCS_TAG_PATTERN,
            _parsing_vcs_tags._VCS_TAG_EMBEDDED_PATTERN,
            _parsing_vcs_tags._VCS_REPLACE_PATTERN,
            _parsing_vcs_refs._VCS_UNDERSCORE_NORMALIZER,
            _parsing_vcs_refs._LAUNCH_MACRO_AT_REF_RE,
        )

    before = snapshot()
    yield
    if snapshot() == before:
        return

    (
        _parsing._VCS_TAG_PATTERN,
        _parsing._VCS_TAG_EMBEDDED_PATTERN,
        _parsing._VCS_REPLACE_PATTERN,
        _parsing_vcs_tags._VCS_TAG_PATTERN,
        _parsing_vcs_tags._VCS_TAG_EMBEDDED_PATTERN,
        _parsing_vcs_tags._VCS_REPLACE_PATTERN,
        _parsing_vcs_refs._VCS_UNDERSCORE_NORMALIZER,
        _parsing_vcs_refs._LAUNCH_MACRO_AT_REF_RE,
    ) = before
    prompt_metadata.known_workflow_names.cache_clear()


@pytest.fixture(autouse=True)
def _use_placeholder_directory_map_assets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep scaffolded test homes small while preserving asset behavior."""
    monkeypatch.setenv(
        DIRECTORY_MAP_ASSET_OVERRIDE_ENV,
        str(_DIRECTORY_MAP_PLACEHOLDER),
    )


def _is_repo_checkout_workspace(workspace: object) -> Path | None:
    """Return the resolved workspace when it is the suite checkout or inside it."""
    try:
        candidate = Path(str(workspace)).expanduser().resolve(strict=False)
    except Exception:
        return None
    try:
        root = _REPO_ROOT.resolve(strict=False)
    except Exception:
        root = _REPO_ROOT
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    return candidate


@pytest.fixture(autouse=True)
def _forbid_bare_git_sdd_init_in_repo_checkout(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    """Refuse SDD init against the checkout running the suite.

    Wraps ``sase.sdd._commit_bare_git.is_local_bare_git_workspace`` (the name
    ``ensure_bare_git_sdd_initialized()`` looks up as a module global at call
    time, so this covers every caller). A hit on the suite checkout records
    the workspace, returns ``False`` so nothing is written or committed, and
    fails the test after teardown naming the workspace. All other workspaces
    delegate to the real function.
    """
    try:
        from sase.sdd import _commit_bare_git as _commit_bare_git_module
    except ImportError:
        yield
        return
    real = _commit_bare_git_module.is_local_bare_git_workspace
    hits: list[Path] = []

    def _guarded(workspace: Path) -> bool:
        matched = _is_repo_checkout_workspace(workspace)
        if matched is not None:
            hits.append(matched)
            return False
        return bool(real(workspace))

    monkeypatch.setattr(
        _commit_bare_git_module, "is_local_bare_git_workspace", _guarded
    )
    yield
    if hits:
        names = ", ".join(str(path) for path in hits)
        pytest.fail(
            "SDD init attempted on the suite checkout workspace: "
            f"{names}. Isolate the bead-store resolution for this test.",
            pytrace=False,
        )


def _is_real_host_chezmoi_dir(repo_path: object) -> Path | None:
    """Return the resolved path when it targets the real host chezmoi directory."""
    try:
        candidate = Path(str(repo_path)).expanduser().resolve(strict=False)
        host_chezmoi = _REAL_HOST_CHEZMOI_DIR.resolve(strict=False)
        candidate.relative_to(host_chezmoi)
    except (OSError, RuntimeError, ValueError):
        return None
    return candidate


@pytest.fixture(autouse=True)
def _forbid_init_git_sync_in_repo_checkout(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    """Refuse ``sase init`` git pull --rebase against the live suite checkout."""
    try:
        from sase.main import _init_git_sync as _init_git_sync_module
    except ImportError:
        yield
        return
    real = _init_git_sync_module._rebase_pull_repo
    hits: list[Path] = []

    def _guarded(
        repo_path: Path, *, command_label: str
    ) -> _init_git_sync_module._GitSyncResult:
        matched = _is_repo_checkout_workspace(repo_path) or _is_real_host_chezmoi_dir(
            repo_path
        )
        if matched is not None:
            hits.append(matched)
            return _init_git_sync_module._GitSyncResult(
                "skipped",
                git_root=matched,
                summary="blocked by suite checkout guard",
            )
        return real(repo_path, command_label=command_label)

    monkeypatch.setattr(_init_git_sync_module, "_rebase_pull_repo", _guarded)
    yield
    if hits:
        names = ", ".join(str(path) for path in hits)
        pytest.fail(
            "sase init git sync attempted on the suite checkout or host chezmoi "
            f"checkout: {names}. Call monkeypatch.chdir(tmp_path) or isolate "
            "CHEZMOI_HOME for this test.",
            pytrace=False,
        )


@pytest.fixture
def real_directory_map_assets(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise production packaged directory-map asset installation."""
    monkeypatch.delenv(DIRECTORY_MAP_ASSET_OVERRIDE_ENV, raising=False)


@pytest.fixture
def allow_axe_lifecycle_in_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    """Allow lifecycle tests to operate only against their isolated fake home."""
    monkeypatch.setenv("SASE_AXE_ALLOW_LIFECYCLE_IN_TESTS", "1")


@pytest.fixture(autouse=True)
def _clear_console_color_override_env_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep captured-output tests independent of the caller's terminal and color policy.

    Re-pins ``TERM`` each test so a nested ``monkeypatch.setenv("TERM", ...)``
    still wins, then restores the capable default. Color overrides stay
    cleared unless the test sets them explicitly.
    """
    monkeypatch.setenv("TERM", _DEFAULT_TEST_TERM)
    for key in _CONSOLE_COLOR_OVERRIDE_ENV_VARS:
        monkeypatch.delenv(key, raising=False)


_SERVICE_HOST_REGISTRY_SEQUENCE = itertools.count()


@pytest.fixture(autouse=True)
def _isolate_service_host_registry(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """Give each test a private account-wide service-host registry.

    ``sase service run`` refuses to start while another live host is
    registered, and the real registry lives under ``$XDG_RUNTIME_DIR``. A
    test host must neither see the developer's live ``sase.service`` nor
    leave an entry for a later test. The directory is created lazily.
    """
    root = tmp_path_factory.getbasetemp() / "service-host-registry"
    monkeypatch.setenv(
        SERVICE_HOST_REGISTRY_DIR_ENV,
        str(root / str(next(_SERVICE_HOST_REGISTRY_SEQUENCE))),
    )


@pytest.fixture(autouse=True)
def _clear_agent_env_vars(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Clear ambient SASE agent, launch, proc, and chop-linkage env vars per test.

    Prevents launcher state from leaking into tests and causing side effects
    like bogus COMMITS entries in real ChangeSpec files, chop registry records,
    extra linked-repo dirty checks from the live agent workspace, model alias
    overrides affecting resolution assertions, a live supervisor
    ``SASE_PROC_*`` sidecar being consumed by ordinary gate/ops/launch
    handlers, or the surrounding agent's prompt-authorship stamp skipping
    host-side ``$(cmd)`` substitution in preprocessing tests. Monitor-delivery continuation variables are also scrubbed so
    provider-invoking tests don't accidentally acknowledge the surrounding
    agent's continuation key. Both the canonical ``SASE_LINKED_REPO*`` vars and
    the deprecated ``SASE_SIBLING_REPO*`` aliases are scrubbed so finalizer tests
    don't inherit the developer's real linked repositories (e.g. a dirty chezmoi
    checkout) from the surrounding agent. The host finalizer marker is cleared
    too; tests that exercise that protection set it explicitly.
    """
    keys_to_clear = {
        key
        for key in os.environ
        if (
            key.startswith("SASE_AGENT_")
            or key.startswith("SASE_LINKED_REPO_")
            or key.startswith("SASE_MONITOR_DELIVERY_")
            or key.startswith("SASE_PROC_")
            or key.startswith("SASE_SIBLING_REPO_")
            or key.startswith("SASE_JOB_")
            or key
            in {
                "SASE_AGENT",
                "SASE_ARTIFACTS_DIR",
                SASE_BEAD_EVENT_ORIGIN_ENV,
                "SASE_BEAD_ID",
                "SASE_CHOP_LUMBERJACK",
                "SASE_CHOP_NAME",
                "SASE_CHOP_PROMPT_HASH",
                "SASE_CHOP_RUN_ID",
                "SASE_FEATURE_FLAGS",
                "SASE_FINALIZER_OWNED_TURN",
                "SASE_GATE_COMMAND",
                "SASE_HOME_MEMORY_DEPLOY_BYPASS",
                SASE_LAUNCH_SUBMITTED_AT_ENV,
                "SASE_LINKED_REPOS_JSON",
                "SASE_MODEL_OVERRIDE",
                SASE_MODEL_ALIAS_OVERRIDES_ENV,
                "SASE_MONITOR_CONTINUATION",
                "SASE_MONITOR_ID",
                "SASE_PROMPT_AUTHORSHIP",
                "SASE_PROMPT_ORIGIN",
                "SASE_PROMPT_SOURCE_SURFACE",
                "SASE_SIBLING_REPOS_JSON",
                "TMUX_PANE",
            }
        )
    }
    keys_to_clear.update(WORKSPACE_PIN_ENV_VARS)

    for key in keys_to_clear:
        monkeypatch.delenv(key, raising=False)

    yield

    leaked_proc_keys = [key for key in os.environ if key.startswith("SASE_PROC_")]
    for key in (
        *WORKSPACE_PIN_ENV_VARS,
        "SASE_FEATURE_FLAGS",
        SASE_MODEL_ALIAS_OVERRIDES_ENV,
        *leaked_proc_keys,
    ):
        os.environ.pop(key, None)
