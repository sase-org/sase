"""Decide what a built-in clan summary script does when its source fails.

SASE saves any output a script prints with exit 0, so a bare identity line would
replace a full summary that loaded earlier. A script prints its fallback only
when there is no earlier text to lose.
"""

from __future__ import annotations

from collections.abc import Callable
import os
import sys

from sase.axe.clan_summary_script import CLAN_HAS_SUMMARY_ENV


def finish_failed_summary(fallback: Callable[[], str]) -> int:
    """Print *fallback* for a clan without a summary and return the exit code.

    With a summary to keep, print nothing and return 1: SASE then leaves the
    saved text alone.
    """
    if _clan_has_summary():
        print("Keeping the clan summary that is already saved.", file=sys.stderr)
        return 1
    print("No clan summary is saved yet; printing a fallback.", file=sys.stderr)
    print(fallback())
    return 0


def _clan_has_summary() -> bool:
    """Return whether the caller or this generation's clan record has text."""
    if os.environ.get(CLAN_HAS_SUMMARY_ENV) == "1":
        return True
    clan = os.environ.get("SASE_CLAN_NAME", "").strip()
    generation = os.environ.get("SASE_CLAN_GENERATION", "").strip()
    if not clan or not generation:
        return False
    try:
        from sase.core.agent_clan_record import load_clan_record

        record = load_clan_record(clan) or {}
        summary = record["generations"][generation]["summary"]["value"]
    except (KeyError, TypeError):
        # No entry for this generation, or no summary recorded in it.
        return False
    return isinstance(summary, str) and bool(summary.strip())


__all__ = ["finish_failed_summary"]
