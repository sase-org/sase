"""Return-record model, JSON, render, and BeadProject mutation coverage."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from sase.agent.identity import AgentIdentity
from sase.bead.cli_detail import render_issue_detail
from sase.bead.cli_detail_json import issue_to_wire_dict
from sase.bead.cli_detail_resolution import IssueDetail
from sase.bead.config import load_config, save_config
from sase.bead.model import (
    BEAD_RETURN_WIRE_SCHEMA_VERSION,
    BeadReturn,
    Issue,
    IssueType,
    ReturnOutcome,
    Status,
)
from sase.bead.project import BeadProject
from sase.bead.return_codec import return_from_dict, return_to_wire_dict
from sase.core.bead_wire import issue_from_dict


def _issue(**fields: object) -> Issue:
    payload: dict[str, object] = {
        "id": "sase-ab.1",
        "title": "Record a return",
        "issue_type": IssueType.PLAN,
        "status": Status.OPEN,
        "owner": "owner@example.com",
        "created_at": "2026-12-16T15:00:00Z",
        "description": "Scope and evidence.",
    }
    payload.update(fields)
    return Issue(**payload)  # type: ignore[arg-type]


def _return(
    *,
    outcome: ReturnOutcome = ReturnOutcome.DONE,
    evidence: tuple[str, ...] = ("abcdef1",),
    no_evidence: str | None = None,
    run: str | None = "run-99",
) -> BeadReturn:
    return BeadReturn(
        outcome=outcome,
        summary="Landed the CLI round trip",
        verify="just check and sase bead show",
        recorded_by="worker-1",
        recorded_at="2026-12-16T16:00:00Z",
        evidence=() if no_evidence is not None else evidence,
        no_evidence=no_evidence,
        run=run,
    )


def _detail(issue: Issue) -> str:
    return render_issue_detail(
        IssueDetail(
            issue=issue,
            ancestors=(),
            phases=(),
            child_epics=(),
            depends_on=(),
            blocks=(),
            plan=None,
        ),
        relativize_design=False,
    )


def test_json_wire_omits_return_fields_on_historical_beads() -> None:
    payload = issue_to_wire_dict(_issue())
    assert "return" not in payload
    assert "close_requires_return" not in payload
    assert "close_on_delegated_child" not in payload

    decoded = issue_from_dict(
        {
            "id": "sase-ab.1",
            "title": "Record a return",
            "status": "open",
            "issue_type": "plan",
        }
    )
    assert decoded.close_requires_return is False
    assert decoded.close_on_delegated_child is False
    assert decoded.return_record is None
    assert "return" not in issue_to_wire_dict(decoded)
    assert "close_requires_return" not in issue_to_wire_dict(decoded)
    assert "close_on_delegated_child" not in issue_to_wire_dict(decoded)


def test_json_wire_carries_return_and_stamp_sparsely() -> None:
    with_return = issue_to_wire_dict(
        _issue(
            close_requires_return=True,
            close_on_delegated_child=True,
            return_record=_return(
                no_evidence="No store mutation to cite yet", run=None
            ),
        )
    )
    assert with_return["close_requires_return"] is True
    assert with_return["close_on_delegated_child"] is True
    record = with_return["return"]
    assert isinstance(record, dict)
    assert record["schema_version"] == BEAD_RETURN_WIRE_SCHEMA_VERSION
    assert record["outcome"] == "done"
    assert "evidence" not in record
    assert record["no_evidence"] == "No store mutation to cite yet"
    assert "run" not in record

    with_evidence = return_to_wire_dict(_return())
    assert with_evidence["evidence"] == ["abcdef1"]
    assert "no_evidence" not in with_evidence
    assert with_evidence["run"] == "run-99"


def test_return_codec_tolerates_unusable_payloads() -> None:
    assert return_from_dict(None) is None
    assert return_from_dict("done") is None
    assert return_from_dict({"outcome": "nope"}) is None
    decoded = return_from_dict(
        {
            "outcome": "partial",
            "summary": "Blocked on the pin",
            "verify": "Re-run after the pin moves",
            "recorded_by": "worker-1",
            "recorded_at": "2026-12-16T16:00:00Z",
            "no_evidence": "No store mutation to cite yet",
        }
    )
    assert decoded is not None
    assert decoded.outcome is ReturnOutcome.PARTIAL
    assert decoded.evidence == ()
    assert decoded.run is None


def test_human_detail_renders_return_before_flag() -> None:
    out = _detail(_issue(return_record=_return()))
    assert "RETURN" in out
    assert "Outcome: done" in out
    assert "Landed the CLI round trip" in out
    assert "Check it:" in out
    assert "just check and sase bead show" in out
    assert "abcdef1" in out
    assert "worker-1" in out
    assert "run-99" in out
    assert out.index("RETURN") > out.index("CREATED")

    reason = _detail(
        _issue(return_record=_return(no_evidence="No store mutation to cite yet"))
    )
    assert "No evidence:" in reason
    assert "No store mutation to cite yet" in reason
    assert "Evidence:" not in reason


def test_human_detail_omits_return_when_absent() -> None:
    out = _detail(_issue())
    assert "RETURN" not in out


def test_project_record_return_stamps_actor_and_run(
    project_dir: Path,
) -> None:
    identity = AgentIdentity(name="worker-1", source="SASE_AGENT_NAME")
    with BeadProject(project_dir) as project:
        issue = project.create("Return target", IssueType.PLAN)
        status_before = issue.status
        with (
            patch(
                "sase.agent.identity.discover_agent_identity",
                return_value=identity,
            ),
            patch(
                "sase.bead.close_provenance.host_run_close_provenance",
                return_value={"run_id": "run-99", "agent_name": "worker-1"},
            ),
        ):
            recorded = project.record_return(
                issue.id,
                outcome=ReturnOutcome.DONE,
                summary="Landed the CLI round trip",
                verify="just check and sase bead show",
                evidence=["abcdef1"],
            )

    assert recorded.status is status_before
    assert recorded.return_record is not None
    assert recorded.return_record.recorded_by == "worker-1"
    assert recorded.return_record.run == "run-99"
    with BeadProject(project_dir) as project:
        stored = project.show(issue.id)
    assert stored.return_record is not None
    assert stored.return_record.recorded_by == "worker-1"
    assert stored.return_record.run == "run-99"
    assert stored.status is status_before


def test_project_record_return_falls_back_to_store_owner(
    project_dir: Path,
) -> None:
    beads_dir = project_dir / "sdd/beads"
    config = load_config(beads_dir)
    config["owner"] = "owner@example.com"
    save_config(beads_dir, config)
    with BeadProject(project_dir) as project:
        issue = project.create("Return target", IssueType.PLAN)
        with (
            patch(
                "sase.agent.identity.discover_agent_identity",
                return_value=None,
            ),
            patch(
                "sase.bead.close_provenance.host_run_close_provenance",
                return_value=None,
            ),
        ):
            recorded = project.record_return(
                issue.id,
                outcome="partial",
                summary="Blocked on the pin",
                verify="Re-run after the pin moves",
                no_evidence="No store mutation to cite yet",
            )

    assert recorded.return_record is not None
    assert recorded.return_record.recorded_by == "owner@example.com"
    assert recorded.return_record.run is None
    assert recorded.return_record.outcome is ReturnOutcome.PARTIAL


def test_project_record_return_works_on_in_progress(
    project_dir: Path,
) -> None:
    with BeadProject(project_dir) as project:
        issue = project.create("Return target", IssueType.PLAN)
        project.update(issue.id, status=Status.IN_PROGRESS.value)
        recorded = project.record_return(
            issue.id,
            outcome="done",
            summary="Landed the CLI round trip",
            verify="just check",
            evidence=["abcdef1"],
        )
    assert recorded.status is Status.IN_PROGRESS
    assert recorded.return_record is not None


def test_text_and_json_round_trip_a_fresh_project_read(
    project_dir: Path,
) -> None:
    with BeadProject(project_dir) as project:
        issue = project.create("Return target", IssueType.PLAN)
        project.record_return(
            issue.id,
            outcome="done",
            summary="Landed the CLI round trip",
            verify="just check and sase bead show",
            evidence=["abcdef1", "https://example.test/pr/1"],
        )

    with BeadProject(project_dir) as project:
        stored = project.show(issue.id)
    payload = issue_to_wire_dict(stored)
    record = payload["return"]
    assert isinstance(record, dict)
    assert record["outcome"] == "done"
    assert record["evidence"] == ["abcdef1", "https://example.test/pr/1"]
    text = _detail(stored)
    assert "RETURN" in text
    assert "abcdef1" in text
    assert "https://example.test/pr/1" in text
    decoded = return_from_dict(record)
    assert decoded is not None
    assert decoded.outcome is ReturnOutcome.DONE
    assert list(decoded.evidence) == ["abcdef1", "https://example.test/pr/1"]
