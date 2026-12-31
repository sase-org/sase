"""Leftover ``queue.role_weights`` report for ``sase doctor``."""

from __future__ import annotations

from sase.config.core import load_config_layers
from sase.diagnostics import DiagnosticCheck
from sase.doctor.checks_config_common import MAX_DETAIL_ROWS

ROLE_WEIGHTS_CHECK_ID = "config.role_weights"

#: The old role names, in the order they should decide the one new weight.
_WORKER_NAMES = ("coder", "epic_phase", "epic_land")


def check_config_role_weights() -> DiagnosticCheck:
    """Warn about ``queue.role_weights``, which SASE no longer reads."""
    details = []
    for layer in load_config_layers():
        queue = layer.data.get("queue") if isinstance(layer.data, dict) else None
        if isinstance(queue, dict) and "role_weights" in queue:
            details.append(
                f"{layer.path or layer.name}: queue.role_weights is ignored; "
                f"{_replacement(queue['role_weights'])}"
            )
    return DiagnosticCheck(
        id=ROLE_WEIGHTS_CHECK_ID,
        group="config",
        status="WARN" if details else "OK",
        title="Retired queue.role_weights config",
        summary=(
            f"{len(details)} config file(s) still set queue.role_weights"
            if details
            else "No queue.role_weights config found"
        ),
        details=tuple(details[:MAX_DETAIL_ROWS]),
        next_steps=(
            (
                "Make each replacement, then check the result with `sase role list`. "
                "See docs/reference/config/agents-and-runners.md#roles.",
            )
            if details
            else ()
        ),
        data={"count": len(details)},
    )


def _replacement(old: object) -> str:
    """Show the ``roles`` line that keeps what *old* set."""
    weights = old if isinstance(old, dict) else {}
    kept = [weights[name] for name in _WORKER_NAMES if weights.get(name) is not None]
    if not kept:
        return "remove it"
    line = f"replace it with `roles: {{ worker: {{ weight: {kept[0]} }} }}`"
    if any(weight != kept[0] for weight in kept):
        line += " (coders, phases and landers now share one weight)"
    return line


__all__ = ["ROLE_WEIGHTS_CHECK_ID", "check_config_role_weights"]
