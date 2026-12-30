"""Tests for qualifying the commands authored inside a project's ``AGENTS.md`` view."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.memory.agents_view import _qualify_text
from sase.memory.commands import MemoryCommands


@pytest.mark.parametrize(
    ("authored", "qualified"),
    [
        # Inline code, whole or wrapped, with every kind of selector.
        ("`sase memory read docs.md`", "`sase memory read -p bob docs.md`"),
        ("`sase memory show decisions`", "`sase memory show -p bob decisions`"),
        ("`sase memory read`", "`sase memory read -p bob`"),
        (
            'Run ``sase memory read glossary:<term> [<term> ...] -r "<why>"`` now.',
            "Run ``sase memory read -p bob glossary:<term> [<term> ...] "
            '-r "<why>"`` now.',
        ),
        (
            "> `sase memory\n> read docs.md`",
            "> `sase memory\n> read -p bob docs.md`",
        ),
        (
            "`sase memory read a.md && sase memory read b.md`",
            "`sase memory read -p bob a.md && sase memory read -p bob b.md`",
        ),
        ("`sase memory read tips:tip a.md`", "`sase memory read -p bob tips:tip a.md`"),
        # Fenced blocks and prose.
        (
            "```bash\nsase memory read a.md  # rules\nsase memory log\n"
            "sase memory show \\\n  b.md\n```\n",
            "```bash\nsase memory read -p bob a.md  # rules\nsase memory log\n"
            "sase memory show -p bob \\\n  b.md\n```\n",
        ),
        (
            "Run sase memory read docs.md before editing.",
            "Run sase memory read -p bob docs.md before editing.",
        ),
        # Already addressed, home only, or not a command at all.
        ("`sase memory read -p dev docs.md`", None),
        ("`sase memory show docs.md --project=dev`", None),
        ("`(cd /x && sase memory read docs.md)`", None),
        ('`sase memory read vault.md roster:tips -r "see docs.md"`', None),
        ("`sase memory read tips:<tip> [<tip> ...]`", None),
        ("`sase memory log --path docs.md`", None),
        ("`sase memory read/show`", None),
        ("Every sase memory read is audited.", None),
        ("A sase memory note in docs.md is stale.", None),
    ],
)
def test_authored_commands_are_qualified(authored: str, qualified: str | None) -> None:
    commands = MemoryCommands(
        foreign=True,
        project_ref="bob",
        home_notes=frozenset({"sase/memory/vault.md"}),
        home_webs=frozenset({"tips"}),
    )
    expected = authored if qualified is None else qualified
    assert _qualify_text(authored, commands) == expected
    assert _qualify_text(expected, commands) == expected


def test_authored_commands_run_from_the_checkout_without_a_working_ref() -> None:
    commands = MemoryCommands(foreign=True, checkout=Path("/work/bob cli"))
    authored = (
        "Run `sase memory read\ndocs.md` or sase memory show a.md, then:\n\n"
        "```\nsase memory read b.md  # why\n```\n"
    )
    expected = (
        "Run `(cd '/work/bob cli' && sase memory read\ndocs.md)` or "
        "(cd '/work/bob cli' && sase memory show a.md), then:\n\n"
        "```\n(cd '/work/bob cli' && sase memory read b.md)  # why\n```\n"
    )
    assert _qualify_text(authored, commands) == expected
    assert _qualify_text(expected, commands) == expected
