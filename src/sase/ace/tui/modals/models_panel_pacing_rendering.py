"""Usage pacing rows and explanation strip, rendered from one captured projection."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from rich.text import Text

from .models_panel_pacing_state import PacingSnapshot
from .models_panel_rendering_layout import _BUILTIN_SECTION_STYLE, pad_to_width


def _bar(reading: dict[str, Any], width: int, color: str) -> Text:
    left = reading["left_percent"]
    even = reading["even_percent"]
    if left is None or even is None:
        return Text("·" * (width + 1), style="dim")
    filled = round(left * width / 100)
    mark = round(even * width / 100)
    bar = Text.assemble(("█" * filled, color), ("·" * (width - filled), "dim"))
    return Text.assemble(bar[:mark], ("┃", "bold white"), bar[mark:])


def _pace(reading: dict[str, Any]) -> tuple[str, str]:
    state = reading["state"]
    if state in {"over_pace", "to_spare"}:
        room = abs(reading["room"])
        amount = f"{room:.0f}" if room >= 0.5 else "<1"
        style = "#FFAF5F" if state == "over_pace" else "#87D787"
        return f"{amount} {state.replace('_', ' ')}", style
    if state == "unknown":
        return "no reading", "dim"
    return state.replace("_", " "), "bold"


def _takes(row: dict[str, Any], pacing: PacingSnapshot, compact: bool) -> str:
    if row["availability"] == "unavailable":
        return "unavailable"
    if row["model"] is None:
        return "no size entry"
    state = row["reading"]["state"]
    if state in {"session_low", "exhausted"}:
        return "skipped"
    if state == "at_reserve":
        return "last resort"
    if row["availability"] == "sparing":
        return "soft disabled"
    if state == "unknown":
        return "normal routing" if pacing.notice else "no step up"
    size = row["smallest_size"]
    if size == "xlarge":
        return "xlarge only"
    if size:
        return f"{size} and up" if compact else f"takes {size} and up"
    if row["provider"] not in pacing.large_providers and not compact:
        return "overflow · no @large model"
    return "overflow"


def pacing_lines(
    pacing: PacingSnapshot, colors: Mapping[str, str], width: int, value_width: int
) -> list[Text]:
    """Non-selectable lines above the sizes, with a compact meter on narrow panes."""
    if not pacing.enabled:
        status = pacing.notice or "off"
        return [Text(f"  Usage pacing · {status}  P=Pacing", style="dim")]
    heading = "  ── Usage pacing "
    rule_width = min(25 + value_width, max(len(heading), width - 26))
    title = Text(heading.ljust(rule_width, "─"), style=_BUILTIN_SECTION_STYLE)
    title.append(f"   on · keeps {pacing.reserve:g}% back", style="#87D787")
    lines = [title]
    compact = width < 86
    name_width = min(14, max((len(p["provider"]) for p in pacing.providers), default=6))
    bar_width = max(5, min(30, width - name_width - (45 if compact else 63)))
    for provider in pacing.providers:
        name = provider["provider"]
        reading = provider["reading"]
        color = colors.get(name, "#87D7FF")
        text = Text.assemble((f"  {provider['rank']} ", "dim"))
        text.append(pad_to_width(name, name_width) + "  ", style=f"bold {color}")
        text.append_text(_bar(reading, bar_width, color))
        left = reading["left_percent"]
        label = "—" if left is None else f"{left:.0f}%"
        suffix = "" if compact else (" left" if left is not None else "     ")
        text.append(f"  {label:>4}{suffix}", style="white")
        pace, style = _pace(reading)
        text.append(f"  {pace:<13}", style=style)
        text.append("  " + _takes(provider, pacing, compact), style="#B0B0B0")
        lines.append(text)
    if pacing.notice:
        lines.append(Text("  " + pacing.notice, style="yellow"))
    elif pacing.providers:
        lines.append(
            Text("  Weekly allowance left · ┃ marks even pace to reset", style="dim")
        )
    if pacing.hand_over.available:
        message = Text("  Pacing is on but can't act: ", style="#FFAF5F")
        labels = pacing.hand_over.labels()
        summary = ", ".join(labels)
        if len(summary) > width - 45:
            summary = (
                "1 temporary choice"
                if len(labels) == 1
                else f"{len(labels)} temporary choices"
            )
        message.append(summary)
        message.append("  O=Hand over", style="bold #87D787")
        lines.append(message)
    return lines


def pacing_description(decision: dict[str, Any]) -> Text:
    text = Text(decision["sentence"], style="#D7E5F0")
    runners = decision["runners_up"]
    next_model = "none"
    if runners:
        entry = runners[0]["entry"]
        next_model = f"{entry['provider'].upper()}({entry['model']})"
    text.append(
        f"\nNext in line: {next_model} · decided when the agent starts", style="#A0B5C5"
    )
    return text
