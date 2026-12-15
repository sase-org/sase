"""Live ``commit_expectation`` advisory in ``sase final context``."""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest

from sase.core.agent_artifact_paths import canonical_agent_artifact_path
from sase.core.paths import sase_projects_dir
from sase.feature_flags import override_flags
from sase.finalizers import commit_expectation_advisory as advisory_module
from sase.finalizers.commit_expectation_advisory import (
    COMMIT_EXPECTATION_ADVISORY_FIELD,
    COMMIT_EXPECTATION_LADDER,
    build_commit_expectation_advisory,
)
from sase.finalizers.commit_expectation_facts import _AssignedBeadFact
from sase.finalizers.commit_expectation_settlement import (
    COMMIT_EXPECTATION_LEDGER_DIRNAME,
    recorded_assignment_turn_dirs,
)
from sase.finalizers.declaration import publish_final_context
from sase.finalizers.declaration_format import format_context_pretty

from .finalizer_declaration_channel_test_helpers import (
    clean_state,
    prepare_dirty_declaration,
)

PROJECT = "proj"
ASSIGNMENT = "a" * 32
SHA = "c" * 40
GOOD_REASON = "already_done: the parser fix landed in commit 4f2c9e1 earlier"
BLOCKED_REASON = "blocked: just check needs the sase-core pin bump first"


@pytest.fixture
def policy_on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("SASE_SDD_BEADS_DIR", raising=False)
    with override_flags(expected_commit_policy=True):
        yield


def _stamp(mode: str = "required") -> dict[str, Any]:
    return {
        "mode": mode,
        "source": "tag:work_phase_bead",
        "assignment_id": ASSIGNMENT,
        "inherited_from": None,
    }


