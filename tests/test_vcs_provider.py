"""Tests for the vcs_provider package."""

import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pluggy
import pytest
from sase.plugins import entry_point_snapshot as snapshot_mod
from sase.plugins.entry_point_snapshot import record_entry_point_snapshot
from sase.vcs_provider import (
    VCSOperationError,
    VCSProvider,
    VCSProviderNotFoundError,
    get_vcs_provider,
)
from sase.vcs_provider._hookspec import hookimpl
from sase.vcs_provider._plugin_manager import VCSPluginManager
from sase.vcs_provider._registry import (
    _classify_by_url,
    _resolve_vcs_name,
    detect_vcs_family,
)
from sase.vcs_provider.config import get_workspace_root

# === Tests for CommandOutput ===


# === Tests for errors ===


def test_vcs_operation_error() -> None:
    """Test VCSOperationError stores operation and message."""
    err = VCSOperationError("checkout", "branch not found")
    assert err.operation == "checkout"
    assert err.message == "branch not found"
    assert "checkout" in str(err)
    assert "branch not found" in str(err)


# === Tests for registry / auto-detect ===


def test_get_vcs_provider_not_found() -> None:
    """Test get_vcs_provider raises when no VCS detected."""
    with tempfile.TemporaryDirectory() as tmpdir:
        with pytest.raises(VCSProviderNotFoundError) as exc_info:
            get_vcs_provider(tmpdir)
        assert tmpdir in str(exc_info.value)


# === Tests for Google-internal method defaults ===


def test_vcs_provider_google_methods_raise() -> None:
    """Test that Google-internal methods raise NotImplementedError by default."""
    provider = _MinimalProvider()

    methods_to_test = [
        lambda: provider.sync_workspace("/cwd"),
        lambda: provider.reword("desc", "/cwd"),
        lambda: provider.reword_add_tag("tag", "val", "/cwd"),
        lambda: provider.get_description("rev", "/cwd"),
        lambda: provider.get_branch_name("/cwd"),
        lambda: provider.get_pr_number("/cwd"),
        lambda: provider.get_workspace_name("/cwd"),
        lambda: provider.has_local_changes("/cwd"),
        lambda: provider.get_bug_number("/cwd"),
        lambda: provider.mail("rev", "/cwd"),
        lambda: provider.fix("/cwd"),
        lambda: provider.upload("/cwd"),
        lambda: provider.find_reviewers("123", "/cwd"),
        lambda: provider.rewind(["/path"], "/cwd"),
        lambda: provider.get_change_url("/cwd"),
    ]

    for method in methods_to_test:
        with pytest.raises(NotImplementedError):
            method()


# === Tests for prepare_description_for_reword ===


def test_default_prepare_description_for_reword_passthrough() -> None:
    """Test that the base default returns description unchanged."""
    provider = _MinimalProvider()
    assert provider.prepare_description_for_reword("hello\nworld") == "hello\nworld"


class _MinimalProvider(VCSProvider):
    """Minimal concrete provider for testing defaults."""

    def checkout(self, revision: str, cwd: str) -> tuple[bool, str | None]:
        return (True, None)

    def diff(self, cwd: str) -> tuple[bool, str | None]:
        return (True, None)

    def diff_revision(self, revision: str, cwd: str) -> tuple[bool, str | None]:
        return (True, None)

    def apply_patch(self, patch_path: str, cwd: str) -> tuple[bool, str | None]:
        return (True, None)

    def apply_patches(
        self, patch_paths: list[str], cwd: str
    ) -> tuple[bool, str | None]:
        return (True, None)

    def add_remove(self, cwd: str) -> tuple[bool, str | None]:
        return (True, None)

    def clean_workspace(self, cwd: str) -> tuple[bool, str | None]:
        return (True, None)

    def commit(self, name: str, logfile: str, cwd: str) -> tuple[bool, str | None]:
        return (True, None)

    def amend(
        self, note: str, cwd: str, *, no_upload: bool = False
    ) -> tuple[bool, str | None]:
        return (True, None)

    def rename_branch(self, new_name: str, cwd: str) -> tuple[bool, str | None]:
        return (True, None)

    def rebase(
        self, branch_name: str, new_parent: str, cwd: str
    ) -> tuple[bool, str | None]:
        return (True, None)

    def archive(self, revision: str, cwd: str) -> tuple[bool, str | None]:
        return (True, None)

    def prune(self, revision: str, cwd: str) -> tuple[bool, str | None]:
        return (True, None)

    def stash_and_clean(
        self, diff_name: str, cwd: str, *, timeout: int = 300
    ) -> tuple[bool, str | None]:
        return (True, None)


# === Tests for _resolve_vcs_name ===


def test_resolve_vcs_name_env_var_override() -> None:
    """Env var SASE_VCS_PROVIDER=hg overrides auto-detection."""
    with tempfile.TemporaryDirectory() as tmpdir:
        os.makedirs(os.path.join(tmpdir, ".git"))
        with patch.dict(os.environ, {"SASE_VCS_PROVIDER": "hg"}):
            assert _resolve_vcs_name(tmpdir) == "hg"


