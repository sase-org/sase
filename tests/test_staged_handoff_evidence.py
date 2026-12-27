"""Which saved files prove that a held handoff can start again."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from sase.agent.staged_handoff import (
    STAGED_HANDOFF_FILENAME,
    STAGED_HANDOFF_RECEIPT_FILENAME,
    STAGED_HANDOFF_RESPONSE_FILENAME,
)
from sase.agent.staged_handoff_evidence import (
    adopted_refs,
    adopted_since_failure,
    handoff_effect_started,
    repairable_handoff,
)
from sase.axe.staged_handoff_notifications import held_handoff_remedy
from tests._held_handoff_helpers import (
    AGENT_NAME,
    OTHER_STAGED_ID,
    STAGED_ID,
    held_origin,
    read_json,
    write_receipt,
    write_successor,
)


def _repairable(origin: Path) -> bool:
    return repairable_handoff(origin, read_json(origin / "done.json")) is not None


@pytest.mark.parametrize("kind", ["monitor", "gate"])
def test_a_complete_held_handoff_is_repairable(tmp_path: Path, kind: str) -> None:
    origin = held_origin(tmp_path, kind)

    held = repairable_handoff(origin, read_json(origin / "done.json"))

    assert held is not None
    assert (held.staged_id, held.kind) == (STAGED_ID, kind)
    assert "cut_off_age_seconds" in held.reason


def test_a_delivery_needs_its_recorded_successor(tmp_path: Path) -> None:
    origin = held_origin(tmp_path, "pipe")
    assert not _repairable(origin)

    write_successor(tmp_path, origin)
    assert _repairable(origin)


def _other_receipt(origin: Path) -> None:
    path = origin / STAGED_HANDOFF_RECEIPT_FILENAME
    path.write_text(
        json.dumps({**read_json(path), "staged_id": OTHER_STAGED_ID}), encoding="utf-8"
    )


def _malformed_stage(origin: Path) -> None:
    (origin / STAGED_HANDOFF_FILENAME).write_text("{", encoding="utf-8")


def _later_failure(origin: Path) -> None:
    write_receipt(origin, reason="staged monitor launch failed: something newer")


def _finalizer_hold(origin: Path) -> None:
    write_receipt(origin, reason="commit finalizer did not settle")


def _missing_member(origin: Path) -> None:
    payload = read_json(origin / STAGED_HANDOFF_FILENAME)["payload"]
    (Path(payload["member_artifacts_dir"]) / "staged_monitor_launch.json").unlink()


@pytest.mark.parametrize(
    "damage",
    [
        lambda origin: (origin / STAGED_HANDOFF_FILENAME).unlink(),
        lambda origin: (origin / STAGED_HANDOFF_RECEIPT_FILENAME).unlink(),
        lambda origin: (origin / STAGED_HANDOFF_RESPONSE_FILENAME).unlink(),
        lambda origin: write_receipt(origin, outcome="adopted"),
        _other_receipt,
        _malformed_stage,
        _later_failure,
        _finalizer_hold,
        _missing_member,
    ],
)
def test_anything_less_is_not_repairable(
    tmp_path: Path, damage: Callable[[Path], object]
) -> None:
    origin = held_origin(tmp_path)
    assert _repairable(origin)

    damage(origin)

    assert not _repairable(origin)


def test_adoption_counts_only_for_its_stage_and_after_the_failure(
    tmp_path: Path,
) -> None:
    origin = held_origin(tmp_path)
    done = read_json(origin / "done.json")
    assert adopted_refs(origin, STAGED_ID) is None
    assert not adopted_since_failure(origin, done)

    write_receipt(
        origin,
        outcome="adopted",
        refs={"monitor_id": "m"},
        adopted_at="2026-12-27T12:58:00Z",
    )
    assert adopted_refs(origin, STAGED_ID) == {"monitor_id": "m"}
    assert adopted_refs(origin, OTHER_STAGED_ID) is None
    assert adopted_since_failure(origin, done)

    # The handoff had worked before the runner failed for another reason.
    write_receipt(origin, outcome="adopted", adopted_at="2026-12-27T02:40:00Z")
    assert not adopted_since_failure(origin, done)


@pytest.mark.parametrize(
    ("state", "updates", "started"),
    [
        ("prepared", {}, False),
        ("created", {}, False),
        ("submitted", {}, False),
        ("submitted", {"launch_pid": 4242}, True),
        ("started", {}, True),
        ("terminal", {}, True),
    ],
)
def test_a_successor_launch_needs_proof(
    tmp_path: Path, state: str, updates: dict[str, int], started: bool
) -> None:
    origin = held_origin(tmp_path, "pipe")
    write_successor(tmp_path, origin, delivery_state=state, updates=updates)

    assert handoff_effect_started(origin, STAGED_ID) is started
    assert not handoff_effect_started(origin, OTHER_STAGED_ID)


def test_the_remedy_names_a_retry_or_a_salvage(tmp_path: Path) -> None:
    origin = held_origin(tmp_path)
    remedy = held_handoff_remedy(str(origin))
    assert remedy is not None and f"sase agent readopt {AGENT_NAME}" in remedy

    _malformed_stage(origin)
    salvage = held_handoff_remedy(str(origin))
    assert salvage is not None and "Salvage" in salvage and "readopt" not in salvage

    (origin / STAGED_HANDOFF_RECEIPT_FILENAME).unlink()
    assert held_handoff_remedy(str(origin)) is None
