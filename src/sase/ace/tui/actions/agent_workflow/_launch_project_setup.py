"""Toast that a launch is setting a configured project up on this machine."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterable
from pathlib import Path

from ...util.pump_tasks import spawn_pump_free_task

log = logging.getLogger(__name__)


def announce_prompt_project_setup(app: object, prompt: str) -> None:
    """Toast the projects a submitted *prompt* sets up here, if there are any."""
    if "+" in prompt or "#" in prompt:
        _announce(app, lambda: _prompt_setup_toast(prompt))


def announce_approved_project_setup(app: object, response_dir: str) -> None:
    """Toast the projects an approved launch request sets up here, if any."""
    if response_dir:
        _announce(app, lambda: _approved_setup_toast(Path(response_dir)))


def _announce(app: object, read_toast: Callable[[], str | None]) -> None:
    """Show *read_toast*'s message. It reads catalogs, so it runs off-thread."""

    async def announce() -> None:
        try:
            toast = await asyncio.to_thread(read_toast)
        except Exception:  # noqa: BLE001 - the launch reports its own errors.
            log.debug("Could not check for project setup", exc_info=True)
            return
        if toast:
            app.notify(toast)  # type: ignore[attr-defined]

    spawn_pump_free_task(
        app,
        announce(),
        name="launch-project-setup-toast",
        registry_attr="_launch_toast_tasks",
    )


def _prompt_setup_toast(prompt: str) -> str | None:
    from sase.agent.launch_slots import plan_launch_slots
    from sase.macro._directive_scan import scan_dispatch_directive

    # Another machine sets its own projects up.
    if scan_dispatch_directive(prompt) is not None or not _missing_keys():
        return None
    plan = plan_launch_slots(prompt)
    missing = _missing_keys()
    names = [
        slot.project.name
        for slot in plan.slots
        if slot.project is not None
        and slot.project.key in missing
        and scan_dispatch_directive(slot.prompt) is None
    ]
    return _setup_toast(names, starts=len(plan.slots))


def _approved_setup_toast(response_dir: Path) -> str | None:
    from sase.agent.launch_request import read_launch_request

    request = read_launch_request(response_dir.expanduser())
    bindings = request.get("configured_projects") or ()
    missing = _missing_keys() if bindings else frozenset()
    slots = request.get("slots")
    return _setup_toast(
        [str(row["name"]) for row in bindings if row["key"] in missing],
        starts=len(slots) if isinstance(slots, list) else 1,
    )


def _missing_keys() -> frozenset[str]:
    """Return the future keys of configured projects not set up here."""
    from sase.project_tags.catalog import PROJECT_NOT_SET_UP, load_project_tag_catalog

    return frozenset(
        target.key
        for target in load_project_tag_catalog().targets
        if target.state == PROJECT_NOT_SET_UP
    )


def _setup_toast(names: Iterable[str], *, starts: int) -> str | None:
    tags = [f"+{name}" for name in dict.fromkeys(names)]
    if not tags:
        return None
    *rest, last = tags
    listed = f"{', '.join(rest)} and {last}" if rest else last
    agents = "The agent starts" if starts == 1 else "The agents start"
    ready = "they are ready" if rest else "it is ready"
    return f"Setting up {listed} on this machine. {agents} when {ready}."


__all__ = ["announce_approved_project_setup", "announce_prompt_project_setup"]
