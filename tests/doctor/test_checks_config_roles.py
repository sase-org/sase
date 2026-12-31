"""Tests for the doctor check on a leftover ``queue.role_weights``."""

from __future__ import annotations

from typing import Any

import pytest

from sase.config.layers import ConfigLayer
from sase.doctor.checks_config_roles import check_config_role_weights


def _check(monkeypatch: pytest.MonkeyPatch, data: dict[str, Any]) -> Any:
    layer = ConfigLayer("user", "/home/me/sase.yml", True, "replace", data=data)
    monkeypatch.setattr(
        "sase.doctor.checks_config_roles.load_config_layers", lambda: [layer]
    )
    return check_config_role_weights()


def test_ok_without_the_old_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _check(monkeypatch, {"queue": {}, "roles": {}}).status == "OK"


@pytest.mark.parametrize(
    ("weights", "expected", "differs"),
    [
        (
            {"coder": 4, "epic_phase": 4, "epic_land": 4},
            "roles: { worker: { weight: 4 } }",
            False,
        ),
        ({"coder": None, "epic_phase": 2}, "roles: { worker: { weight: 2 } }", False),
        ({"coder": 4, "epic_land": 2}, "roles: { worker: { weight: 4 } }", True),
        ({}, "remove it", False),
        (None, "remove it", False),
    ],
)
def test_warns_with_the_replacement(
    monkeypatch: pytest.MonkeyPatch, weights: object, expected: str, differs: bool
) -> None:
    check = _check(monkeypatch, {"queue": {"role_weights": weights}})
    assert check.status == "WARN"
    [detail] = check.details
    assert detail.startswith("/home/me/sase.yml: queue.role_weights is ignored; ")
    assert expected in detail
    assert ("share one weight" in detail) is differs
