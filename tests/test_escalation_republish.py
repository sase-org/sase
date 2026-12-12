"""Offline republish: a finished origin keeps its history and loses no context."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sase.agent import escalation_ledger as ledger_mod
from sase.agent.escalation_ledger import (
    boundary_gate_id,
    boundary_was_published,
    publishing_claim_for,
)
from sase.agent.escalation_publish import publish_withheld_boundary
from sase.agent.staged_handoff import STAGED_SUCCESSOR_ORIGIN_PROMPT_FILENAME
from sase.gate_turn.models import GateTurnRecord
from sase.gate_turn.store import list_gate_turns
from sase.notification_gates.executor import execute_gate_selection
from sase.notification_gates.paths import bundle_paths
from sase.notifications.store import load_notifications
from sase.question_gate_turn import question_next_action
from sase.scripts._escalation_chop_transitions import publish_boundary
from tests._escalation_helpers import (
    LANE,
    ORIGIN_NAME,
    QUESTION,
    make_member,
    rebuild_index,
    update_json,
    withheld_questions,
)
from tests.monitor._fixtures import write_project_file
from tests.plan_command_handler_helpers import VALID_TALE

PROJECT = "esc-republish"
NOW = 1_800_000_000.0
PROMPT = "#gh:demo implement the withheld change"
KINDS = ("question", "tale_plan")


@pytest.fixture(autouse=True)
def _offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """No live runner: the publishing process carries no agent identity."""
    for name in (
        "SASE_AGENT",
        "SASE_AGENT_NAME",
        "SASE_ARTIFACTS_DIR",
        "SASE_FINALIZER_OWNED_TURN",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("sase.file_references.format_with_prettier", lambda raw: raw)
    write_project_file(PROJECT)


def _origin(**meta: object) -> str:
    """Write an origin promoted to ``--0`` whose turn ended with a real chat."""
    fields: dict[str, object] = {
        "role_suffix": "--0",
        "agent_session_role": "root",
        "workflow_name": LANE,
        "cl_name": "demo-patch",
        "patch_name": "demo-patch",
        "chat_path": "~/.sase/chats/origin.md",
        "continuation_node_id": "node-origin",
        "continuation_node_ref": "local:continuation/node.json",
        "vcs_ref": ["gh", "demo"],
        **meta,
    }
    origin = make_member(
        PROJECT,
        "20261212120000",
        ORIGIN_NAME,
        done={"outcome": "completed", "finished_at": NOW - 600},
        **{key: value for key, value in fields.items() if value is not None},
    )
    (Path(origin) / STAGED_SUCCESSOR_ORIGIN_PROMPT_FILENAME).write_text(
        PROMPT, encoding="utf-8"
    )
    continuation = Path(origin) / "continuation"
    continuation.mkdir()
    (continuation / "manifest.json").write_text('{"node_id": "node-origin"}')
    rebuild_index()
    return origin


def _incident(
    tmp_path: Path, origin: str, trigger: str, incident_id: str = "inc-offline"
) -> dict[str, Any]:
    payload: dict[str, Any] = {"predecessor_artifacts_dir": origin}
    if trigger == "question":
        payload["questions_json"] = withheld_questions()
    else:
        draft = tmp_path / "draft.md"
        draft.write_text(VALID_TALE, encoding="utf-8")
        payload["plan_draft"] = {
            "draft_path": str(draft),
            "tier": "tale",
            "bead_association": {},
        }
    return {
        "incident_id": incident_id,
        "trigger": trigger,
        "predecessor": ORIGIN_NAME,
        "state": "failed",
        "reason": "successor lost",
        "payload": payload,
        "staged_identity": "stage-offline",
    }


def _only_gate() -> GateTurnRecord:
    gates = list_gate_turns(project=PROJECT)
    assert len(gates) == 1
    return gates[0]


def _meta(artifacts_dir: str) -> dict[str, Any]:
    return json.loads((Path(artifacts_dir) / "agent_meta.json").read_text())


def _history(origin: str) -> dict[str, Any]:
    """Everything that describes the turn the origin already finished."""
    meta = _meta(origin)
    return {
        **{
            key: meta.get(key)
            for key in (
                "name",
                "role_suffix",
                "chat_path",
                "cl_name",
                "patch_name",
                "lifecycle_phase",
                "continuation_node_id",
                "continuation_node_ref",
            )
        },
        "done": (Path(origin) / "done.json").read_text(),
        "continuation": {
            path.name: path.read_text()
            for path in sorted((Path(origin) / "continuation").iterdir())
        },
    }


@pytest.mark.parametrize("trigger", KINDS)
def test_offline_republish_leaves_the_origin_turn_alone(
    tmp_path: Path, trigger: str
) -> None:
    origin = _origin()
    before = _history(origin)

    assert publish_boundary(_incident(tmp_path, origin, trigger), now=NOW)

    assert _history(origin) == before
    gate = _only_gate()
    member = _meta(gate.artifacts_dir)
    assert _meta(origin)["gate_id"] == gate.gate_id
    assert member["gate_creator_agent"] == ORIGIN_NAME
    # The follow-up forks the conversation the origin really had.
    assert member["continuation_parent_node_id"] == "node-origin"


def test_answering_an_offline_question_keeps_the_prompt_and_the_answer(
    tmp_path: Path,
) -> None:
    origin = _origin()
    publish_boundary(_incident(tmp_path, origin, "question"), now=NOW)
    gate = _only_gate()
    assert gate.bundle_path is not None
    bundle = Path(gate.bundle_path)
    execute_gate_selection(
        bundle,
        ["submit"],
        {
            "answers": [
                {"question": QUESTION, "selected": ["Yes"], "custom_feedback": None}
            ],
            "global_note": "ship it tonight",
        },
        feedback="ship it tonight",
        source="test",
    )

    next_action = question_next_action(
        artifacts_dir=gate.artifacts_dir,
        meta=_meta(gate.artifacts_dir),
        envelope=json.loads((bundle / "request.json").read_text()),
        response=json.loads((bundle / "response.json").read_text()),
        declared=None,
    )

    assert next_action is not None
    assert PROMPT in next_action
    assert QUESTION in next_action
    assert "ship it tonight" in next_action


def test_offline_plan_gate_records_the_real_planner_and_project(
    tmp_path: Path,
) -> None:
    origin = _origin()
    publish_boundary(_incident(tmp_path, origin, "tale_plan"), now=NOW)

    gate = _only_gate()
    context = _meta(gate.artifacts_dir)
    assert context["plan_gate_turn_source_plan_agent_name"] == ORIGIN_NAME
    assert context["plan_gate_turn_source_role_suffix"] == "--0"
    assert context["plan_gate_turn_agent_name"] == LANE
    assert context["plan_gate_turn_vcs_tag"] == "#gh:demo "
    original = Path(context["plan_gate_turn_original_prompt_path"])
    assert original.read_text(encoding="utf-8") == PROMPT


@pytest.mark.parametrize(
    ("filename", "expected"),
    [("raw_prompt.md", "from raw"), ("submitted_prompt.md", "from submitted")],
)
def test_offline_prompt_and_tag_fall_back_to_the_launch_prompt(
    tmp_path: Path, filename: str, expected: str
) -> None:
    origin = _origin(vcs_ref=None)
    (Path(origin) / STAGED_SUCCESSOR_ORIGIN_PROMPT_FILENAME).unlink()
    (Path(origin) / "submitted_prompt.md").write_text("#git:other from submitted")
    (Path(origin) / filename).write_text(f"#git:other {expected}")

    publish_boundary(_incident(tmp_path, origin, "tale_plan"), now=NOW)

    context = _meta(_only_gate().artifacts_dir)
    current = Path(context["plan_gate_turn_current_prompt_path"])
    assert current.read_text(encoding="utf-8") == f"#git:other {expected}"
    assert context["plan_gate_turn_vcs_tag"].strip() == "#git:other"


def test_unpromoted_origin_is_recorded_under_its_real_member_name(
    tmp_path: Path,
) -> None:
    origin = _origin(role_suffix=None, agent_session_role=None, workflow_name=None)
    meta_path = Path(origin) / "agent_meta.json"
    meta = json.loads(meta_path.read_text())
    meta.pop("agent_session")
    meta["name"] = LANE
    meta_path.write_text(json.dumps(meta))
    rebuild_index()

    publish_boundary(_incident(tmp_path, origin, "tale_plan"), now=NOW)

    context = _meta(_only_gate().artifacts_dir)
    assert _meta(origin)["name"] == ORIGIN_NAME
    assert context["plan_gate_turn_source_plan_agent_name"] == ORIGIN_NAME
    assert context["gate_creator_agent"] == ORIGIN_NAME


@pytest.mark.parametrize("trigger", KINDS)
def test_offline_republish_asks_the_human_even_under_auto(
    tmp_path: Path, trigger: str
) -> None:
    origin = _origin(approve=True, auto_approve_argument="tale")

    publish_boundary(_incident(tmp_path, origin, trigger), now=NOW)

    assert _only_gate().gate_state == "pending"


# --- crashes after the gate became visible ---------------------------------


def _forget_publication(incident_id: str) -> None:
    """Rewind the real ledger to the moment just before it heard of the gate."""
    ledger = ledger_mod._read_ledger_unlocked()
    ledger["published_boundaries"] = []
    ledger["publishing_claims"][incident_id].pop("gate_artifacts_dir")
    ledger_mod._write_ledger_unlocked(ledger)


@pytest.mark.parametrize("bundle_recorded", [True, False])
@pytest.mark.parametrize("trigger", KINDS)
def test_replay_after_a_crash_adopts_the_visible_gate(
    tmp_path: Path, trigger: str, bundle_recorded: bool
) -> None:
    origin = _origin()
    incident = _incident(tmp_path, origin, trigger)
    publish_boundary(incident, now=NOW)
    gate = _only_gate()
    _forget_publication("inc-offline")
    if not bundle_recorded:
        meta_path = Path(gate.artifacts_dir) / "agent_meta.json"
        meta = json.loads(meta_path.read_text())
        for key in ("gate_bundle_path", "plan_gate_turn_plan_path"):
            meta.pop(key, None)
        meta_path.write_text(json.dumps(meta))
        rebuild_index()

    replay = publish_withheld_boundary(incident, headline="again", now=NOW + 60)

    assert replay is not None
    assert (replay.created, replay.outcome) == (False, "gated")
    assert replay.gate_artifacts_dir == gate.artifacts_dir
    assert _only_gate().gate_id == boundary_gate_id("inc-offline")
    assert len(load_notifications()) == 1
    assert boundary_was_published("inc-offline")
    claim = publishing_claim_for("inc-offline")
    assert claim is not None
    assert claim["gate_artifacts_dir"] == gate.artifacts_dir
    member = _meta(gate.artifacts_dir)
    assert member["gate_bundle_path"]
    if trigger == "tale_plan":
        assert member["plan_gate_turn_vcs_tag"] == "#gh:demo "

    settled = publish_withheld_boundary(incident, headline="again", now=NOW + 120)
    assert settled is not None
    assert (settled.created, settled.outcome) == (False, "gated")


@pytest.mark.parametrize("trigger", KINDS)
def test_replay_replaces_a_gate_whose_creation_was_interrupted(
    tmp_path: Path, trigger: str
) -> None:
    origin = _origin()
    incident = _incident(tmp_path, origin, trigger)
    publish_boundary(incident, now=NOW)
    gate = _only_gate()
    _forget_publication("inc-offline")
    paths = bundle_paths(gate.kind, gate.gate_id)
    paths.creation_result.unlink()
    journal = json.loads(paths.journal.read_text())
    update_json(paths.journal, state="notification_prepared")
    meta_path = Path(gate.artifacts_dir) / "agent_meta.json"
    meta = json.loads(meta_path.read_text())
    meta.pop("gate_bundle_path")
    meta_path.write_text(json.dumps(meta))
    rebuild_index()

    replay = publish_withheld_boundary(incident, headline="again", now=NOW + 60)

    assert replay is not None
    assert _only_gate().gate_id == gate.gate_id
    visible = [row.id for row in load_notifications() if not row.dismissed]
    assert len(visible) == 1
    assert visible != [journal["notification_id"]]
    assert boundary_was_published("inc-offline")
