"""Mode-switch previews when only one direction can be planned."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

import sase.ace.tui.modals.plugins_browser_mode_switch as mode_switch_mod
from sase.uv_tool.errors import UvToolError


def test_unplannable_dev_switch_does_not_hide_pypi(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pypi = SimpleNamespace(target_mode="pypi", changed=True)

    def plan(_install: object, *, target_mode: str, **_kwargs: Any) -> object:
        if target_mode == "dev":
            raise UvToolError("`just` not found")
        return pypi

    monkeypatch.setattr(mode_switch_mod, "plan_mode_switch", plan)
    monkeypatch.setattr(mode_switch_mod, "load_merged_config", dict)

    mixed = mode_switch_mod.make_mode_switch_preview(object(), current_mode="mixed")
    managed = mode_switch_mod.make_mode_switch_preview(object(), current_mode="managed")

    assert (mixed.plans, mixed.error) == ((pypi,), "`just` not found")
    assert (managed.plans, managed.error) == ((), "`just` not found")

    notices: list[tuple[str, str]] = []
    opened: list[object] = []
    pane: Any = SimpleNamespace(
        _notify=lambda message, *, severity="information": notices.append(
            (message, severity)
        ),
        _open_mode_switch_modal=opened.append,
    )
    for preview in (mixed, managed):
        mode_switch_mod.ModeSwitchActionsMixin._on_mode_switch_preview(pane, preview)

    assert notices == [("`just` not found", "warning"), ("`just` not found", "error")]
    assert opened == [(pypi,)]
