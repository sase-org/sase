"""Handler for the ``sase role`` CLI subcommand."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from rich.text import Text

_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class _Source:
    """The config layer that sets a value, and its file when it has one."""

    label: str
    path: str | None
    #: The repo that an inherited value came from.
    repo: str | None = None


@dataclass(frozen=True)
class _RoleLayer:
    """One layer's ``roles`` map."""

    source: _Source
    roles: Mapping[str, Any]
    #: The repo that set each inherited setting, by dotted path.
    repos: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class _RoleRow:
    name: str
    description: str | None
    weight: float
    weight_source: _Source | None
    weight_inherited: bool
    capacity: int | str | None
    capacity_units: float | None
    capacity_source: _Source | None
    capacity_inherited: bool

    def to_json(self) -> dict[str, Any]:
        def source(value: _Source | None, inherited: bool) -> dict[str, Any]:
            return {
                "source": value.label if value else None,
                "path": value.path if value else None,
                "from": value.repo if value else None,
                "inherited": inherited,
            }

        return {
            "name": self.name,
            "description": self.description,
            "weight": {
                "value": self.weight,
                **source(self.weight_source, self.weight_inherited),
            },
            "capacity": {
                "value": self.capacity,
                "units": self.capacity_units,
                **source(self.capacity_source, self.capacity_inherited),
            },
        }


def handle_role_command(args: argparse.Namespace) -> int:
    """Dispatch a parsed ``sase role ...`` command."""
    if args.role_subcommand == "request":
        return _handle_role_request(args.role, args.reason, json_output=args.json)
    return _handle_role_list(args)


def _handle_role_request(role: str, reason: str, *, json_output: bool) -> int:
    """Ask for *role* and print one of the four replies."""
    from rich.text import Text

    from sase.agent.role_request import REFUSED, REPLY_TITLES, request_role
    from sase.output import console, error_console

    reply = request_role(role, reason)
    refused = reply.outcome == REFUSED
    if json_output:
        payload = {
            "schema_version": _SCHEMA_VERSION,
            "command": "role request",
            "outcome": reply.outcome,
            "role": role,
            "reason": reason,
            "weight": reply.weight,
            "held_weight": reply.held_weight,
            "machine_limit": reply.machine_limit,
            "message": reply.message,
        }
        print(json.dumps(payload, indent=2))
    else:
        title, style = REPLY_TITLES[reply.outcome]
        text = Text(f"{title}. ", style=f"bold {style}")
        text.append(reply.message, style="default not bold")
        (error_console if refused else console).print(text, soft_wrap=True)
    return 1 if refused else 0


def _handle_role_list(args: argparse.Namespace) -> int:
    from sase.project_display_names import load_project_ref_display_snapshot

    projects = load_project_ref_display_snapshot()
    asked = args.project
    if asked:
        project = projects.project_key_for_ref(asked.removeprefix("+"))
        if project is None:
            print(
                f"sase role list: unknown project '{asked}' (see `sase project list`)",
                file=sys.stderr,
            )
            return 2
    else:
        project = _project_of_cwd()
    label = (projects.label_for_ref(project) or project) if project else None
    limit = _machine_limit()
    rows = _role_rows(project, limit)
    if args.json:
        payload = {
            "schema_version": _SCHEMA_VERSION,
            "project": label,
            "machine_limit": limit,
            "roles": [row.to_json() for row in rows],
        }
        print(json.dumps(payload, indent=2))
    else:
        _print_roles(rows, project=label, limit=limit)
    return 0


def _project_of_cwd() -> str | None:
    from sase.main.utils import ensure_project_file_and_get_workspace_num

    return ensure_project_file_and_get_workspace_num(create_missing=False)[2]


def _machine_limit() -> int | None:
    """Return the live machine limit, or ``None`` when it cannot be read."""
    from sase.config.core import get_max_running_agents

    try:
        return get_max_running_agents()
    except Exception as exc:  # noqa: BLE001 - the roles are still worth showing.
        print(f"sase role list: cannot read the machine limit: {exc}", file=sys.stderr)
        return None


def _role_rows(project: str | None, limit: int | None) -> list[_RoleRow]:
    from sase.core.runner_slots import project_roles, resolve_turn_queue_weight
    from sase.macro.queue_directive import (
        QueueCapacityMultiplier,
        queue_admission_limit,
    )

    configured = project_roles(project)
    layers = _role_layers(project)
    rows = []
    for name in sorted(configured):
        settings = configured[name]
        resolved = resolve_turn_queue_weight(
            predecessor=None, turn_role=name, project=project
        )
        own_weight = "weight" in settings
        own_capacity = bool({"capacity", "queue_capacity"} & settings.keys()) or (
            any(key.endswith("capacity_multiplier") for key in settings)
        )
        capacity: int | str | None = resolved.capacity
        if resolved.capacity_multiplier is not None:
            capacity = str(QueueCapacityMultiplier(resolved.capacity_multiplier))
        units: float | None = limit
        if capacity is not None:
            units = queue_admission_limit(
                capacity=resolved.capacity,
                explicit=resolved.capacity is not None,
                multiplier=resolved.capacity_multiplier,
                weight=resolved.weight,
                effective_limit=limit,
                from_role=True,
            )
        inherits = name != "default"
        rows.append(
            _RoleRow(
                name=name,
                description=settings.get("description"),
                weight=resolved.weight,
                weight_source=_source_of(
                    layers, name if own_weight else "default", "weight"
                ),
                weight_inherited=inherits and not own_weight,
                capacity=capacity,
                capacity_units=units,
                capacity_source=_source_of(
                    layers, name if own_capacity else "default", "capacity"
                ),
                capacity_inherited=inherits and not own_capacity,
            )
        )
    return rows


