"""Standing-cause memory for axe error digests: one row per cause."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from sase.axe.state import (
    append_error,
    mark_error_digest_sent,
    rotate_error_interval,
)
from sase.core.time import get_timezone
from sase.notifications.senders import notify_axe_error_digest
from sase.notifications.store import (
    load_notifications,
    mark_dismissed,
)

import sase.axe._state_scheduler as sched
import sase.axe._state_scheduler_shared as sched_shared
import sase.notifications.store as notification_store


@pytest.fixture
def isolated_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate axe state, the notification store, and error accounting."""
    state_dir = tmp_path / ".sase" / "axe"
    notifications_dir = tmp_path / "notifications"
    sched_shared.pending_write_failures = 0
    sched_shared.pending_corrupt_files = 0
    del sched_shared.pending_increments[:]
    sched_shared.pending_overflow = 0
    sched_shared.logged_kinds.clear()
    monkeypatch.setattr("sase.axe.state.axe_state_dir", lambda: state_dir)
    monkeypatch.setattr(notification_store, "NOTIFICATIONS_DIR", str(notifications_dir))
    monkeypatch.setattr(notification_store, "NOTIFICATIONS_FILE", None)
    yield state_dir
    sched_shared.pending_write_failures = 0
    sched_shared.pending_corrupt_files = 0
    del sched_shared.pending_increments[:]
    sched_shared.pending_overflow = 0
    sched_shared.logged_kinds.clear()


def _error(
    job: str,
    text: str,
    *,
    routine: str = "axe",
    timestamp: str = "2026-11-19T10:00:00-05:00",
    signature: str | None = None,
) -> dict:
    entry = {
        "timestamp": timestamp,
        "lumberjack": routine,
        "job": job,
        "error": text,
        "traceback": "tb",
    }
    if signature is not None:
        entry["failure_signature"] = signature
    return entry


def _hour(base: datetime, hour: int) -> str:
    return (base + timedelta(hours=hour)).isoformat()


def _run_one_interval(base: datetime, hour: int, *errors: dict) -> dict:
    for error in errors:
        append_error(error)
    with patch("sase.axe.state.get_timestamp", return_value=_hour(base, hour + 1)):
        pending = rotate_error_interval()
    assert len(pending) == 1
    record = pending[0]
    notify_axe_error_digest(record=record)
    interval_id = record.get("interval_id")
    assert isinstance(interval_id, str)
    mark_error_digest_sent(interval_id)
    return record


def test_thirteen_hourly_intervals_open_one_row_with_twelve_plus_ones(
    isolated_state: Path,
) -> None:
    base = datetime(2026, 11, 19, 10, 0, tzinfo=get_timezone())
    for hour in range(13):
        _run_one_interval(
            base,
            hour,
            _error(
                "agent_publication",
                f"storm failure {hour}",
                timestamp=_hour(base, hour),
                signature="storm",
            ),
        )
    rows = load_notifications(include_dismissed=True)
    assert len(rows) == 1
    assert rows[0].sender == "axe"
    assert rows[0].plus_one_count == 12


def test_dismissed_standing_row_stays_dismissed_without_plus_one(
    isolated_state: Path,
) -> None:
    base = datetime(2026, 11, 19, 10, 0, tzinfo=get_timezone())
    _run_one_interval(
        base,
        0,
        _error(
            "agent_publication", "storm", timestamp=_hour(base, 0), signature="storm"
        ),
    )
    rows = load_notifications(include_dismissed=True)
    assert len(rows) == 1
    assert mark_dismissed(rows[0].id)
    dismissed = load_notifications(include_dismissed=True)[0]
    assert dismissed.dismissed
    before = dismissed.plus_one_count
    _run_one_interval(
        base,
        1,
        _error(
            "agent_publication", "storm", timestamp=_hour(base, 1), signature="storm"
        ),
    )
    after = load_notifications(include_dismissed=True)
    assert len(after) == 1
    assert after[0].dismissed
    assert after[0].plus_one_count == before


