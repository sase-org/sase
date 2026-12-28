"""Terminal and JSON output for the read-only weekly usage pacing preview."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from rich.console import Console
from rich.table import Table
from rich.text import Text

from sase.llm_provider.model_alias_policy import BUILTIN_MODEL_ALIAS_NAMES
from sase.llm_provider.usage._presentation_snapshot import usage_diagnostic_to_json
from sase.llm_provider.usage.store import ProviderUsageStoreDiagnostic


def emit_pacing_preview(
    preview: Mapping[str, Any],
    diagnostics: Sequence[ProviderUsageStoreDiagnostic],
    providers: Sequence[str],
    *,
    json_output: bool,
    plain: bool,
) -> None:
    """Filter only the provider rows, never the inputs to the decision."""
    rows = [
        row
        for row in preview["providers"]
        if not providers or row["provider"] in providers
    ]
    shown = {row["provider"] for row in rows}
    missing = [name for name in providers if name not in shown]
    if json_output:
        payload = {
            **preview,
            "schema_version": 1,
            "preview": True,
            "providers": rows,
            "requested_providers": list(providers),
            "missing_providers": missing,
            "store_diagnostics": [
                usage_diagnostic_to_json(item) for item in diagnostics
            ],
        }
        print(json.dumps(payload, indent=2, sort_keys=True))
        return

    # Keep one record per line in plain output, even when piped from a narrow terminal.
    console = Console(color_system=None, width=4096) if plain else Console()
    reserve = preview["config"]["reserve_percent"]
    console.print(
        Text(f"Usage pacing preview (weekly reserve {reserve:g}%)", style="bold")
    )
    console.print(
        "The | mark shows even pace. Picks ignore overrides and provider priority."
    )
    if rows:
        console.print(_provider_table(rows))
    for name in missing:
        console.print(Text(f"{name} has no usage or size entries."))
    for diagnostic in diagnostics:
        console.print(
            Text(
                f"{diagnostic.provider or 'store'}: {diagnostic.message}",
                style="yellow",
            )
        )
    console.print()
    console.print(_size_table(preview))


def _bar(left: float | None, even: float | None) -> Text:
    width = 16
    if left is None or even is None:
        return Text("." * width, style="dim")
    filled = max(0, min(width, round(width * left / 100)))
    mark = max(0, min(width, round(width * even / 100)))
    bar = Text.assemble(("#" * filled, "cyan"), ("." * (width - filled), "dim"))
    return Text.assemble(bar[:mark], ("|", "bold yellow"), bar[mark:])


def _pace_label(reading: Mapping[str, Any]) -> Text:
    state = reading["state"]
    if state in ("over_pace", "to_spare"):
        amount = abs(reading["room"])
        points = f"{amount:.1f}" if amount >= 0.05 else "<0.1"
        return Text(
            f"{points} {state.replace('_', ' ')}",
            style="yellow" if state == "over_pace" else "green",
        )
    return Text(state.replace("_", " "), style="dim" if state == "unknown" else "bold")


def _provider_table(rows: Sequence[Mapping[str, Any]]) -> Table:
    table = Table(box=None, pad_edge=False)
    for title in ("Rank", "Provider", "Weekly allowance", "Left", "Even", "Pace (pts)"):
        table.add_column(title)
    for row in rows:
        reading = row["reading"]
        left, even = reading["left_percent"], reading["even_percent"]
        name = Text(row["provider"], style="bold")
        if row["availability"] in ("sparing", "unavailable"):
            name.append(f" ({row['availability']})", style="yellow")
        table.add_row(
            str(row["rank"]),
            name,
            _bar(left, even),
            "-" if left is None else f"{left:.0f}%",
            "-" if even is None else f"{even:.0f}%",
            _pace_label(reading),
        )
    return table


def _size_table(preview: Mapping[str, Any]) -> Table:
    table = Table("Size", "Preview pick", "Why", box=None, pad_edge=False)
    for size in reversed(BUILTIN_MODEL_ALIAS_NAMES):
        decision = preview["sizes"][size]
        pick = decision["pick"]
        model = "Normal routing"
        if pick is not None:
            entry = pick["entry"]
            model = f"{entry['provider']}/{entry['model']}"
            if entry["effort"]:
                model += f"@{entry['effort']}"
        why = Text(decision["sentence"])
        if controls := decision["controls"]:
            labels = [
                f"{preview['provider_priority']} priority"
                if control == "provider_priority"
                else control.replace("_", " ")
                for control in controls
            ]
            why.append(f" Pacing waits ({', '.join(labels)}).", style="yellow")
        table.add_row(Text(f"@{size}", style="bold"), Text(model, style="cyan"), why)
    return table
