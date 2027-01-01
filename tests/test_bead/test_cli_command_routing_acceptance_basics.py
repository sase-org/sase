"""Inventory and basic public dispatch routing acceptance coverage."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.bead.model import IssueType, Status
from tests.test_bead._cli_command_routing_acceptance_helpers import (
    assert_missing,
    assert_notes_contain,
    assert_plus_ones,
    assert_status,
    registered_bead_subcommands,
    route_only_enabled_owner,
    run_bead_entry,
    seed_closed_issue,
    seed_issue,
)
from sase.bead.model import Issue
from collections.abc import Callable

ROUTED_EXISTING_ID_COMMANDS = frozenset(
    {
        "+1",
        "apply-status",
        "approved-launch",
        "attach",
        "attachment",
        "close",
        "contribute",
        "create",
        "dep",
        "epic-symbols",
        "history",
        "note",
        "open",
        "pages",
        "read",
        "ref",
        "return",
        "rm",
        "show",
        "snooze",
        "update",
        "work",
    }
)
NON_EXISTING_ID_COMMANDS = frozenset(
    {
        "blocked",
        "doctor",
        "export",
        "init",
        "list",
        "onboard",
        "ready",
        "resolve-conflicts",
        "search",
        "stats",
        "sync",
        "sync-external",
        "task-type",
        "touched",
        "zombies",
    }
)


def test_bead_subcommand_inventory_is_classified_for_routing_acceptance() -> None:
    """Fail loudly when a new bead surface needs routing classification."""
    assert registered_bead_subcommands() == (
        ROUTED_EXISTING_ID_COMMANDS | NON_EXISTING_ID_COMMANDS
    )


def test_show_foreign_full_id_from_outside_does_not_initialize_caller_store(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    owner = tmp_path / "owner"
    caller = tmp_path / "outside"
    caller.mkdir()
    issue = seed_issue(owner, "Foreign show", IssueType.TASK)
    route_only_enabled_owner(monkeypatch, owner, issue.id)
    monkeypatch.chdir(caller)

    code, out, err = run_bead_entry(
        ["show", issue.id, "--format", "compact", "--pager", "never", "--no-links"],
        monkeypatch=monkeypatch,
        capsys=capsys,
    )

    assert code == 0
    assert err == ""
    assert "Foreign show" in out
    assert not (caller / "sdd" / "beads").exists()


def test_show_strict_project_resolves_shorthand_without_local_store(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    owner = tmp_path / "owner"
    caller = tmp_path / "outside"
    caller.mkdir()
    issue = seed_issue(owner, "Pinned show", IssueType.TASK)
    route_only_enabled_owner(monkeypatch, owner, issue.id)
    monkeypatch.chdir(caller)

    code, out, err = run_bead_entry(
        [
            "show",
            issue.id.rsplit("-", maxsplit=1)[-1],
            "--project",
            "owner",
            "--format",
            "compact",
            "--pager",
            "never",
            "--no-links",
        ],
        monkeypatch=monkeypatch,
        capsys=capsys,
    )

    assert code == 0
    assert err == ""
    assert "Pinned show" in out
    assert not (caller / "sdd" / "beads").exists()
