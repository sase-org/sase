"""The ``sase plan validate`` reminder to name the research behind a plan."""

from __future__ import annotations

from rich.text import Text

from sase.sdd.plan_research_host import UnnamedReports, unnamed_reports

_MAX_REPORTS = 5


def plan_research_reminder(content: str, tier: str) -> dict[str, object] | None:
    """Return the reminder's reports and text, or ``None`` when it has none.

    Never raises: this is a notice, so a host fault must not fail validation.
    Legends are left out because they must name research to validate.
    """
    from sase.sdd.plan_decisions import artifacts_dir_from_env, in_agent_context

    if tier == "legend" or not in_agent_context():
        return None
    try:
        unnamed = unnamed_reports(content, artifacts_dir_from_env())
    except Exception:  # noqa: BLE001 - see the docstring.
        return None
    reports = (*unnamed.read, *unnamed.named_in_body)
    if not reports:
        return None
    shown = reports[:_MAX_REPORTS]
    return {"reports": list(shown), "text": _reminder_text(unnamed, shown)}


def render_research_reminder(reminder: dict[str, object]) -> Text:
    """Style the reminder for a terminal."""
    text = Text(str(reminder["text"]))
    text.highlight_regex(r"\ARESEARCH", "bold cyan")
    return text


def _reminder_text(unnamed: UnnamedReports, shown: tuple[str, ...]) -> str:
    read, named = len(unnamed.read), len(unnamed.named_in_body)
    if not read:
        found = f"This plan's body names {_reports(named)}"
    elif not named:
        found = f"You read {_reports(read)} this session"
    else:
        found = (
            f"You read {_reports(read)} this session, and this plan's body names "
            f"{named} more"
        )
    if read + named == 1:
        lines = [f"{found}. If it shaped the plan, add:"]
    else:
        lines = [f"{found}. Add each one that shaped the plan:"]
        if len(shown) < read + named:
            lines.append(f"(showing {len(shown)} of {read + named})")
    lines += ["", "  research:"]
    for ref in shown:
        lines += [f"    - ref: {ref}", "      why: <what this plan takes from it>"]
    leave_out = "it" if read + named == 1 else "a report"
    lines += ["", f"Leave {leave_out} out if you only checked a fact."]
    body = "\n".join(f"  {line}" if line else "" for line in lines)
    return f"RESEARCH · none named in this plan\n{body}"


def _reports(count: int) -> str:
    return f"{count} report" if count == 1 else f"{count} reports"


__all__ = ["plan_research_reminder", "render_research_reminder"]