def _role_layers(project: str | None) -> list[_RoleLayer]:
    """Return each layer's ``roles`` map, from the weakest to the strongest."""
    from sase.config.core import load_config_layers, local_config_snapshot
    from sase.config.inherited import INHERITED_LAYER_NAME, load_inherited_config
    from sase.core.runner_slots import project_role_config_path

    shipped: list[_RoleLayer] = []
    personal: list[_RoleLayer] = []

    def add(
        target: list[_RoleLayer],
        source: _Source,
        data: Mapping[str, Any],
        repos: Mapping[str, str] | None = None,
    ) -> None:
        if isinstance(roles := data.get("roles"), dict):
            target.append(_RoleLayer(source, roles, repos or {}))

    for layer in load_config_layers():
        kind = layer.name.partition(":")[0]
        if kind in ("local", INHERITED_LAYER_NAME):
            # The directory's own project is not always the one asked about.
            continue
        label = {"default": "built-in", "overlay": "machine"}.get(kind, kind)
        target = personal if kind in ("user", "overlay") else shipped
        add(target, _Source(label, layer.path), layer.data)
    path = project_role_config_path(project)
    if path is not None:
        inherited = load_inherited_config(path)
        if inherited is not None:
            source = _Source(INHERITED_LAYER_NAME, str(inherited.path))
            add(shipped, source, inherited.settings, inherited.sources)
        add(
            shipped,
            _Source("project", str(path)),
            local_config_snapshot(path).effective,
        )
    return [*shipped, *personal]


def _source_of(layers: Sequence[_RoleLayer], role: str, setting: str) -> _Source | None:
    """Return the strongest layer that sets *role*'s *setting*."""
    for layer in reversed(layers):
        settings = layer.roles.get(role)
        if isinstance(settings, dict) and setting in settings:
            repo = layer.repos.get(f"roles.{role}.{setting}")
            return replace(layer.source, repo=repo)
    return None


def _print_roles(
    rows: Sequence[_RoleRow], *, project: str | None, limit: int | None
) -> None:
    from rich.console import Console
    from rich.table import Table
    from rich.text import Text

    console = Console()
    title = Text("Roles", style="bold")
    title.append(f" · {project or 'no project'}", style="bold cyan")
    if limit is not None:
        title.append(f" · this machine's limit is {limit} units", style="dim")
    console.print(title)

    table = Table(box=None, pad_edge=False, header_style="bold dim")
    table.add_column("ROLE", no_wrap=True)
    table.add_column("WEIGHT", no_wrap=True)
    table.add_column("CAPACITY", no_wrap=True)
    table.add_column("DESCRIPTION")
    for row in rows:
        capacity = "whole machine" if row.capacity is None else str(row.capacity)
        if row.capacity is not None and row.capacity_units is not None:
            capacity += f" = {row.capacity_units:g} units"
        table.add_row(
            Text(row.name, style="bold"),
            _value(f"{row.weight:g}", row.weight_source, row.weight_inherited),
            _value(capacity, row.capacity_source, row.capacity_inherited),
            Text(row.description or "—", style="dim"),
        )
    console.print(table)

    paths = {
        source.path: source.label
        for row in rows
        for source in (row.weight_source, row.capacity_source)
        if source is not None and source.path
    }
    for path, label in paths.items():
        shown = path.replace(str(Path.home()), "~", 1)
        console.print(Text(f"{label}: {shown}", style="dim"), soft_wrap=True)
    for row in rows:
        if limit is not None and row.weight > limit:
            console.print(
                Text(
                    f"{row.name} can't start here: it needs {row.weight:g} units.",
                    style="yellow",
                ),
                soft_wrap=True,
            )


def _value(value: str, source: _Source | None, inherited: bool) -> Text:
    from rich.text import Text

    text = Text(value, style="" if inherited else "green")
    origin = None
    if inherited:
        origin = "default role"
    elif source is not None:
        origin = f"from {source.repo}" if source.repo else source.label
    if origin:
        text.append(f" ({origin})", style="dim")
    return text


__all__ = ["handle_role_command"]
