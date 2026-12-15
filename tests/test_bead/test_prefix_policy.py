"""Tests for bead issue-prefix derivation policy."""

from __future__ import annotations

from pathlib import Path
import subprocess

import pytest

from sase.bead import prefix_policy
from sase.bead.config import load_config, save_config


@pytest.mark.parametrize(
    ("prefix", "expected"),
    [
        ("bob-cli", True),
        ("beads", True),
        ("", False),
        ("bob cli", False),
        ("bob.cli", False),
        ("bob/cli", False),
        ("bob\\cli", False),
        ("bob--cli", False),
        ("bob-cli-", False),
    ],
)
def test_is_safe_bead_prefix(prefix: str, expected: bool) -> None:
    assert prefix_policy._is_safe_bead_prefix(prefix) is expected


def test_stale_key_prefix_report_flags_leaked_key(tmp_path, monkeypatch) -> None:
    beads_dir = tmp_path / "sdd" / "beads"
    beads_dir.mkdir(parents=True)
    save_config(
        beads_dir,
        {"issue_prefix": "gh_bobs-org__bob-cli", "next_counter": 1, "owner": ""},
    )
    monkeypatch.setattr(
        "sase.bead.prefix_policy.infer_project_name_from_cwd",
        lambda *_args, **_kwargs: "gh_bobs-org__bob-cli",
    )
    monkeypatch.setattr(
        "sase.project_display_names.project_display_name_for",
        lambda _key, *_args, **_kwargs: "bob-cli",
    )
    assert prefix_policy.stale_key_prefix_report(beads_dir) == (
        "gh_bobs-org__bob-cli",
        "bob-cli",
    )


def test_repair_stale_key_prefix_rewrites_prefix_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    beads_dir = tmp_path / "sdd" / "beads"
    beads_dir.mkdir(parents=True)
    save_config(
        beads_dir,
        {
            "issue_prefix": "gh_bobs-org__bob-cli",
            "next_counter": 6,
            "owner": "owner@example.com",
        },
    )
    monkeypatch.setattr(
        "sase.bead.prefix_policy.infer_project_name_from_cwd",
        lambda *_args, **_kwargs: "gh_bobs-org__bob-cli",
    )
    monkeypatch.setattr(
        "sase.project_display_names.project_display_name_for",
        lambda _key, *_args, **_kwargs: "bob-cli",
    )

    assert prefix_policy.repair_stale_key_prefix(beads_dir) == (
        "gh_bobs-org__bob-cli",
        "bob-cli",
    )

    assert load_config(beads_dir) == {
        "issue_prefix": "bob-cli",
        "next_counter": 6,
        "owner": "owner@example.com",
    }


def test_stale_key_prefix_report_ignores_deliberately_custom_prefix(
    tmp_path, monkeypatch
) -> None:
    beads_dir = tmp_path / "sdd" / "beads"
    beads_dir.mkdir(parents=True)
    save_config(beads_dir, {"issue_prefix": "beads", "next_counter": 1, "owner": ""})
    monkeypatch.setattr(
        "sase.bead.prefix_policy.infer_project_name_from_cwd",
        lambda *_args, **_kwargs: "gh_bobs-org__bob-cli",
    )
    monkeypatch.setattr(
        "sase.project_display_names.project_display_name_for",
        lambda _key, *_args, **_kwargs: "bob-cli",
    )
    assert prefix_policy.stale_key_prefix_report(beads_dir) is None


@pytest.mark.parametrize("prefix", ["beads", "bob-cli"])
def test_repair_stale_key_prefix_noops_for_non_leaked_prefixes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    prefix: str,
) -> None:
    beads_dir = tmp_path / "sdd" / "beads"
    beads_dir.mkdir(parents=True)
    save_config(
        beads_dir,
        {"issue_prefix": prefix, "next_counter": 6, "owner": "owner@example.com"},
    )
    before = (beads_dir / "config.json").read_bytes()
    monkeypatch.setattr(
        "sase.bead.prefix_policy.infer_project_name_from_cwd",
        lambda *_args, **_kwargs: "gh_bobs-org__bob-cli",
    )
    monkeypatch.setattr(
        "sase.project_display_names.project_display_name_for",
        lambda _key, *_args, **_kwargs: "bob-cli",
    )

    assert prefix_policy.repair_stale_key_prefix(beads_dir) is None
    assert (beads_dir / "config.json").read_bytes() == before


def test_stale_key_prefix_report_none_when_label_matches_key(
    tmp_path, monkeypatch
) -> None:
    beads_dir = tmp_path / "sdd" / "beads"
    beads_dir.mkdir(parents=True)
    save_config(beads_dir, {"issue_prefix": "sase", "next_counter": 1, "owner": ""})
    monkeypatch.setattr(
        "sase.bead.prefix_policy.infer_project_name_from_cwd",
        lambda *_args, **_kwargs: "sase",
    )
    monkeypatch.setattr(
        "sase.project_display_names.project_display_name_for",
        lambda key, *_args, **_kwargs: key,
    )
    assert prefix_policy.stale_key_prefix_report(beads_dir) is None


