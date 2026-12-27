"""Snippets a custom gate declares: creation rules, storage, and ``gate show``."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from sase.gate_turn.settlement import settle_gate_turn
from sase.gate_turn.store import read_gate_turn_marker
from sase.notification_gates.adapters import adapter_for_kind
from sase.notification_gates.cli_show import print_human_gate, show_gate
from sase.notification_gates.durability import request_sha256
from sase.notification_gates.executor import execute_gate_selection
from sase.notification_gates.models import GateError, GateSpec
from sase.notification_gates.service import create_gate
from sase.notification_gates.validation import validate_gate_spec
from sase.notifications import store
from tests._notification_gates_fixtures import custom_gate_spec, gate_spec
from tests.gate_turn._settlement_followup_helpers import (
    DEFAULT_TURN,
    make_gate_turn_member,
)
from tests.gate_turn._settlement_followup_helpers import gate_spec as turn_gate_spec

_COPY = [
    {"label": "  Check sign-in ", "text": "claude auth status\n"},
    "sase run '%m:@xlarge What uses the most memory?'\nsase tui",
]
_CANONICAL = [
    {"label": "Check sign-in", "text": "claude auth status"},
    {"text": "sase run '%m:@xlarge What uses the most memory?'\nsase tui"},
]


def _with_copy(spec: dict[str, Any], copy: object) -> dict[str, Any]:
    return {**spec, "presentation": {**spec["presentation"], "copy": copy}}


def _custom(copy: object, request_id: str = "copy-1") -> dict[str, Any]:
    return _with_copy(custom_gate_spec(request_id=request_id), copy)


def test_declared_copy_is_cleaned_once_and_reparses_to_the_same_spec() -> None:
    raw = _custom(_COPY)
    spec = GateSpec.from_mapping(raw)

    assert spec.presentation["copy"] == _CANONICAL
    assert GateSpec.from_mapping(spec.to_dict()) == spec
    # The author's own mapping is not rewritten under them.
    assert raw["presentation"]["copy"] == _COPY


def test_an_empty_copy_list_is_dropped() -> None:
    spec = GateSpec.from_mapping(_custom([]))
    assert "copy" not in spec.presentation
    assert spec == GateSpec.from_mapping(custom_gate_spec(request_id="copy-1"))


@pytest.mark.parametrize(
    ("copy", "target"),
    [
        (["ok", {"label": "Blank", "text": " \n"}], "presentation.copy[1].text"),
        (["same", "same"], "presentation.copy[1].text"),
        (["x" * 4097], "presentation.copy[0].text"),
        ([{"text": "x", "label": "l" * 49}], "presentation.copy[0].label"),
        ([str(n) for n in range(21)], "presentation.copy"),
        ("claude auth status", "presentation.copy"),
        (None, "presentation.copy"),
    ],
)
def test_bad_copy_is_reported_by_position(copy: object, target: str) -> None:
    with pytest.raises(GateError) as exc_info:
        GateSpec.from_mapping(_custom(copy))
    assert exc_info.value.code == "invalid_gate_copy"
    assert exc_info.value.target == target


def test_the_limits_themselves_are_accepted() -> None:
    copy = [{"text": f"{n:02}" + "x" * 4094, "label": "l" * 48} for n in range(20)]
    assert GateSpec.from_mapping(_custom(copy)).presentation["copy"] == copy


def test_creation_checks_a_spec_that_skipped_the_cleaning() -> None:
    clean = GateSpec.from_mapping(_custom(_COPY))
    adapter = adapter_for_kind("custom")
    validate_gate_spec(clean, adapter)
    for copy, message in ((_COPY, "already be canonical"), ([], "already be")):
        raw = replace(clean, presentation={**clean.presentation, "copy": copy})
        with pytest.raises(GateError, match=message) as exc_info:
            validate_gate_spec(raw, adapter)
        assert exc_info.value.target == "presentation.copy"


@pytest.mark.parametrize("copy", [["value"], []])
def test_other_kinds_refuse_copy_instead_of_dropping_it(copy: list[str]) -> None:
    plain = gate_spec(kind="hitl")
    with pytest.raises(GateError, match="only custom gates") as exc_info:
        GateSpec.from_mapping(_with_copy(plain, copy))
    assert exc_info.value.code == "unsupported_gate_copy"
    assert exc_info.value.target == "presentation.copy"

    built = GateSpec.from_mapping(plain)
    built = replace(built, presentation={**built.presentation, "copy": copy})
    with pytest.raises(GateError, match="only custom gates"):
        validate_gate_spec(built, adapter_for_kind("hitl"))


def test_question_authors_are_sent_to_the_questions_own_field() -> None:
    spec = {**gate_spec(kind="hitl"), "kind": "question"}
    with pytest.raises(GateError, match="the question's own 'copy' field"):
        GateSpec.from_mapping(_with_copy(spec, ["value"]))


def test_declared_copy_stays_out_of_the_notification_store(gate_home: Path) -> None:
    del gate_home
    gate = create_gate(_custom([{"label": "Marker label", "text": "marker-text"}]))

    stored = Path(store.NOTIFICATIONS_FILE).read_text(encoding="utf-8")
    assert "Confirm guarded work" in stored
    assert "marker-text" not in stored
    assert "Marker label" not in stored
    assert "marker-text" in gate.request_path.read_text(encoding="utf-8")


def test_declared_copy_stays_out_of_the_next_agents_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    request_id = "copy-prompt"
    turn = {
        **DEFAULT_TURN,
        "next": {**DEFAULT_TURN["next"], "output": ["results", "tail", "file"]},
    }
    spec = turn_gate_spec(request_id, turn=turn)
    assert isinstance(spec, GateSpec)
    copy = [{"text": "marker-text", "label": "Marker label"}]
    gate = create_gate(replace(spec, presentation={**spec.presentation, "copy": copy}))
    artifacts_dir = make_gate_turn_member(request_id, gate.bundle_path, turn=turn)
    execute_gate_selection(gate.bundle_path, ["cleanup"], {}, source="test")
    record = read_gate_turn_marker("proj", artifacts_dir)
    assert record is not None

    # With its creator still running, the composed prompt is saved, not launched.
    settle_gate_turn(
        record, gate_state="answered", reason="gate answered", creator_live=True
    )

    meta = json.loads((Path(artifacts_dir) / "agent_meta.json").read_text("utf-8"))
    prompt = Path(meta["gate_followup_prompt_path"]).read_text(encoding="utf-8")
    assert "Verify the cleanup landed." in prompt
    assert "Reclaim disk space" in prompt
    assert "marker-text" not in prompt
    assert "Marker label" not in prompt


def test_gate_show_prints_every_snippet_in_full(
    gate_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    del gate_home
    long = "echo " + "[bold]x " * 60
    create_gate(_custom([*_COPY, long]))

    payload = show_gate("custom", "copy-1")
    assert payload["copy"] == {
        "items": [
            {"label": "Check sign-in", "text": "claude auth status"},
            {"label": None, "text": _CANONICAL[1]["text"]},
            {"label": None, "text": long},
        ],
        "unavailable": 0,
    }

    print_human_gate(payload)
    out = capsys.readouterr().out
    assert "Copy\n  1. Check sign-in\n     claude auth status\n  2. sase run" in out
    assert "memory?'\n     sase tui\n" in out
    assert long in out


def test_gate_show_without_snippets_has_no_copy_section(
    gate_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    del gate_home
    create_gate(custom_gate_spec(request_id="no-copy"))
    payload = show_gate("custom", "no-copy")
    assert payload["copy"] == {"items": [], "unavailable": 0}
    print_human_gate(payload)
    assert "Copy" not in capsys.readouterr().out


def test_gate_show_counts_malformed_stored_entries(
    gate_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    del gate_home
    gate = create_gate(_custom(["good"]))
    envelope = json.loads(gate.request_path.read_text(encoding="utf-8"))
    envelope["presentation"]["copy"].append({"text": 7})
    envelope["hashes"]["request"] = request_sha256(envelope)
    gate.request_path.write_text(json.dumps(envelope), encoding="utf-8")

    payload = show_gate("custom", "copy-1")
    assert payload["copy"]["unavailable"] == 1
    print_human_gate(payload)
    out = capsys.readouterr().out
    assert "1. good" in out
    assert "1 unavailable: malformed" in out
