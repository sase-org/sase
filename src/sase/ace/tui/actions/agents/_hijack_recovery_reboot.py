"""How the recovery panel reads when a restart paused the agent, not a person."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from rich.text import Text

from sase.reboot.status import pause_warnings
from sase.reboot.summary import RestartSummary

from ._hijack_recovery_formatting import RESULT_PREFIX

CONTINUE_RESULT = f"{RESULT_PREFIX}continue"

# An agent can have the word in its name, so skip names, paths and options.
_HIJACK = re.compile(r"(?<![\w./-])(hijack(?:ed)?)(?![\w/-]|\.\w)", re.IGNORECASE)


def is_reboot_pause(record: Mapping[str, Any]) -> bool:
    """Ask the saved origin. Only a restart that names itself counts."""
    from sase.agent.hijack.core import agent_hijack_provenance

    return bool(agent_hijack_provenance(record)["held_by"] == "reboot")


def pause_wording(text: str, record: Mapping[str, Any]) -> str:
    """Say "paused" about a reboot pause. A personal hijack keeps its *text*."""
    if not _HIJACK.search(text) or not is_reboot_pause(record):
        return text

    def reword(match: re.Match[str]) -> str:
        word = "paused" if match[0].lower().endswith("ed") else "pause"
        return word.capitalize() if match[0][0].isupper() else word

    return _HIJACK.sub(reword, text)


@dataclass(frozen=True, slots=True)
class RebootPause:
    """Why the agent is paused, and whether to suggest continuing it."""

    why: str
    warnings: tuple[str, ...]
    suggest_continue: bool

    def header(self, details: Text) -> Text:
        header = Text(self.why)
        for warning in self.warnings:
            header.append(f"\n⚠ {warning}", style="bold yellow")
        return header.append("\n").append(details)


def reboot_pause(app: Any, record: Mapping[str, Any]) -> RebootPause | None:
    """Join *record* to the restart that the Agents tab already shows.

    ``None`` is a personal hijack. Only the restart record knows about a commit
    that was cut off. Without it, nothing is suggested.
    """
    if not is_reboot_pause(record):
        return None
    summary = getattr(app, "_reboot_summary", None)
    if not isinstance(summary, RestartSummary):
        summary = RestartSummary("none")
    row = dict(summary.rows).get(str(record.get("artifacts_dir") or ""))
    if row is not None:
        warnings = row.warnings
    else:
        save = record.get("save_result")
        save = save if isinstance(save, Mapping) else {}
        warnings = pause_warnings(False, save.get("state"), save.get("reason"))
    return RebootPause(
        why=_why(summary, record, finishing=row is not None and row.finishing),
        warnings=tuple(warnings),
        suggest_continue=row is not None and not warnings,
    )


def _why(summary: RestartSummary, record: Mapping[str, Any], *, finishing: bool) -> str:
    from ...widgets.reboot_line import restart_time

    host = summary.host
    if summary.restart_id != record.get("restart_id"):
        # Also without a readable restart record.
        return (
            f"This agent was paused for an earlier restart of {host or 'this machine'}."
        )
    if summary.kind == "called_off":
        return f"This agent was paused for a reboot of {host} that was called off."
    when = restart_time(summary.booted_at)
    doing = "finishing its work" if finishing else "working"
    return (
        f"{host} restarted{f' at {when}' if when else ''} while this agent was {doing}."
    )


__all__ = [
    "CONTINUE_RESULT",
    "RebootPause",
    "is_reboot_pause",
    "pause_wording",
    "reboot_pause",
]
