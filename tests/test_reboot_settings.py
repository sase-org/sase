"""The permanent off switch for bringing agents back after a restart."""

from __future__ import annotations

from typing import Any

import pytest

from sase.config import get_reboot_recover_agents
from sase.config._sources import _load_default_config


def test_agents_come_back_unless_the_user_says_otherwise() -> None:
    assert _load_default_config()["reboot"] == {"recover_agents": True}


@pytest.mark.parametrize(
    ("config", "recovers"),
    [
        ({}, True),
        ({"reboot": {"recover_agents": True}}, True),
        ({"reboot": {"recover_agents": False}}, False),
        ({"reboot": None}, True),
    ],
)
def test_the_off_switch_is_read(
    monkeypatch: pytest.MonkeyPatch, config: dict[str, Any], recovers: bool
) -> None:
    monkeypatch.setattr("sase.config._settings.merged_config", lambda: config)

    assert get_reboot_recover_agents() is recovers
