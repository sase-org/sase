from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sase.dispatch.attention_notices import (
    ATTENTION_NOTICES_SCHEMA_VERSION,
    decide_and_persist_attention_notices,
)

INSTALLATION_ID_PREFIX = "sase_inst_v1_"


def _request_key(request_id: str = "gate-00000001") -> dict[str, Any]:
    return {
        "schema_version": 1,
        "origin_installation_id": f"{INSTALLATION_ID_PREFIX}{'a' * 64}",
        "request_id": request_id,
        "pending_action_prefix": request_id[:8],
    }


def _entry(request_id: str, revision: int, *, state: str = "pending") -> dict[str, Any]:
    return {
        "schema_version": 1,
        "kind": "gate",
        "state": state,
        "request_key": _request_key(request_id),
        "revision": revision,
        "logical_key": None,
        "logical_locator": None,
        "title": "Approve deploy",
        "summary": "please approve",
        "options": [{"schema_version": 1, "id": "approve", "label": "Approve"}],
        "feedback_required": False,
        "question_form": None,
        "preview": None,
        "settled_by_host_label": None,
        "settled_response": None,
    }


def test_no_entries_and_no_existing_ledger_performs_no_write(tmp_path: Path) -> None:
    path = tmp_path / "attention_notices.json"
    to_announce = decide_and_persist_attention_notices([], path=path)
    assert to_announce == []
    assert not path.exists()


def test_new_entry_announces_once_reconnect_suppresses_and_supersede_reannounces(
    tmp_path: Path,
) -> None:
    path = tmp_path / "attention_notices.json"
    entry = _entry("gate-00000001", revision=1)

    first = decide_and_persist_attention_notices([entry], now_unix=100.0, path=path)
    assert [item["request_key"]["request_id"] for item in first] == ["gate-00000001"]
    assert path.is_file()
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["schema_version"] == ATTENTION_NOTICES_SCHEMA_VERSION
    assert len(payload["entries"]) == 1

    # A reconnect re-delivering the identical revision announces nothing.
    second = decide_and_persist_attention_notices([entry], now_unix=101.0, path=path)
    assert second == []

    # A superseded and re-asked request (new revision) announces exactly once.
    superseded = _entry("gate-00000001", revision=2)
    third = decide_and_persist_attention_notices(
        [superseded], now_unix=102.0, path=path
    )
    assert len(third) == 1
    assert third[0]["revision"] == 2


def test_ledger_prunes_stale_entries_outside_retention_window(tmp_path: Path) -> None:
    path = tmp_path / "attention_notices.json"
    entry = _entry("gate-00000001", revision=1)
    decide_and_persist_attention_notices(
        [entry], retention_window_seconds=10.0, now_unix=100.0, path=path
    )

    # The request is no longer projected (settled/expired/unfollowed) and
    # has aged past the retention window: it is pruned from the ledger.
    decide_and_persist_attention_notices(
        [], retention_window_seconds=10.0, now_unix=200.0, path=path
    )
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["entries"] == []


def test_semantic_repeat_with_new_revision_announces_nothing(tmp_path: Path) -> None:
    path = tmp_path / "attention_notices.json"
    digest = "d" * 64

    first = decide_and_persist_attention_notices(
        [_entry("gate-00000001", revision=1)],
        semantic_digests=[digest],
        now_unix=100.0,
        path=path,
    )
    assert len(first) == 1

    # A corroboration-only refresh carries a new raw revision but the same
    # semantic digest: it announces nothing while adopting the new revision.
    plus_one = _entry("gate-00000001", revision=2)
    plus_one["summary"] = "please approve [+1]"
    second = decide_and_persist_attention_notices(
        [plus_one],
        semantic_digests=[digest],
        now_unix=101.0,
        path=path,
    )
    assert second == []
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["entries"][0]["announced_revision"] == 2
    baselines = payload["semantic_baselines"]
    assert len(baselines) == 1
    baseline = next(iter(baselines.values()))
    assert baseline == {"revision": 2, "digest": digest}


def test_semantic_change_with_new_revision_announces_once(tmp_path: Path) -> None:
    path = tmp_path / "attention_notices.json"

    first = decide_and_persist_attention_notices(
        [_entry("gate-00000001", revision=1)],
        semantic_digests=["d" * 64],
        now_unix=100.0,
        path=path,
    )
    assert len(first) == 1

    edited = _entry("gate-00000001", revision=2)
    edited["summary"] = "a real description edit"
    second = decide_and_persist_attention_notices(
        [edited],
        semantic_digests=["e" * 64],
        now_unix=101.0,
        path=path,
    )
    assert len(second) == 1

    third = decide_and_persist_attention_notices(
        [edited],
        semantic_digests=["e" * 64],
        now_unix=102.0,
        path=path,
    )
    assert third == []