def test_resolve_vcs_name_env_var_auto() -> None:
    """SASE_VCS_PROVIDER=auto bypasses config and auto-detects."""
    with tempfile.TemporaryDirectory() as tmpdir:
        os.makedirs(os.path.join(tmpdir, ".git"))
        with patch.dict(os.environ, {"SASE_VCS_PROVIDER": "auto"}):
            with patch(
                "sase.vcs_provider._registry.get_vcs_provider_config",
                return_value={"provider": "hg"},
            ):
                with patch(
                    "sase.vcs_provider._registry._classify_git_repo",
                    return_value="github",
                ):
                    assert _resolve_vcs_name(tmpdir) == "github"


def test_resolve_vcs_name_config_override() -> None:
    """Config provider: hg overrides auto-detection."""
    with tempfile.TemporaryDirectory() as tmpdir:
        os.makedirs(os.path.join(tmpdir, ".git"))
        with patch.dict(os.environ, {}, clear=False):
            # Ensure env var is not set
            os.environ.pop("SASE_VCS_PROVIDER", None)
            with patch(
                "sase.vcs_provider._registry.get_vcs_provider_config",
                return_value={"provider": "hg"},
            ):
                assert _resolve_vcs_name(tmpdir) == "hg"


# === Tests for get_vcs_provider_config ===


# === Tests for get_workspace_root ===


def test_get_workspace_root_env_var() -> None:
    """Env var SASE_WORKSPACE_ROOT takes priority over config."""
    with patch.dict(os.environ, {"SASE_WORKSPACE_ROOT": "/tmp/ws"}):
        with patch(
            "sase.vcs_provider.config.get_vcs_provider_config",
            return_value={"workspace_root": "/other/path"},
        ):
            assert get_workspace_root() == "/tmp/ws"


def test_get_workspace_root_none() -> None:
    """Returns None when neither env var nor config is set."""
    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop("SASE_WORKSPACE_ROOT", None)
        with patch(
            "sase.vcs_provider.config.get_vcs_provider_config",
            return_value={},
        ):
            assert get_workspace_root() is None


# === Tests for detect_vcs 3-value system ===


# === Tests for detect_vcs_family ===


def test_detect_vcs_family_bare_git_to_git() -> None:
    """detect_vcs_family collapses 'bare_git' to 'git'."""
    with tempfile.TemporaryDirectory() as tmpdir:
        os.makedirs(os.path.join(tmpdir, ".git"))
        with patch(
            "sase.vcs_provider._registry._classify_git_repo",
            return_value="bare_git",
        ):
            assert detect_vcs_family(tmpdir) == "git"


def test_detect_vcs_family_hg() -> None:
    """detect_vcs_family returns 'hg' unchanged."""
    with tempfile.TemporaryDirectory() as tmpdir:
        os.makedirs(os.path.join(tmpdir, ".hg"))

        # Mock _build_classification_pm to include a plugin that detects .hg/
        def _mock_build_pm() -> pluggy.PluginManager:
            from sase.vcs_provider._hookspec import VCSHookSpec, hookimpl

            class _HgDetector:
                @hookimpl
                def vcs_detect_repo_type(self, directory: str) -> str | None:
                    if os.path.isdir(os.path.join(directory, ".hg")):
                        return "hg"
                    return None

            pm = pluggy.PluginManager("sase_vcs")
            pm.add_hookspecs(VCSHookSpec)
            pm.register(_HgDetector())
            return pm

        with patch(
            "sase.vcs_provider._registry._build_classification_pm",
            side_effect=_mock_build_pm,
        ):
            assert detect_vcs_family(tmpdir) == "hg"


# === Tests for _resolve_vcs_name with legacy 'git' override ===


def test_resolve_vcs_name_env_git_reclassifies() -> None:
    """SASE_VCS_PROVIDER=git re-classifies via _classify_git_repo."""
    with tempfile.TemporaryDirectory() as tmpdir:
        with patch.dict(os.environ, {"SASE_VCS_PROVIDER": "git"}):
            with patch(
                "sase.vcs_provider._registry._classify_git_repo",
                return_value="bare_git",
            ):
                assert _resolve_vcs_name(tmpdir) == "bare_git"


def test_resolve_vcs_name_config_git_reclassifies() -> None:
    """Config provider: git re-classifies via _classify_git_repo."""
    with tempfile.TemporaryDirectory() as tmpdir:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SASE_VCS_PROVIDER", None)
            with patch(
                "sase.vcs_provider._registry.get_vcs_provider_config",
                return_value={"provider": "git"},
            ):
                with patch(
                    "sase.vcs_provider._registry._classify_git_repo",
                    return_value="github",
                ):
                    assert _resolve_vcs_name(tmpdir) == "github"


# === Tests for _classify_by_url hosted URL fallback ===


