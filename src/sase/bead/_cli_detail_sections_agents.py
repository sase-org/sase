"""The AGENTS section of a run on a standing task, in human-readable bead details."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from rich.cells import cell_len

from sase.bead._cli_detail_sections_followers import pad_cells, printable
from sase.bead.cli_detail_style import DetailPalette
from sase.bead.run_presentation import (
    LOG_AGENT_STATES,
    log_agent_name,
    log_elapsed_label,
)

_SHOWN_REFS = 4


def render_agent_lines(
    run: Mapping[str, Any] | None, *, palette: DetailPalette
) -> list[str]:
    """Render who worked on a run, how each one ended, and why it wasn't fixed.

    *run* is the run's entry in the log of its standing task.
    """
    if run is None:
        return []
    agents: Sequence[Mapping[str, Any]] = run["agents"]
    cause = run["cause"]
    waits = run["waits_for"] if run["state"] == "waiting" else []
    if not (agents or cause or waits):
        return []
    counts = Counter(agent["state"] for agent in agents)
    counted = f" {palette.separator('·')} ".join(
        f"{counts[state]} {word}"
        for state, (_, word) in LOG_AGENT_STATES.items()
        if counts[state]
    )
    lines = [
        "",
        f"{palette.section('AGENTS')} ({len(agents)})   {counted}".rstrip(),
    ]
    names = [printable(log_agent_name(agent)) for agent in agents]
    models = [printable(agent["model"] or "") for agent in agents]
    times = [log_elapsed_label(agent["seconds"]) for agent in agents]
    name_width, model_width, time_width = (
        max(map(cell_len, column), default=0) for column in (names, models, times)
    )
    indent = " " * (4 + name_width + 3 + model_width + 2 + time_width + 3)
    for agent, name, model, time in zip(agents, names, models, times, strict=True):
        style, _ = LOG_AGENT_STATES[agent["state"]]
        result = _result(agent, palette)
        for wait in [wait for wait in waits if wait.startswith(f"{name} waits for ")]:
            result = printable(wait.removeprefix(f"{name} "))
            waits = [other for other in waits if other != wait]
        lines.append(
            f"  {palette.accent(style.glyph, style.cli_style)} "
            f"{palette.title(name)}{pad_cells(name, name_width)}   "
            f"{model}{pad_cells(model, model_width)}  "
            f"{pad_cells(time, time_width)}{time}   "
            f"{result}".rstrip()
        )
        refs = agent["refs"]
        lines.extend(
            f"{indent}{palette.path(printable(ref))}" for ref in refs[:_SHOWN_REFS]
        )
        if more := len(refs[_SHOWN_REFS:]) + agent["more_refs"]:
            lines.append(f"{indent}{palette.placeholder(f'+{more} more')}")
    lines.extend(f"  {printable(wait)}" for wait in waits)
    told = {agent["cause"]["text"] for agent in agents if agent["cause"]}
    if cause and cause["text"] not in told:
        lines.append(f"  {palette.label('Why:')} {printable(cause['text'])}")
    return lines


def _result(agent: Mapping[str, Any], palette: DetailPalette) -> str:
    """Return what the agent did, why it didn't, or that it still works."""
    _, word = LOG_AGENT_STATES[agent["state"]]
    facts = [word]
    if cause := agent["cause"]:
        facts = [printable(cause["text"])]
        if cause["detail"] and cause["detail"] not in cause["text"]:
            facts.append(printable(cause["detail"]))
    elif agent["state"] == "done":
        facts = [
            printable(agent["summary"])
            if agent["summary"]
            else palette.placeholder("(no summary)")
        ]
    if agent["tries"] > 1:
        facts.append(f"{agent['tries']} tries")
    return f" {palette.separator('·')} ".join(facts)


__all__ = ["render_agent_lines"]
