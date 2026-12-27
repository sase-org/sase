"""Tests for worker-safe agent directive persistence helpers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from sase.ace.tui.actions.agents._directive_persistence import (
    AgentDirectivePersistenceSpec,
    AgentMetaPatch,
    AgentTribeStorePatch,
    persist_agent_directive_update,
    wait_meta_patch_for_token,
    waiting_marker_patch_for_token,
)
from sase.ace.tui.models.agent import AgentType
from sase.core.agent_tribe import InvalidTribeError
from sase.history.prompt_store import (
    PromptEntry,
    load_prompt_history,
    save_prompt_history,
)
from sase.ops.commands._agent_directive import persist_directive_from_payload
from sase.macro.directive_edit import (
    PromptWaitDirective,
    set_prompt_name,
    set_prompt_wait,
)


def _entry(text: str, timestamp: str) -> PromptEntry:
    return PromptEntry(text=text, timestamp=timestamp, last_used=timestamp)


def test_persist_agent_directive_update_rewrites_prompt_artifacts_and_history(
    tmp_path: Path,
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    old_prompt = "%id:old\nDo work"
    new_prompt = "%id:new\nDo work"
    (artifacts / "raw_prompt.md").write_text(old_prompt, encoding="utf-8")
    (artifacts / "submitted_prompt.md").write_text(old_prompt, encoding="utf-8")
    history_file = tmp_path / "prompt_history.json"

    with patch("sase.history.prompt_store._PROMPT_HISTORY_FILE", history_file):
        save_prompt_history([_entry(old_prompt, "260601_000000")])
        result = persist_agent_directive_update(
            AgentDirectivePersistenceSpec(
                artifacts_dir=artifacts,
                prompt_mutator=lambda prompt: set_prompt_name(prompt, "new"),
                meta_patch=AgentMetaPatch(set_values={"name": "new"}),
            )
        )

        assert result.raw_prompt_updated is True
        assert result.submitted_prompt_updated is True
        assert result.history_rewrites == 1
        assert (artifacts / "raw_prompt.md").read_text(encoding="utf-8") == new_prompt
        assert (artifacts / "submitted_prompt.md").read_text(
            encoding="utf-8"
        ) == new_prompt
        assert [entry.text for entry in load_prompt_history()] == [new_prompt]
        assert json.loads((artifacts / "agent_meta.json").read_text())["name"] == "new"


def test_persist_agent_directive_update_leaves_diverged_submitted_prompt(
    tmp_path: Path,
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "raw_prompt.md").write_text("%id:old\nDo work", encoding="utf-8")
    (artifacts / "submitted_prompt.md").write_text("historical", encoding="utf-8")

    result = persist_agent_directive_update(
        AgentDirectivePersistenceSpec(
            artifacts_dir=artifacts,
            prompt_mutator=lambda prompt: set_prompt_name(prompt, "new"),
        )
    )

    assert result.submitted_prompt_updated is False
    assert (artifacts / "submitted_prompt.md").read_text(encoding="utf-8") == (
        "historical"
    )


def test_persist_agent_directive_update_finishes_when_history_is_corrupt(
    tmp_path: Path,
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    old_prompt = "%id:old\nDo work"
    new_prompt = "%id:new\nDo work"
    (artifacts / "raw_prompt.md").write_text(old_prompt, encoding="utf-8")
    history_file = tmp_path / "prompt_history.json"
    history_dir = tmp_path / "prompt_history"
    history_dir.mkdir()
    (history_dir / "2606.json").write_text("{", encoding="utf-8")

    with patch("sase.history.prompt_store._PROMPT_HISTORY_FILE", history_file):
        result = persist_agent_directive_update(
            AgentDirectivePersistenceSpec(
                artifacts_dir=artifacts,
                prompt_mutator=lambda prompt: set_prompt_name(prompt, "new"),
                meta_patch=AgentMetaPatch(set_values={"name": "new"}),
            )
        )

    assert result.raw_prompt_updated is True
    assert result.history_rewrites == 0
    assert result.meta_updated is True
    assert (artifacts / "raw_prompt.md").read_text(encoding="utf-8") == new_prompt
    assert json.loads((artifacts / "agent_meta.json").read_text())["name"] == "new"


def test_agent_meta_edit_migrates_legacy_tag_to_tribe(tmp_path: Path) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "agent_meta.json").write_text(
        json.dumps({"tag": "legacy", "name": "old"}),
        encoding="utf-8",
    )

    result = persist_agent_directive_update(
        AgentDirectivePersistenceSpec(
            artifacts_dir=artifacts,
            meta_patch=AgentMetaPatch(set_values={"name": "new"}),
        )
    )

    assert result.meta_updated is True
    assert json.loads((artifacts / "agent_meta.json").read_text()) == {
        "tribe": "legacy",
        "name": "new",
    }


def test_persist_agent_directive_update_writes_waiting_marker_and_meta(
    tmp_path: Path,
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "raw_prompt.md").write_text("%w:old\nDo work", encoding="utf-8")
    (artifacts / "agent_meta.json").write_text(
        json.dumps(
            {
                "wait_for": ["old"],
                "wait_for_hoods": ["old-hood"],
                "wait_duration": 300.0,
            }
        ),
        encoding="utf-8",
    )

    result = persist_agent_directive_update(
        AgentDirectivePersistenceSpec(
            artifacts_dir=artifacts,
            prompt_mutator=lambda prompt: set_prompt_wait(
                prompt,
                PromptWaitDirective(agents=("dep",), hoods=("sase-11l",)),
            ),
            meta_patch=AgentMetaPatch(
                set_values={"wait_for": ["dep"], "wait_for_hoods": ["sase-11l"]},
                remove_keys=(
                    "wait_for",
                    "wait_for_hoods",
                    "wait_duration",
                    "wait_until",
                ),
            ),
            waiting_marker=waiting_marker_patch_for_token(
                wait_names=("dep",),
                wait_hoods=("sase-11l",),
            ),
        )
    )

    assert result.raw_prompt_updated is True
    assert result.meta_updated is True
    assert result.waiting_updated is True
    assert (artifacts / "raw_prompt.md").read_text(encoding="utf-8") == (
        "%wait(dep)\n%wait(hood=sase-11l)\nDo work"
    )
    assert json.loads((artifacts / "agent_meta.json").read_text()) == {
        "wait_for": ["dep"],
        "wait_for_hoods": ["sase-11l"],
    }
    waiting = json.loads((artifacts / "waiting.json").read_text())
    assert waiting["waiting_for"] == ["dep"]
    assert waiting["wait_for_hoods"] == ["sase-11l"]


def test_waiting_marker_edit_drops_the_release_of_the_old_dependencies(
    tmp_path: Path,
) -> None:
    waiting = {
        "waiting_for": ["old"],
        "wait_duration": 300,
        "wait_until": "2026-07-25T12:05:00+00:00",
        "dependency_release": {"released_at": 1784980800.0, "source": "ready_json"},
    }
    (tmp_path / "waiting.json").write_text(json.dumps(waiting), encoding="utf-8")

    persist_agent_directive_update(
        AgentDirectivePersistenceSpec(
            artifacts_dir=tmp_path,
            waiting_marker=waiting_marker_patch_for_token(wait_names=("new",)),
        )
    )

    edited = json.loads((tmp_path / "waiting.json").read_text())
    assert edited["waiting_for"] == ["new"]
    assert not {"dependency_release", "wait_until", "wait_duration"} & set(edited)


def test_waiting_marker_edit_preserves_priority_unless_explicitly_updated(
    tmp_path: Path,
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "waiting.json").write_text(
        json.dumps(
            {
                "waiting_for": ["old"],
                "wait_priority": 20,
                "wait_priority_explicit": True,
                "queue_weight": 0.25,
                "queue_weight_explicit": True,
                "slot_requested_at": "2026-07-25T12:00:00Z",
            }
        ),
        encoding="utf-8",
    )

    persist_agent_directive_update(
        AgentDirectivePersistenceSpec(
            artifacts_dir=artifacts,
            waiting_marker=waiting_marker_patch_for_token(
                wait_names=("new",),
                update_wait_runners=True,
                wait_runners=0,
            ),
        )
    )

    waiting = json.loads((artifacts / "waiting.json").read_text())
    assert waiting["waiting_for"] == ["new"]
    assert waiting["queue_capacity"] == 0
    assert waiting["queue_capacity_explicit"] is True
    assert "wait_runners" not in waiting
    assert "wait_runners_explicit" not in waiting
    assert waiting["wait_priority"] == 20
    assert waiting["wait_priority_explicit"] is True
    assert waiting["queue_weight"] == 0.25
    assert waiting["queue_weight_explicit"] is True
    assert waiting["slot_requested_at"] == "2026-07-25T12:00:00Z"


def test_waiting_marker_and_meta_priority_can_be_set_and_unset(
    tmp_path: Path,
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "agent_meta.json").write_text("{}\n", encoding="utf-8")
    (artifacts / "waiting.json").write_text(
        json.dumps({"waiting_for": []}),
        encoding="utf-8",
    )

    persist_agent_directive_update(
        AgentDirectivePersistenceSpec(
            artifacts_dir=artifacts,
            meta_patch=wait_meta_patch_for_token(
                update_wait_priority=True,
                wait_priority=20,
            ),
            waiting_marker=waiting_marker_patch_for_token(
                update_wait_priority=True,
                wait_priority=20,
            ),
        )
    )
    assert (
        json.loads((artifacts / "agent_meta.json").read_text())["wait_priority"] == 20
    )
    waiting = json.loads((artifacts / "waiting.json").read_text())
    assert waiting["wait_priority"] == 20
    assert waiting["wait_priority_explicit"] is True

    persist_agent_directive_update(
        AgentDirectivePersistenceSpec(
            artifacts_dir=artifacts,
            meta_patch=wait_meta_patch_for_token(update_wait_priority=True),
            waiting_marker=waiting_marker_patch_for_token(
                update_wait_priority=True,
            ),
        )
    )
    assert "wait_priority" not in json.loads(
        (artifacts / "agent_meta.json").read_text()
    )
    waiting = json.loads((artifacts / "waiting.json").read_text())
    assert "wait_priority" not in waiting
    assert waiting["wait_priority_explicit"] is False


def test_waiting_marker_and_meta_queue_weight_can_be_set_and_unset(
    tmp_path: Path,
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "agent_meta.json").write_text("{}\n", encoding="utf-8")
    (artifacts / "waiting.json").write_text(
        json.dumps(
            {
                "waiting_for": [],
                "queue_weight": 1.0,
                "queue_weight_explicit": False,
                "slot_requested_at": "2026-07-25T12:00:00Z",
            }
        ),
        encoding="utf-8",
    )

    persist_agent_directive_update(
        AgentDirectivePersistenceSpec(
            artifacts_dir=artifacts,
            meta_patch=wait_meta_patch_for_token(
                update_queue_weight=True,
                queue_weight=0.25,
                queue_weight_explicit=True,
            ),
            waiting_marker=waiting_marker_patch_for_token(
                update_queue_weight=True,
                queue_weight=0.25,
                queue_weight_explicit=True,
            ),
        )
    )
    meta = json.loads((artifacts / "agent_meta.json").read_text())
    assert meta["queue_weight"] == 0.25
    assert meta["queue_weight_explicit"] is True
    waiting = json.loads((artifacts / "waiting.json").read_text())
    assert waiting["queue_weight"] == 0.25
    assert waiting["queue_weight_explicit"] is True
    assert waiting["slot_requested_at"] == "2026-07-25T12:00:00Z"

    persist_agent_directive_update(
        AgentDirectivePersistenceSpec(
            artifacts_dir=artifacts,
            meta_patch=wait_meta_patch_for_token(update_queue_weight=True),
            waiting_marker=waiting_marker_patch_for_token(update_queue_weight=True),
        )
    )
    meta = json.loads((artifacts / "agent_meta.json").read_text())
    assert "queue_weight" not in meta
    assert "queue_weight_explicit" not in meta
    waiting = json.loads((artifacts / "waiting.json").read_text())
    assert "queue_weight" not in waiting
    assert waiting["queue_weight_explicit"] is False


def test_persist_binds_new_turn_targets_once(tmp_path: Path) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    existing = {
        "requested": "kept",
        "name": "kept--gate",
        "target": "turn",
        "turn_name": "kept--gate",
    }
    (artifacts / "agent_meta.json").write_text(
        json.dumps({"wait_for": ["kept"], "wait_for_artifacts": [existing]}),
        encoding="utf-8",
    )
    (artifacts / "waiting.json").write_text(
        json.dumps({"waiting_for": ["kept"], "wait_for_artifacts": [existing]}),
        encoding="utf-8",
    )
    bound = {
        "requested": "16h",
        "name": "16h--gate",
        "target": "turn",
        "turn_name": "16h--gate",
    }

    class _Binding:
        identity_record = bound

    def _bind(
        reference: str,
        *,
        requested_target: str | None = None,
        waiter_artifact_dir: Any = None,
        index: Any = None,
    ) -> _Binding:
        assert requested_target == "turn"
        assert "16h" in reference
        return _Binding()

    with patch(
        "sase.agent.wait_target_binding.bind_wait_target",
        side_effect=_bind,
    ) as mocked:
        persist_agent_directive_update(
            AgentDirectivePersistenceSpec(
                artifacts_dir=artifacts,
                meta_patch=wait_meta_patch_for_token(wait_names=("kept", "16h")),
                waiting_marker=waiting_marker_patch_for_token(
                    wait_names=("kept", "16h"),
                    turn_target_agents=("kept", "16h"),
                ),
            )
        )
        assert mocked.call_count == 1

    meta = json.loads((artifacts / "agent_meta.json").read_text())
    waiting = json.loads((artifacts / "waiting.json").read_text())
    assert existing in meta["wait_for_artifacts"]
    assert bound in meta["wait_for_artifacts"]
    assert existing in waiting["wait_for_artifacts"]
    assert bound in waiting["wait_for_artifacts"]


def test_persist_agent_directive_update_sets_and_unsets_tribe_store(
    tmp_path: Path,
) -> None:
    tribes_file = tmp_path / "agent_tribes.json"
    sentinel_artifacts = tmp_path / "missing-artifacts"
    identity = (AgentType.WORKFLOW, "cl", "260601000000")
    with patch("sase.ace.agent_tribes._AGENT_TRIBES_FILE", tribes_file):
        set_result = persist_agent_directive_update(
            AgentDirectivePersistenceSpec(
                artifacts_dir=sentinel_artifacts,
                tribe_patch=AgentTribeStorePatch(identity=identity, tribe="review"),
            )
        )
        unset_result = persist_agent_directive_update(
            AgentDirectivePersistenceSpec(
                artifacts_dir=sentinel_artifacts,
                tribe_patch=AgentTribeStorePatch(identity=identity, tribe=None),
            )
        )

    assert set_result.tribe_updated is True
    assert unset_result.tribe_updated is True
    assert json.loads(tribes_file.read_text()) == []
    assert not sentinel_artifacts.exists()
    assert not (sentinel_artifacts / ".agent_directive_persistence.lock").exists()


def test_persist_directive_payload_resolves_job_alias_before_writes(
    tmp_path: Path,
) -> None:
    tribes_file = tmp_path / "agent_tribes.json"
    artifacts = tmp_path / "artifacts" / "ace-run" / "20260506120000"
    artifacts.mkdir(parents=True)
    (artifacts / "raw_prompt.md").write_text("%id:worker\nDo work", encoding="utf-8")
    (artifacts / "agent_meta.json").write_text(
        json.dumps({"name": "worker"}),
        encoding="utf-8",
    )
    identity = [AgentType.RUNNING, "fix-bug", "20260506120000"]

    with (
        patch("sase.ace.agent_tribes._AGENT_TRIBES_FILE", tribes_file),
        patch("sase.config.inventory.discover_layer_inputs", return_value=[]),
    ):
        result = persist_directive_from_payload(
            {
                "prompt": {"kind": "set_tribe", "tribe": "job"},
                "meta_set": {"tribe": "job"},
                "tribe": {"identity": identity, "tribe": "job"},
            },
            artifacts_dir=str(artifacts),
        )

    assert result.raw_prompt_updated is True
    assert (artifacts / "raw_prompt.md").read_text(encoding="utf-8") == (
        "%id(worker, tribe=chop)\nDo work"
    )
    assert json.loads((artifacts / "agent_meta.json").read_text())["tribe"] == "chop"
    assert json.loads(tribes_file.read_text()) == [
        {"id": ["run", "fix-bug", "20260506120000"], "tribe": "chop"}
    ]


def test_persist_directive_set_queue_preserves_zero_weight(tmp_path: Path) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "raw_prompt.md").write_text("%q(w=0)\nDo work", encoding="utf-8")

    result = persist_directive_from_payload(
        {
            "prompt": {
                "kind": "set_queue",
                "capacity": 3,
                "priority": 1,
                "weight": 0.0,
            }
        },
        artifacts_dir=str(artifacts),
    )

    assert result.raw_prompt_updated is True
    assert (artifacts / "raw_prompt.md").read_text(encoding="utf-8") == (
        "%queue(capacity=3, priority=1, weight=0)\nDo work"
    )


def test_persist_directive_set_wait_preserves_zero_weight(tmp_path: Path) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "raw_prompt.md").write_text("%q(w=0)\nDo work", encoding="utf-8")

    result = persist_directive_from_payload(
        {"prompt": {"kind": "set_wait", "wait": {"weight": 0.0}}},
        artifacts_dir=str(artifacts),
    )

    assert result.raw_prompt_updated is True
    assert (artifacts / "raw_prompt.md").read_text(encoding="utf-8") == (
        "%queue(weight=0)\nDo work"
    )


def test_clan_record_set_then_unset_round_trip(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from sase.core.agent_clan_record import load_clan_record
    from sase.ops.commands._agent_directive import _persist_directive_with_clan_records

    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    missing_dir = tmp_path / "missing-artifacts"

    _, applied = _persist_directive_with_clan_records(
        {"clan_record": {"clan": "research", "generation": "g1", "tribe": "study"}},
        artifacts_dir=str(missing_dir),
    )
    assert applied == [{"clan": "research", "generation": "g1", "changed": True}]
    record = load_clan_record("research", strict=True)
    assert record is not None
    attribute = record["generations"]["g1"]["tribe"]
    assert attribute["value"] == "study"
    assert attribute["source"] == "edited"
    assert attribute["source_identity"] == "tui"
    # A record-only edit never creates the placeholder artifacts directory.
    assert not missing_dir.exists()

    _, unset = _persist_directive_with_clan_records(
        {"clan_record": {"clan": "research", "generation": "g1", "tribe": None}},
        artifacts_dir=str(missing_dir),
    )
    assert unset == [{"clan": "research", "generation": "g1", "changed": True}]
    reread = load_clan_record("research", strict=True)
    assert reread is not None
    tombstone = reread["generations"]["g1"]["tribe"]
    assert tombstone["value"] is None
    assert tombstone["source"] == "edited"


def test_clan_record_resolves_public_alias_before_write(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from sase.core.agent_clan_record import load_clan_record
    from sase.ops.commands._agent_directive import persist_directive_from_payload

    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    with patch("sase.config.inventory.discover_layer_inputs", return_value=[]):
        persist_directive_from_payload(
            {"clan_record": {"clan": "research", "generation": "g1", "tribe": "job"}},
            artifacts_dir=str(tmp_path / "missing-artifacts"),
        )
    record = load_clan_record("research", strict=True)
    assert record is not None
    assert record["generations"]["g1"]["tribe"]["value"] == "chop"


def test_clan_record_failure_surfaces_as_directive_error(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from sase.core import agent_clan_record
    from sase.ops.commands._agent_directive import persist_directive_from_payload

    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))

    def _boom(update: Any, **kwargs: Any) -> Any:
        raise RuntimeError("record store down")

    monkeypatch.setattr(agent_clan_record, "record_clan_attributes", _boom)
    with pytest.raises(RuntimeError, match="record store down"):
        persist_directive_from_payload(
            {"clan_record": {"clan": "research", "generation": "g1", "tribe": "study"}},
            artifacts_dir=str(tmp_path / "missing-artifacts"),
        )


def test_clan_record_rejects_invalid_payloads(tmp_path: Path, monkeypatch: Any) -> None:
    from sase.ops.commands._agent_directive import persist_directive_from_payload

    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    artifacts = str(tmp_path / "missing-artifacts")
    with pytest.raises(ValueError, match="non-empty clan"):
        persist_directive_from_payload(
            {"clan_record": {"clan": "", "generation": "g1", "tribe": "study"}},
            artifacts_dir=artifacts,
        )
    with pytest.raises(ValueError, match="non-empty generation"):
        persist_directive_from_payload(
            {"clan_record": {"clan": "research", "generation": "", "tribe": "study"}},
            artifacts_dir=artifacts,
        )


def test_persist_directive_payload_collision_leaves_files_unchanged(
    tmp_path: Path,
) -> None:
    tribes_file = tmp_path / "agent_tribes.json"
    artifacts = tmp_path / "artifacts" / "ace-run" / "20260506120000"
    artifacts.mkdir(parents=True)
    raw_prompt = "%id(worker, tribe=old)\nDo work"
    raw_meta = {"name": "worker", "tribe": "old"}
    (artifacts / "raw_prompt.md").write_text(raw_prompt, encoding="utf-8")
    (artifacts / "agent_meta.json").write_text(json.dumps(raw_meta), encoding="utf-8")
    colliding_layers = [
        {
            "name": "user",
            "kind": "user",
            "path": "/tmp/sase.yml",
            "value": {
                "ace": {
                    "tribes": {
                        "chop": {"icon": "C"},
                        "job": {"icon": "J"},
                    }
                }
            },
        }
    ]
    identity = (AgentType.RUNNING, "fix-bug", "20260506120000")

    with (
        patch("sase.ace.agent_tribes._AGENT_TRIBES_FILE", tribes_file),
        patch("sase.config.inventory.discover_layer_inputs", return_value=[]),
    ):
        from sase.ace.agent_tribes import save_agent_tribes

        assert save_agent_tribes({identity: "old"})

    with (
        patch("sase.ace.agent_tribes._AGENT_TRIBES_FILE", tribes_file),
        patch(
            "sase.config.inventory.discover_layer_inputs",
            return_value=colliding_layers,
        ),
        pytest.raises(InvalidTribeError, match="ace.tribes.chop"),
    ):
        persist_directive_from_payload(
            {
                "prompt": {"kind": "set_tribe", "tribe": "job"},
                "meta_set": {"tribe": "job"},
                "tribe": {"identity": list(identity), "tribe": "job"},
            },
            artifacts_dir=str(artifacts),
        )

    assert (artifacts / "raw_prompt.md").read_text(encoding="utf-8") == raw_prompt
    assert json.loads((artifacts / "agent_meta.json").read_text()) == raw_meta
    assert json.loads(tribes_file.read_text()) == [
        {"id": ["run", "fix-bug", "20260506120000"], "tribe": "old"}
    ]
