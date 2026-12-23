"""A prepared completion hands an unread bead change to an agent instead."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from sase.monitor import host_completion_execute
from sase.monitor.delivery import load_host_completion_receipt
from tests.test_bead.bead_changes_test_helpers import (
    AGENT,
    BeadChangesWorld,
    make_bead_changes_world,
)

from ._host_completion import (
    make_meta,
    patch_mod,
    patch_success_path,
    production_recovery,
    sandbox_home as sandbox_home,
    settle,
)

__all__: list[str] = []


@pytest.fixture
def world(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> BeadChangesWorld:
    world = make_bead_changes_world(tmp_path, monkeypatch, capsys)
    world.start_turn()
    return world


def _settle(world: BeadChangesWorld) -> tuple[list[dict[str, Any]], MagicMock, str]:
    """Settle the agent's finished monitor from another agent's process."""
    finalizers = patch_success_path(world.monkeypatch)
    patch_mod(
        world.monkeypatch,
        "invalidate_conditional_completion",
        lambda request: {**request["intent"], "status": "invalidated"},
    )
    artifacts = world.tmp_path / "20261222191643"
    artifacts.mkdir()
    (artifacts / "agent_meta.json").write_text(
        json.dumps({"name": f"{AGENT}--mon", "bead_id": world.bead_id}),
        encoding="utf-8",
    )
    world.as_agent("somebody-else", bead_id="other-1")
    recoveries: list[dict[str, Any]] = []
    result = settle(
        artifacts,
        make_meta(workspace_dir=str(world.agent_store)),
        launch_recovery=production_recovery(recoveries),
        release_claim=lambda *_a, **_k: None,
    )
    assert result is not None and result.error is None
    receipt = load_host_completion_receipt(artifacts)
    assert receipt is not None
    return recoveries, finalizers, str(receipt.get("reason") or receipt["status"])


def _before_execution(world: BeadChangesWorld, act: Callable[[], None]) -> None:
    """Run *act* after the first check has passed and before the second."""
    real = host_completion_execute._snapshot_execution_context

    def snapshot(*args: Any, **kwargs: Any) -> Any:
        world.monkeypatch.setattr(
            host_completion_execute, "_snapshot_execution_context", real
        )
        act()
        world.as_agent("somebody-else", bead_id="other-1")
        return real(*args, **kwargs)

    world.monkeypatch.setattr(
        host_completion_execute, "_snapshot_execution_context", snapshot
    )


def test_an_unread_change_starts_the_follow_up_agent(world: BeadChangesWorld) -> None:
    world.person_notes("Wait, use the new fixtures.")

    recoveries, finalizers, reason = _settle(world)

    assert reason == "unread_bead_changes"
    assert len(recoveries) == 1
    finalizers.assert_not_called()


def test_a_change_from_another_machine_is_fetched_first(
    world: BeadChangesWorld,
) -> None:
    with world.monkeypatch.context() as patch:
        patch.setattr(
            "sase.bead.changes.signals.publish_change_signal", lambda *_args: None
        )
        world.person_notes("Written elsewhere, so nothing here signals it.")

    recoveries, finalizers, reason = _settle(world)

    assert reason == "unread_bead_changes"
    assert len(recoveries) == 1
    finalizers.assert_not_called()


def test_a_change_between_the_two_checks_is_caught(world: BeadChangesWorld) -> None:
    _before_execution(world, lambda: world.person_notes("Just in time."))

    recoveries, finalizers, reason = _settle(world)

    assert reason == "unread_bead_changes"
    assert len(recoveries) == 1
    finalizers.assert_not_called()


def test_a_read_change_completes_without_an_agent(world: BeadChangesWorld) -> None:
    world.person_notes("Read before the monitor started.")
    world.as_agent()
    world.read()

    recoveries, finalizers, status = _settle(world)

    assert status == "completed"
    assert recoveries == []
    finalizers.assert_called_once()


@pytest.mark.parametrize(
    "broken",
    [
        "sase.core.bead_changes_facade._binding",
        "sase.bead.changes.unread.owning_beads_dir",
    ],
)
def test_an_unreadable_store_lets_the_completion_through(
    world: BeadChangesWorld, broken: str
) -> None:
    world.person_notes("Nobody can tell.")

    def fail(*_args: object, **_kwargs: object) -> object:
        raise OSError("unreadable")

    world.monkeypatch.setattr(broken, fail)

    recoveries, finalizers, status = _settle(world)

    assert status == "completed"
    assert recoveries == []
    finalizers.assert_called_once()


def test_a_change_after_the_first_commit_is_too_late(
    world: BeadChangesWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.finalizers.bead_changes import run_has_unread_bead_changes

    world.person_notes("The commit already landed.")
    checked: list[object] = []
    for module in ("run", "execute"):
        monkeypatch.setattr(
            f"sase.monitor.host_completion_{module}.has_any_successful_receipt",
            lambda _artifacts: True,
        )
        monkeypatch.setattr(
            f"sase.monitor.host_completion_{module}.run_has_unread_bead_changes",
            lambda *args, **kwargs: (
                checked.append(args) or run_has_unread_bead_changes(*args, **kwargs)
            ),
        )

    recoveries, _finalizers, status = _settle(world)

    assert status == "completed"
    assert recoveries == []
    assert checked == []


def test_the_follow_up_prompt_explains_the_reason() -> None:
    from sase.monitor.followup_prompt import _host_completion_reason_gloss

    gloss = _host_completion_reason_gloss("unread_bead_changes")

    assert gloss is not None and "read the bead" in gloss