def test_stale_key_prefix_report_none_for_unsafe_label(tmp_path, monkeypatch) -> None:
    beads_dir = tmp_path / "sdd" / "beads"
    beads_dir.mkdir(parents=True)
    save_config(
        beads_dir,
        {"issue_prefix": "gh_bobs-org__bob-cli", "next_counter": 1, "owner": ""},
    )
    monkeypatch.setattr(
        "sase.bead.prefix_policy.infer_project_name_from_cwd",
        lambda *_args, **_kwargs: "gh_bobs-org__bob-cli",
    )
    monkeypatch.setattr(
        "sase.project_display_names.project_display_name_for",
        lambda _key, *_args, **_kwargs: "bob cli",
    )
    assert prefix_policy.stale_key_prefix_report(beads_dir) is None


def test_stale_key_prefix_report_none_without_inferred_project(
    tmp_path, monkeypatch
) -> None:
    beads_dir = tmp_path / "sdd" / "beads"
    beads_dir.mkdir(parents=True)
    save_config(
        beads_dir,
        {"issue_prefix": "gh_bobs-org__bob-cli", "next_counter": 1, "owner": ""},
    )
    monkeypatch.setattr(
        "sase.bead.prefix_policy.infer_project_name_from_cwd",
        lambda *_args, **_kwargs: None,
    )
    assert prefix_policy.stale_key_prefix_report(beads_dir) is None


def test_repair_stale_key_prefix_noops_without_inferred_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    beads_dir = tmp_path / "sdd" / "beads"
    beads_dir.mkdir(parents=True)
    save_config(
        beads_dir,
        {"issue_prefix": "gh_bobs-org__bob-cli", "next_counter": 6, "owner": ""},
    )
    before = (beads_dir / "config.json").read_bytes()
    monkeypatch.setattr(
        "sase.bead.prefix_policy.infer_project_name_from_cwd",
        lambda *_args, **_kwargs: None,
    )

    assert prefix_policy.repair_stale_key_prefix(beads_dir) is None
    assert (beads_dir / "config.json").read_bytes() == before


def _stub_inference(
    monkeypatch: pytest.MonkeyPatch,
    *,
    cwd_key: str | None,
    store_keys: dict[Path, str],
) -> list[str | None]:
    """Stub cwd and path inference; return the recorded call arguments."""
    calls: list[str | None] = []

    def _infer(cwd: str | None = None, *_args: object, **_kwargs: object) -> str | None:
        calls.append(cwd)
        if cwd is None:
            return cwd_key
        return store_keys.get(Path(cwd))

    monkeypatch.setattr("sase.bead.prefix_policy.infer_project_name_from_cwd", _infer)
    monkeypatch.setattr(
        "sase.project_display_names.project_display_name_for",
        lambda key, *_args, **_kwargs: {
            "gh_bbugyi200__dev": "dev",
            "gh_bobs-org__bob-cli": "bob-cli",
        }.get(key, key),
    )
    return calls


def test_default_prefix_uses_store_project_when_cwd_names_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "beads"
    store.mkdir()
    calls = _stub_inference(
        monkeypatch, cwd_key=None, store_keys={store: "gh_bbugyi200__dev"}
    )

    assert prefix_policy.default_issue_prefix(store) == "dev"
    assert calls == [None, str(store)]


def test_default_prefix_prefers_cwd_project_over_store_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "beads"
    store.mkdir()
    calls = _stub_inference(
        monkeypatch,
        cwd_key="gh_bobs-org__bob-cli",
        store_keys={store: "gh_bbugyi200__dev"},
    )

    assert prefix_policy.default_issue_prefix(store) == "bob-cli"
    assert calls == [None]


def test_default_prefix_skips_unsafe_sidecar_remote_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "dev-store"
    store.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=store, check=True)
    subprocess.run(
        ["git", "remote", "add", "origin", "git@github.com:bbugyi200/x--beads.git"],
        cwd=store,
        check=True,
    )
    _stub_inference(monkeypatch, cwd_key=None, store_keys={})

    assert prefix_policy.default_issue_prefix(store) == "dev-store"


def test_default_prefix_keeps_safe_remote_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "dev-store"
    store.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=store, check=True)
    subprocess.run(
        ["git", "remote", "add", "origin", "https://github.com/bbugyi200/yserve.git"],
        cwd=store,
        check=True,
    )
    _stub_inference(monkeypatch, cwd_key=None, store_keys={})

    assert prefix_policy.default_issue_prefix(store) == "yserve"


def test_stale_key_prefix_report_uses_store_project_without_cwd_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    beads_dir = tmp_path / "beads"
    beads_dir.mkdir()
    save_config(
        beads_dir,
        {"issue_prefix": "gh_bobs-org__bob-cli", "next_counter": 1, "owner": ""},
    )
    _stub_inference(
        monkeypatch, cwd_key=None, store_keys={beads_dir: "gh_bobs-org__bob-cli"}
    )

    assert prefix_policy.stale_key_prefix_report(beads_dir) == (
        "gh_bobs-org__bob-cli",
        "bob-cli",
    )