@pytest.mark.parametrize(
    "url",
    [
        "git@github.com:sase-org/sase.git",
        "https://github.com/sase-org/sase.git",
        "ssh://git@github.com/sase-org/sase.git",
        "http://example.com/repo.git",
    ],
)
def test_classify_by_url_hosted_falls_back_to_bare_git(url: str) -> None:
    """Hosted remote URLs fall back to bare_git when no plugin claimed the repo."""
    with tempfile.TemporaryDirectory() as tmpdir:
        with patch("subprocess.run") as mock_run:
            mock_run.return_value.returncode = 0
            mock_run.return_value.stdout = url
            assert _classify_by_url(tmpdir) == "bare_git"


def test_classify_by_url_local_path_returns_bare_git() -> None:
    """Local filesystem remote paths still return bare_git."""
    with tempfile.TemporaryDirectory() as tmpdir:
        with patch("subprocess.run") as mock_run:
            mock_run.return_value.returncode = 0
            mock_run.return_value.stdout = "/home/user/repos/myrepo.git"
            assert _classify_by_url(tmpdir) == "bare_git"


def test_classify_by_url_no_origin_raises() -> None:
    """Missing origin remote still raises VCSProviderNotFoundError."""
    with tempfile.TemporaryDirectory() as tmpdir:
        with patch("subprocess.run") as mock_run:
            mock_run.return_value.returncode = 1
            mock_run.return_value.stdout = ""
            with pytest.raises(VCSProviderNotFoundError):
                _classify_by_url(tmpdir)


def test_classify_by_url_empty_url_raises() -> None:
    """Empty origin URL raises VCSProviderNotFoundError."""
    with tempfile.TemporaryDirectory() as tmpdir:
        with patch("subprocess.run") as mock_run:
            mock_run.return_value.returncode = 0
            mock_run.return_value.stdout = ""
            with pytest.raises(VCSProviderNotFoundError):
                _classify_by_url(tmpdir)


# === Snapshot fallback when live sase_vcs discovery is empty ===


class _FakeBareGitPlugin:
    @hookimpl
    def vcs_classify_repo(self, git_dir: str) -> str | None:
        del git_dir
        return None


class _FakeGithubPlugin:
    @hookimpl
    def vcs_classify_repo(self, git_dir: str) -> str | None:
        del git_dir
        return "github"


class _FakeVcsEntryPoint:
    def __init__(self, name: str, plugin_class: type) -> None:
        self.name = name
        self.value = f"tests:{name}"
        self.module = "tests"
        self._plugin_class = plugin_class

    def load(self) -> type:
        return self._plugin_class


def _git_repo_with_origin(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=path, check=True)
    subprocess.run(
        ["git", "remote", "add", "origin", "git@github.com:sase-org/sase.git"],
        cwd=path,
        check=True,
    )
    return path


def _empty_sase_vcs(*, group: str | None = None, **_kwargs: Any) -> list[Any]:
    del group
    return []


def test_get_vcs_provider_uses_boot_snapshot_when_live_discovery_is_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    snapshot_mod._SNAPSHOTS.clear()
    snapshot_mod._WARNED_GROUPS.clear()
    monkeypatch.delenv("SASE_VCS_PROVIDER", raising=False)
    repo = _git_repo_with_origin(tmp_path / "repo")

    def boot_entry_points(*, group: str | None = None, **_kwargs: Any) -> list[Any]:
        if group != "sase_vcs":
            return []
        return [
            _FakeVcsEntryPoint("bare_git", _FakeBareGitPlugin),
            _FakeVcsEntryPoint("github", _FakeGithubPlugin),
        ]

    monkeypatch.setattr(
        snapshot_mod.importlib.metadata, "entry_points", boot_entry_points
    )
    assert record_entry_point_snapshot("sase_vcs") == 2
    monkeypatch.setattr(
        snapshot_mod.importlib.metadata, "entry_points", _empty_sase_vcs
    )

    provider = get_vcs_provider(str(repo))
    assert isinstance(provider, VCSPluginManager)
    plugins = list(provider._pm.get_plugins())
    assert len(plugins) == 1
    assert isinstance(plugins[0], _FakeGithubPlugin)


def test_get_vcs_provider_without_snapshot_still_reports_missing_plugin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    snapshot_mod._SNAPSHOTS.clear()
    snapshot_mod._WARNED_GROUPS.clear()
    monkeypatch.delenv("SASE_VCS_PROVIDER", raising=False)
    repo = _git_repo_with_origin(tmp_path / "repo")
    monkeypatch.setattr(
        snapshot_mod.importlib.metadata, "entry_points", _empty_sase_vcs
    )

    with pytest.raises(VCSProviderNotFoundError) as exc_info:
        get_vcs_provider(str(repo))
    assert (
        "No VCS plugin found for 'bare_git'. "
        "Install the plugin package that provides a 'bare_git' "
        "entry point in the 'sase_vcs' group."
    ) in str(exc_info.value)