def _turn(
    timestamp: str,
    *,
    stamp: Mapping[str, Any] | None = None,
    reason: str | None = None,
    markers: list[dict[str, Any]] | None = None,
    **meta_extra: Any,
) -> Path:
    path = canonical_agent_artifact_path(PROJECT, "ace-run", timestamp)
    path.mkdir(parents=True)
    meta: dict[str, Any] = {"name": f"agent-{timestamp[-4:]}", **meta_extra}
    if stamp is not None:
        meta["commit_expectation"] = dict(stamp)
    if reason is not None:
        meta["output_variables"] = {"NO_COMMIT_REASON": reason}
    (path / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    if markers is not None:
        (path / "commit_results.json").write_text(json.dumps(markers), encoding="utf-8")
    return path


def _marker() -> dict[str, Any]:
    return {
        "method": "create_commit",
        "run_id": "run",
        "cwd": "/repo",
        "result": SHA,
        "commit_sha": SHA,
        "pushed": True,
    }


def _advise(root: Path, *, kinds: tuple[str, ...] = (), handoff: bool = False, **kw):
    return build_commit_expectation_advisory(
        root, pending_commit_repo_kinds=kinds, handoff_staged=handoff, **kw
    )


def _bead_reader(*, closed: bool, closed_by: Path | None = None):
    def reader(bead_id: str, _dir: Path, _meta: Mapping[str, Any]) -> _AssignedBeadFact:
        return _AssignedBeadFact(
            bead_id=bead_id,
            closed=closed,
            close_artifacts_dir=str(closed_by) if closed_by is not None else None,
        )

    return reader


def test_flag_off_publishes_no_advisory() -> None:
    turn = _turn("20261215100000", stamp=_stamp())
    with override_flags(expected_commit_policy=False):
        assert _advise(turn) is None


def test_unstamped_agent_gets_no_advisory(policy_on: None) -> None:
    assert _advise(_turn("20261215100000")) is None


def test_opted_out_agent_is_never_asked_for_a_reason(policy_on: None) -> None:
    assert _advise(_turn("20261215100000", stamp=_stamp("optional"))) is None


def test_clean_unexplained_turn_carries_the_ladder(policy_on: None) -> None:
    block = _advise(_turn("20261215100000", stamp=_stamp()))
    assert block is not None
    assert block["expected"] is True
    assert block["satisfied"] is False
    assert block["status"] == "unexplained"
    assert block["loud"] is True
    assert block["source"] == "tag:work_phase_bead"
    assert "NO_COMMIT_REASON" in block["why"]
    assert "ladder" in block["action"]
    assert block["ladder"] == list(COMMIT_EXPECTATION_LADDER)
    assert "just check" in block["ladder"][0]
    assert "/sase_gate" in block["ladder"][1]
    assert "/sase_questions" in block["ladder"][1]
    assert "sase var set NO_COMMIT_REASON='<kind>: <detail>'" in block["ladder"][-1]
    assert "no_commit_reason" not in block


def test_earlier_turn_commit_satisfies_the_expectation(policy_on: None) -> None:
    first = _turn("20261215100000", stamp=_stamp(), markers=[_marker()])
    second = _turn(
        "20261215110000",
        stamp={**_stamp(), "inherited_from": "agent-0000"},
        monitor_starter_artifacts_dir=str(first),
    )
    assert _advise(second) is None


def test_ledger_registered_turn_commit_satisfies_the_expectation(
    policy_on: None,
) -> None:
    first = _turn("20261215100000", stamp=_stamp(), markers=[_marker()])
    second = _turn("20261215110000", stamp=_stamp())
    assert _advise(second) is not None
    ledger = sase_projects_dir() / PROJECT / COMMIT_EXPECTATION_LEDGER_DIRNAME
    ledger.mkdir(parents=True)
    (ledger / f"{ASSIGNMENT}.json").write_text(
        json.dumps({"assignment_id": ASSIGNMENT, "turns": [str(first)]}),
        encoding="utf-8",
    )
    assert recorded_assignment_turn_dirs(second, ASSIGNMENT) == (str(first),)
    assert _advise(second) is None


def test_ledger_read_is_empty_outside_a_project(tmp_path: Path) -> None:
    assert recorded_assignment_turn_dirs(tmp_path, ASSIGNMENT) == ()
    assert not (tmp_path / COMMIT_EXPECTATION_LEDGER_DIRNAME).exists()


def test_pending_repository_commit_satisfies_the_expectation(policy_on: None) -> None:
    turn = _turn("20261215100000", stamp=_stamp())
    assert _advise(turn, kinds=("main",)) is None
    assert _advise(turn, kinds=("sdd", "sibling")) is None


def test_sdd_only_dirt_is_not_a_qualifying_commit(policy_on: None) -> None:
    block = _advise(_turn("20261215100000", stamp=_stamp()), kinds=("sdd",))
    assert block is not None and block["status"] == "unexplained"


def test_staged_handoff_leaves_the_verdict_to_the_successor(policy_on: None) -> None:
    assert _advise(_turn("20261215100000", stamp=_stamp()), handoff=True) is None


def test_valid_reason_is_reported_as_satisfied(policy_on: None) -> None:
    block = _advise(_turn("20261215100000", stamp=_stamp(), reason=GOOD_REASON))
    assert block is not None
    assert block["satisfied"] is True
    assert block["status"] == "explained"
    assert block["loud"] is False
    assert block["why"].startswith("NO COMMIT (already_done):")
    assert block["action"].startswith("None.")
    assert "ladder" not in block
    assert block["no_commit_reason"] == {
        "value": GOOD_REASON,
        "valid": True,
        "kind": "already_done",
        "detail": "the parser fix landed in commit 4f2c9e1 earlier",
    }


def test_loud_reason_says_it_is_flagged(policy_on: None) -> None:
    block = _advise(_turn("20261215100000", stamp=_stamp(), reason=BLOCKED_REASON))
    assert block is not None
    assert block["satisfied"] is True and block["loud"] is True
    assert "loud" in block["action"]


@pytest.mark.parametrize(
    ("raw", "error_code"),
    [
        ("no_change_needed: none", "placeholder_detail"),
        ("done: fixed the parser bug in this run", "unknown_kind"),
        ("incomplete: wip", "short_detail"),
    ],
)
def test_invalid_reason_names_the_problem(
    policy_on: None, raw: str, error_code: str
) -> None:
    block = _advise(_turn("20261215100000", stamp=_stamp(), reason=raw))
    assert block is not None
    assert block["satisfied"] is False
    assert block["status"] == "unexplained"
    assert block["no_commit_reason"]["valid"] is False
    assert block["no_commit_reason"]["error_code"] == error_code
    assert block["no_commit_reason"]["error"] in block["action"]
    assert block["ladder"] == list(COMMIT_EXPECTATION_LADDER)


def test_loud_reason_contradicted_by_a_closed_bead(policy_on: None) -> None:
    turn = _turn(
        "20261215100000",
        stamp=_stamp(),
        reason=BLOCKED_REASON,
        bead_id="sase-9zz.1",
    )
    block = _advise(turn, bead_reader=_bead_reader(closed=True, closed_by=turn))
    assert block is not None
    assert block["status"] == "unexplained" and block["satisfied"] is False
    assert "closed its assigned bead sase-9zz.1" in block["why"]
    assert "contradict" in block["action"]


def test_already_done_with_open_bead_carries_a_warning(policy_on: None) -> None:
    turn = _turn(
        "20261215100000",
        stamp=_stamp(),
        reason=GOOD_REASON,
        bead_id="sase-9zz.1",
    )
    block = _advise(turn, bead_reader=_bead_reader(closed=False))
    assert block is not None and block["status"] == "explained"
    assert block["warnings"] == [
        "assigned bead sase-9zz.1 is still open although NO_COMMIT_REASON says "
        "already_done"
    ]
    assert "warnings" in block["action"]


def test_advisory_errors_fall_back_to_no_block(
    policy_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("boom")

    monkeypatch.setattr(advisory_module, "gather_assignment_facts", boom)
    assert _advise(_turn("20261215100000", stamp=_stamp())) is None


def _publish_clean(monkeypatch: pytest.MonkeyPatch, root: Path, meta: dict) -> Any:
    prepare_dirty_declaration(
        monkeypatch, root, collect=lambda _root: clean_state(root)
    )
    (root / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return publish_final_context()


def test_final_context_publishes_the_advisory_outside_the_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    meta = {"name": "agent-1", "commit_expectation": _stamp()}
    with override_flags(expected_commit_policy=False):
        baseline = _publish_clean(monkeypatch, tmp_path, meta)
    assert COMMIT_EXPECTATION_ADVISORY_FIELD not in baseline.payload

    with override_flags(expected_commit_policy=True):
        publication = publish_final_context()
    block = publication.payload[COMMIT_EXPECTATION_ADVISORY_FIELD]
    assert block["satisfied"] is False and block["status"] == "unexplained"
    assert publication.submission_required is False
    assert publication.payload["submission_required"] is False
    assert publication.context.context_digest == baseline.context.context_digest
    assert COMMIT_EXPECTATION_ADVISORY_FIELD not in publication.payload["context"]
    written = json.loads((publication.path).read_text(encoding="utf-8"))
    assert written[COMMIT_EXPECTATION_ADVISORY_FIELD] == block

    pretty = format_context_pretty(publication.payload)
    assert "Commit expectation: unexplained (unsatisfied)" in pretty
    assert "  Ladder:" in pretty
    assert "sase var set NO_COMMIT_REASON=" in pretty


def test_final_context_omits_the_advisory_for_unstamped_agents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with override_flags(expected_commit_policy=True):
        publication = _publish_clean(monkeypatch, tmp_path, {"name": "agent-1"})
    assert COMMIT_EXPECTATION_ADVISORY_FIELD not in publication.payload
    assert "Commit expectation" not in format_context_pretty(publication.payload)
