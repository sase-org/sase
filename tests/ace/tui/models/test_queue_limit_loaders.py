"""Every loader reads the same queue limit, and the same source, from one record."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sase.ace.tui.models._agent_runner_slot_capacity import capacity_record_from_agent
from sase.ace.tui.models._dedup import _merge_agent_fields
from sase.ace.tui.models._loaders._compact_meta_enrichment import (
    enrich_agent_from_compact_meta,
)
from sase.ace.tui.models._loaders._meta_enrichment import (
    enrich_agent_from_meta,
    enrich_agent_from_meta_wire,
)
from sase.ace.tui.models._multiplier_budget import member_list_budget
from sase.ace.tui.models.agent import Agent
from sase.core.agent_scan_facade import scan_agent_artifacts, scan_agent_artifacts_list
from tests.ace.tui.widgets._agent_display_helpers import make_agent

_SHARE = {"role": "worker", "queue_capacity_multiplier": 0.75}
_UNITS = {"role": "worker", "queue_capacity": 16}
_ASKED = {"slot_requested_at": "2026-07-12T12:00:00Z"}
_FROM_ROLE = {"queue_capacity_from_role": True}
_NONE = (None, None, None)


def _loaded(
    tmp_path: Path,
    meta: dict[str, Any],
    waiting: dict[str, Any] | None,
    status: str = "STARTING",
) -> list[Agent]:
    """Return one row from each loader for the same directory."""
    directory = tmp_path / "proj" / "artifacts" / "ace-run" / "20261229120000"
    directory.mkdir(parents=True)
    (directory / "agent_meta.json").write_text(json.dumps({"pid": 1, **meta}), "utf-8")
    if waiting is not None:
        (directory / "waiting.json").write_text(json.dumps(waiting), "utf-8")
    (full,) = scan_agent_artifacts(tmp_path).records
    (compact,) = scan_agent_artifacts_list(tmp_path).records
    rows = [make_agent(status=status) for _ in range(3)]
    enrich_agent_from_meta(rows[0], str(directory))
    enrich_agent_from_meta_wire(rows[1], full.agent_meta, full.waiting, None)
    enrich_agent_from_compact_meta(rows[2], compact.meta, compact.waiting, None)
    return rows


@pytest.mark.parametrize(
    ("meta", "waiting", "limit"),
    [
        # A running turn, and one that waits on something else.
        ({"role_capacity": _SHARE}, None, (None, 0.75, "worker")),
        ({"role_capacity": _UNITS}, None, (16, None, "worker")),
        (
            {"role_capacity": _SHARE},
            {"waiting_for": ["dep"]},
            (None, 0.75, "worker"),
        ),
        # A typed limit wins over the role's, before and after the wait.
        (
            {"role_capacity": _SHARE, "queue_capacity": 8},
            {"waiting_for": ["dep"]},
            (8, None, None),
        ),
        (
            {"role_capacity": _UNITS, "queue_capacity_multiplier": 0.5},
            None,
            (None, 0.5, None),
        ),
        # In the queue, the marker has the current value and says who set it.
        (
            {"role_capacity": _SHARE, "agent_role": "worker"},
            {
                **_ASKED,
                **_FROM_ROLE,
                "queue_capacity": 8,
                "queue_capacity_explicit": True,
            },
            (8, None, "worker"),
        ),
        (
            {"role_capacity": _SHARE},
            {**_ASKED, "queue_capacity_multiplier": 0.75},
            (None, 0.75, None),
        ),
        # An older agent recorded only its role.
        (
            {"agent_role": "review_2"},
            {**_ASKED, **_FROM_ROLE, "queue_capacity_multiplier": 0.75},
            (None, 0.75, "review_2"),
        ),
        ({"agent_role": "worker"}, None, _NONE),
        ({"role_capacity": {"role": "worker", "queue_capacity": 0}}, None, _NONE),
        # The role lost its limit while the turn was queued.
        ({"role_capacity": _SHARE}, dict(_ASKED), _NONE),
    ],
)
def test_the_loaders_agree_on_a_limit_and_its_source(
    tmp_path: Path,
    meta: dict[str, Any],
    waiting: dict[str, Any] | None,
    limit: tuple[int | None, float | None, str | None],
) -> None:
    for row in _loaded(tmp_path, meta, waiting):
        assert (
            row.queue_capacity,
            row.queue_capacity_multiplier,
            row.queue_capacity_role,
        ) == limit
        assert row.wait_runners == row.queue_capacity


def test_an_implicit_zero_is_no_limit_anywhere(tmp_path: Path) -> None:
    marker = {**_ASKED, "queue_capacity": 0, "queue_capacity_explicit": False}
    for row in _loaded(tmp_path, {"role_capacity": _SHARE}, marker):
        assert row.queue_capacity_role is None
        assert row.queue_capacity_multiplier is None
        assert not row.queue_capacity_explicit
        assert member_list_budget(row) is None


def test_the_source_survives_a_merge_and_reaches_rust() -> None:
    source, target = make_agent(), make_agent()
    source.set_queue_capacity(None, multiplier=0.75, role="worker")
    _merge_agent_fields(target, source)
    assert (target.queue_capacity_multiplier, target.queue_capacity_role) == (
        0.75,
        "worker",
    )
    assert capacity_record_from_agent(target, {})["queue_capacity_from_role"] is True
    target.set_queue_capacity(None, multiplier=0.75)
    assert target.queue_capacity_role is None
    assert "queue_capacity_from_role" not in capacity_record_from_agent(target, {})


@pytest.mark.parametrize("status", ["DONE", "FAILED"])
@pytest.mark.parametrize("units", [None, 16])
def test_a_finished_member_lists_only_a_typed_limit(
    status: str, units: int | None
) -> None:
    row = make_agent(status=status, runner_effective_limit=32.0)
    share = None if units is not None else 0.75
    row.set_queue_capacity(units, explicit=True, multiplier=share, role="worker")
    assert member_list_budget(row) is None
    row.set_queue_capacity(units, explicit=True, multiplier=share)
    assert member_list_budget(row) == ("c24*" if units is None else "c16")
