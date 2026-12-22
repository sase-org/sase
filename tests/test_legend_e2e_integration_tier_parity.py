"""Legend tier parity across escalation, associations, and display (sase-208.8)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from sase.sdd.plan_validate import validate_plan
from tests.plan_validation_helpers import SASE_1YX_LEGEND_PLAN


def test_legend_escalation_adopt_and_cli_escalate_preserve_tier(
    tmp_path: Path,
) -> None:
    from sase.agent.escalation_adopt import _plan_draft_from_escalation_payload
    from sase.agents.cli_escalate import _plan_draft_payload

    plan_path = tmp_path / "legend_draft.md"
    plan_path.write_text(SASE_1YX_LEGEND_PLAN, encoding="utf-8")
    artifacts_dir = tmp_path / "artifacts"
    artifacts_dir.mkdir()

    draft_payload = _plan_draft_payload(str(plan_path), str(artifacts_dir))
    assert draft_payload["tier"] == "legend"

    adopted = _plan_draft_from_escalation_payload(
        {
            "escalation": {
                "payload": {
                    "plan_draft": {
                        "draft_path": str(plan_path),
                        "tier": "legend",
                        "bead_association": {"agent_bead": "sase-99"},
                    }
                }
            }
        }
    )
    assert adopted is not None
    assert adopted["tier"] == "legend"
    assert adopted["draft_path"] == str(plan_path)


def test_legend_associations_artifact_ref_and_completions(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from sase.artifact_ref_entries import reference_for_entry_target
    from sase.artifact_ref_models import ArtifactRefContext
    from sase.association_agents import AgentAssociationRef
    from sase.completion.candidates.catalog_plans import _describe_row
    from sase.sdd.associations._normalization import PlanReferenceNormalizer
    from sase.sdd.associations._plans import roll_up_epics, scan_plan_tree
    from sase.sdd.store import SddStore

    plans_dir = tmp_path / "plans" / "202612"
    plans_dir.mkdir(parents=True)
    legend_file = plans_dir / "legend_prog.md"
    child_file = plans_dir / "child_epic.md"
    legend_file.write_text(SASE_1YX_LEGEND_PLAN, encoding="utf-8")
    child_file.write_text(
        "---\ntier: epic\ntitle: Child\ngoal: Deliver child\n"
        "phases:\n  - id: a\n    title: A\n    depends_on: []\n    size: small\n---\n"
        "- **PARENT:** [202612/legend_prog.md](legend_prog.md)\n\n# Plan\n",
        encoding="utf-8",
    )

    store = SddStore(storage="local", sdd_dir=tmp_path, repo_root=tmp_path)
    normalizer = PlanReferenceNormalizer(store, tmp_path)
    nodes = scan_plan_tree(normalizer)
    assert "plan:202612/legend_prog.md" in nodes
    assert nodes["plan:202612/legend_prog.md"].tier == "legend"
    assert nodes["plan:202612/child_epic.md"].parent == "plan:202612/legend_prog.md"

    agents: dict[str, dict[str, AgentAssociationRef]] = {
        "plan:202612/child_epic.md": {"worker": AgentAssociationRef(label="worker")}
    }
    commits: dict[str, dict[str, Any]] = {}
    roll_up_epics(agents, commits, nodes)
    assert "worker" in agents["plan:202612/legend_prog.md"]

    archive_row = SimpleNamespace(
        kind="archive",
        archive=SimpleNamespace(
            plan=SimpleNamespace(kind="legend", relpath="202612/legend_prog.md")
        ),
        match=None,
        archive_role=None,
        role=None,
    )
    assert (
        reference_for_entry_target(
            "plans",
            ("plan", "alpha", "archive", "202612/legend_prog.md"),
            context=ArtifactRefContext(
                document_roots=(),
                chats_root=tmp_path,
                artifact_index_path=tmp_path / "index.db",
                repositories=(),
                projects=(),
            ),
            row=archive_row,
        )
        == "plan:202612/legend_prog.md"
    )

    described = _describe_row(
        {
            "action": "EpicApproval",
            "action_data": {"plan_tier": "legend", "agent_name": "planner"},
            "timestamp": "",
        },
        str(legend_file),
    )
    assert described.startswith("legend · ")


def test_legend_display_model_row_task_parent_and_status_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from sase.ace.tui.models._agent_associated_plan_summary import _effective_tier
    from sase.ace.tui.models._loaders._meta_enrichment_status import (
        plan_enrichment_status,
    )
    from sase.core.agent_scan_wire import AgentMetaWire
    from sase.integrations._agent_list_entry_status import _plan_status
    from sase.main._plan_propose_archive import archive_plan_draft
    from sase.sdd._plan_display_loading import load_plan_display
    from sase.sdd._plan_display_rendering import PLAN_MODEL_ROW_LABEL, plan_field_rows

    plan_text = SASE_1YX_LEGEND_PLAN.replace(
        "research: ",
        'model: "@xlarge"\nresearch: ',
        1,
    )
    plan_file = tmp_path / "legend_model.md"
    plan_file.write_text(plan_text, encoding="utf-8")

    display = load_plan_display(plan_file)
    labels = {label: value.plain for label, value in plan_field_rows(display)}
    assert labels.get(PLAN_MODEL_ROW_LABEL) == "@xlarge"

    assert (
        _effective_tier(
            SimpleNamespace(plan_action="epic", plan_committed=True),  # type: ignore[arg-type]
            "legend",
        )
        == "legend"
    )
    assert (
        plan_enrichment_status(
            plan_approved=True,
            plan_action="epic",
            plan_submitted=True,
            auto_approved=False,
            plan_tier="legend",
        )
        == "LEGEND APPROVED"
    )
    assert (
        plan_enrichment_status(
            plan_approved=False,
            plan_action="epic_failed",
            plan_submitted=True,
            auto_approved=False,
            plan_tier="legend",
        )
        == "LEGEND FAILED"
    )
    assert (
        _plan_status(
            AgentMetaWire(
                plan_approved=True,
                plan_action="epic",
                plan_path=str(plan_file),
            )
        )
        == "LEGEND APPROVED"
    )
    assert (
        _plan_status(
            AgentMetaWire(
                plan_approved=False,
                plan_action="epic_failed",
                plan_path=str(plan_file),
            )
        )
        == "LEGEND FAILED"
    )

    draft = tmp_path / "sase_plan_task_legend.md"
    draft.write_text(SASE_1YX_LEGEND_PLAN, encoding="utf-8")
    archived_target = tmp_path / "archived" / "sase_plan_task_legend.md"
    archived_target.parent.mkdir()
    monkeypatch.setattr("sase.file_references.format_with_prettier", lambda text: text)
    monkeypatch.setattr("sase.bead.attribution.acting_agent_name", lambda: "planner")
    monkeypatch.setattr(
        "sase.agent.identity.resolve_turn_model_label", lambda _d: "claude/opus"
    )
    monkeypatch.setattr(
        "sase.sdd.plan_project.plan_project_for_artifacts_dir", lambda _d: "sase"
    )
    monkeypatch.setattr(
        "sase.workflows.commit.bead_hooks.bead_status_fact",
        lambda _bead, _cwd: "in_progress",
    )
    monkeypatch.setattr(
        "sase.main._plan_propose_archive.formatted_plan_failure",
        lambda *_a, **_kw: None,
    )

    def _move(src: str) -> Path:
        archived_target.write_text(
            Path(src).read_text(encoding="utf-8"), encoding="utf-8"
        )
        return archived_target

    monkeypatch.setattr("sase.llm_provider._plan_utils.move_plan_to_sase", _move)

    validation = validate_plan(SASE_1YX_LEGEND_PLAN, "legend")
    result_path = archive_plan_draft(
        draft_path=draft,
        content_text=SASE_1YX_LEGEND_PLAN,
        restore_text=SASE_1YX_LEGEND_PLAN,
        target_tier="legend",
        artifacts_dir=str(tmp_path),
        authored_validation=validation,
        agent_bead="sase-task-1",
    )
    assert "parent_bead: sase-task-1" in result_path.read_text(encoding="utf-8")