def test_v1_ledger_adopts_baseline_quietly_on_same_revision(tmp_path: Path) -> None:
    path = tmp_path / "attention_notices.json"
    record = {
        "schema_version": 7,
        "request_key": _request_key("gate-00000001"),
        "announced_revision": 1,
        "announced_at_unix_ms": 100_000,
    }
    path.write_text(
        json.dumps({"schema_version": 1, "entries": [record]}), encoding="utf-8"
    )

    # Gaining context is not itself a new event: the same revision adopts its
    # semantic baseline quietly and the file migrates to the versioned format.
    announced = decide_and_persist_attention_notices(
        [_entry("gate-00000001", revision=1)],
        semantic_digests=["d" * 64],
        now_unix=200.0,
        path=path,
    )
    assert announced == []
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["schema_version"] == ATTENTION_NOTICES_SCHEMA_VERSION
    assert payload["entries"][0]["announced_revision"] == 1
    baseline = next(iter(payload["semantic_baselines"].values()))
    assert baseline == {"revision": 1, "digest": "d" * 64}


def test_v1_upgrade_corroboration_only_stays_quiet_via_durable_row(
    tmp_path: Path,
) -> None:
    path = tmp_path / "attention_notices.json"
    record = {
        "schema_version": 7,
        "request_key": _request_key("gate-00000001"),
        "announced_revision": 1,
        "announced_at_unix_ms": 100_000,
    }
    path.write_text(
        json.dumps({"schema_version": 1, "entries": [record]}), encoding="utf-8"
    )
    old_entry = _entry("gate-00000001", revision=1)
    old_json = json.dumps(old_entry, sort_keys=True, separators=(",", ":"))
    prior = {
        f"remote-attention:{_request_key()['origin_installation_id']}:gate-00000001": {
            "semantic_digest": None,
            "entry_json": old_json,
        }
    }

    plus_one = _entry("gate-00000001", revision=2)
    plus_one["summary"] = "please approve [+1]"
    announced = decide_and_persist_attention_notices(
        [plus_one],
        semantic_digests=["d" * 64],
        prior_entries=prior,
        now_unix=200.0,
        path=path,
    )
    assert announced == []
    payload = json.loads(path.read_text(encoding="utf-8"))
    baseline = next(iter(payload["semantic_baselines"].values()))
    assert baseline == {"revision": 2, "digest": "d" * 64}


def test_v1_upgrade_real_edit_announces(tmp_path: Path) -> None:
    path = tmp_path / "attention_notices.json"
    record = {
        "schema_version": 7,
        "request_key": _request_key("gate-00000001"),
        "announced_revision": 1,
        "announced_at_unix_ms": 100_000,
    }
    path.write_text(
        json.dumps({"schema_version": 1, "entries": [record]}), encoding="utf-8"
    )
    old_entry = _entry("gate-00000001", revision=1)
    old_json = json.dumps(old_entry, sort_keys=True, separators=(",", ":"))
    prior = {
        f"remote-attention:{_request_key()['origin_installation_id']}:gate-00000001": {
            "semantic_digest": None,
            "entry_json": old_json,
        }
    }

    edited = _entry("gate-00000001", revision=2)
    edited["summary"] = "a real description edit"
    announced = decide_and_persist_attention_notices(
        [edited],
        semantic_digests=["d" * 64],
        prior_entries=prior,
        now_unix=200.0,
        path=path,
    )
    assert len(announced) == 1


def test_v1_upgrade_without_durable_row_announces_conservatively(
    tmp_path: Path,
) -> None:
    path = tmp_path / "attention_notices.json"
    record = {
        "schema_version": 7,
        "request_key": _request_key("gate-00000001"),
        "announced_revision": 1,
        "announced_at_unix_ms": 100_000,
    }
    path.write_text(
        json.dumps({"schema_version": 1, "entries": [record]}), encoding="utf-8"
    )

    plus_one = _entry("gate-00000001", revision=2)
    plus_one["summary"] = "please approve [+1]"
    announced = decide_and_persist_attention_notices(
        [plus_one],
        semantic_digests=["d" * 64],
        prior_entries={},
        now_unix=200.0,
        path=path,
    )
    assert len(announced) == 1


def test_duplicate_request_ids_on_two_hosts_stay_independent(
    tmp_path: Path,
) -> None:
    path = tmp_path / "attention_notices.json"

    def _host_entry(host_char: str, revision: int) -> dict[str, Any]:
        key = dict(_request_key("gate-00000001"))
        key["origin_installation_id"] = f"{INSTALLATION_ID_PREFIX}{host_char * 64}"
        entry = _entry("gate-00000001", revision)
        entry["request_key"] = key
        return entry

    first = decide_and_persist_attention_notices(
        [_host_entry("a", 1), _host_entry("b", 1)],
        semantic_digests=["d" * 64, "d" * 64],
        now_unix=100.0,
        path=path,
    )
    assert len(first) == 2

    # Repeating only host A announces nothing, and host B's baseline survives.
    second = decide_and_persist_attention_notices(
        [_host_entry("a", 1), _host_entry("b", 1)],
        semantic_digests=["d" * 64, "d" * 64],
        now_unix=101.0,
        path=path,
    )
    assert second == []

    # A quiet corroboration on host B alone stays quiet without host A.
    plus_one_b = _host_entry("b", 2)
    plus_one_b["summary"] = "please approve [+1]"
    third = decide_and_persist_attention_notices(
        [plus_one_b],
        semantic_digests=["d" * 64],
        now_unix=102.0,
        path=path,
    )
    assert third == []
