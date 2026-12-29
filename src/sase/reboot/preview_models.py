"""Read-only results shared by the restart engine and preview displays."""

from __future__ import annotations

import socket
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sase.reboot.facts import JudgedTurn
    from sase.reboot.state import RebootState


def reboot_host() -> str:
    """The name used for the local restart record and its preview."""
    return socket.gethostname().split(".", 1)[0] or "localhost"


@dataclass(frozen=True, slots=True)
class Preflight:
    host: str
    state: RebootState | None
    problems: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class LiveInventory:
    turns: tuple[JudgedTurn, ...]
    problems: tuple[str, ...]
    recover_agents: bool


@dataclass(frozen=True, slots=True)
class PreviewRow:
    """Safe display fields. Names need not be unique."""

    name: str
    group: str
    text: str


@dataclass(frozen=True, slots=True)
class RebootPreview:
    host: str
    boot_id: str | None
    problems: tuple[str, ...]
    recover_agents: bool | None = None
    rows: tuple[PreviewRow, ...] = ()
    # Original keys, names and launch claims are private to the engine.
    turns: tuple[JudgedTurn, ...] = field(default=(), repr=False)
    inventory_complete: bool = False