def test_new_cause_beside_standing_cause_opens_exactly_one_new_row(
    isolated_state: Path,
) -> None:
    base = datetime(2026, 11, 19, 10, 0, tzinfo=get_timezone())
    _run_one_interval(
        base,
        0,
        _error(
            "agent_publication", "storm", timestamp=_hour(base, 0), signature="storm"
        ),
    )
    _run_one_interval(
        base,
        1,
        _error(
            "agent_publication", "storm", timestamp=_hour(base, 1), signature="storm"
        ),
        _error("housekeeping", "disk full", timestamp=_hour(base, 1), signature="disk"),
    )
    rows = load_notifications(include_dismissed=True)
    assert len(rows) == 2
    assert "(1 new)" in rows[1].notes[0]


def test_corrupt_standing_state_falls_back_to_a_fresh_row(
    isolated_state: Path,
) -> None:
    from sase.axe.error_digest_standing import _standing_state_path

    base = datetime(2026, 11, 19, 10, 0, tzinfo=get_timezone())
    _run_one_interval(
        base,
        0,
        _error(
            "agent_publication", "storm", timestamp=_hour(base, 0), signature="storm"
        ),
    )
    _standing_state_path().write_text("{not json", encoding="utf-8")
    _run_one_interval(
        base,
        1,
        _error(
            "agent_publication", "storm", timestamp=_hour(base, 1), signature="storm"
        ),
    )
    rows = load_notifications(include_dismissed=True)
    assert len(rows) == 2


def test_chop_counts_stay_truthful_across_standing_intervals(
    isolated_state: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import importlib
    import json

    from tests._axe_chop_output_contract_helpers import (
        _isolate_chop_result_file,  # noqa: F401 (registers result-file isolation)
        _write_context,
    )

    script = importlib.import_module("sase.scripts.sase_chop_error_digest")
    base = datetime(2026, 11, 19, 10, 0, tzinfo=get_timezone())

    def _run_chop() -> dict:
        result_path = tmp_path / "result.json"
        context_path = _write_context(tmp_path, result_path)
        monkeypatch.setattr(
            "sys.argv",
            ["sase_chop_error_digest", "--context", str(context_path)],
        )
        script.main()
        return json.loads(result_path.read_text(encoding="utf-8"))

    append_error(
        _error(
            "agent_publication", "storm", timestamp=_hour(base, 0), signature="storm"
        )
    )
    append_error(
        _error(
            "agent_publication", "storm", timestamp=_hour(base, 0), signature="storm"
        )
    )
    first = _run_chop()
    assert first["counters"] == {
        "causes": 1,
        "errors_total": 2,
        "notified": 1,
        "pruned": 0,
    }
    append_error(
        _error(
            "agent_publication", "storm", timestamp=_hour(base, 1), signature="storm"
        )
    )
    second = _run_chop()
    assert second["counters"] == {
        "causes": 1,
        "errors_total": 1,
        "notified": 1,
        "pruned": 0,
    }
    rows = load_notifications(include_dismissed=True)
    assert len(rows) == 1
    assert rows[0].plus_one_count == 1


def test_first_interval_with_all_new_causes_keeps_the_truthful_note(
    isolated_state: Path,
) -> None:
    base = datetime(2026, 11, 19, 10, 0, tzinfo=get_timezone())
    _run_one_interval(
        base,
        0,
        _error(
            "agent_publication", "storm", timestamp=_hour(base, 0), signature="storm"
        ),
        _error("housekeeping", "disk full", timestamp=_hour(base, 0), signature="disk"),
    )
    rows = load_notifications(include_dismissed=True)
    assert len(rows) == 1
    assert rows[0].notes[0].startswith("2 errors from 2 causes since ")
    assert "new" not in rows[0].notes[0]
