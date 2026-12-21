"""CLI presentation for read-only evidence resolution."""

from __future__ import annotations

import argparse
import json
import sys

from rich.console import Console
from rich.markup import escape

from sase.sdd.evidence_resolution import resolve_evidence_items

_STATUS_STYLES = {
    "linked": "green",
    "linked_other": "cyan",
    "unverified": "yellow",
    "missing": "red",
    "local_only": "dim",
    "text": "white",
}


def handle_resolve(args: argparse.Namespace) -> int:
    """Resolve all input items and print JSON or one colored row per item."""
    try:
        result = resolve_evidence_items(
            str(args.project),
            list(args.items),
            timeout=float(args.timeout),
        )
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    if bool(args.json):
        json.dump(result, sys.stdout, indent=2)
        sys.stdout.write("\n")
        return 0
    _print_results(result)
    return 0


def _print_results(result: dict[str, object]) -> None:
    console = Console()
    items = result.get("items", [])
    if not isinstance(items, list):
        return
    for raw in items:
        if not isinstance(raw, dict):
            continue
        item = raw
        status = str(item.get("status", "text"))
        reference = item.get("ref") or item.get("input") or ""
        url = item.get("url")
        style = _STATUS_STYLES.get(status, "white")
        line = f"[{style}]{escape(status)}[/]  {escape(str(reference))}"
        if isinstance(url, str) and url:
            line += f"  {escape(url)}"
        reason = item.get("reason")
        if isinstance(reason, str) and reason:
            line += f"  [dim]({escape(reason)})[/dim]"
        console.print(line)


__all__ = ["handle_resolve"]
