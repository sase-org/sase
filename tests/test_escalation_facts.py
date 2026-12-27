"""Launch facts, pinned-session derivation, and escalation lineage metadata."""

from __future__ import annotations

from pathlib import Path
import pytest

from sase.agent.escalation_facts import gather_escalation_facts
from sase.agent.escalation_lineage import (
    EscalationLineage,
    read_escalation_lineage,
    write_escalation_lineage,
)
from sase.llm_provider.launch_selection import LaunchSelection
from sase.macro.directives import PromptDirectives
from sase.macro.workflow_executor_steps_prompt_launch import (
    update_root_agent_meta_from_launch,
)


def _write_launch_metadata(
    artifacts_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    explicit_concrete_model_directive: bool,
) -> None:
    from sase.axe._run_agent_runner_bootstrap_meta import write_bootstrap_agent_meta

    monkeypatch.setenv("SASE_PROMPT_ORIGIN", "typed")
    monkeypatch.setenv("SASE_PROMPT_SOURCE_SURFACE", "cli")
    monkeypatch.setattr(
        "sase.axe.runner_lifecycle_phase.boot_code_identity",
        lambda: ({"revision": "test"}, "2026-01-01T00:00:00Z", None),
    )
    monkeypatch.setattr(
        "sase.axe.runner_boot_meta.restamp_hijack_capability", lambda _meta: None
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_runner_setup_meta.update_agent_artifact_index_for_marker_mutation",
        lambda _path: None,
    )
    write_bootstrap_agent_meta(
        str(artifacts_dir),
        output_path=str(artifacts_dir / "output.txt"),
        refreshed=False,
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_helpers.update_agent_artifact_index_for_marker_mutation",
        lambda _path: None,
    )
    update_root_agent_meta_from_launch(
        str(artifacts_dir),
        directives=PromptDirectives(model="claude/opus"),
        launch_selection=LaunchSelection(
            provider="claude",
            model="opus",
            reasoning_effort="xhigh",
            effort_explicit=False,
            explicit_concrete_model_directive=explicit_concrete_model_directive,
        ),
    )


@pytest.mark.parametrize(
    ("explicit", "expected_pinned"),
    [(True, True), (False, False)],
)
def test_gatherer_reads_real_launch_metadata_and_pinned_root_fact(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    explicit: bool,
    expected_pinned: bool,
) -> None:
    from sase.config.escalation import EscalationConfig

    artifacts_dir = tmp_path / "root"
    artifacts_dir.mkdir()
    _write_launch_metadata(
        artifacts_dir,
        monkeypatch,
        explicit_concrete_model_directive=explicit,
    )
    monkeypatch.setattr(
        "sase.agent.escalation_facts.get_escalation_config",
        lambda: EscalationConfig(),
    )
    monkeypatch.setattr(
        "sase.agent.escalation_facts.get_max_agent_pipe_chain", lambda: 8
    )
    monkeypatch.setattr(
        "sase.agent.escalation_facts.build_alias_candidates",
        lambda ladder: {rung: ["claude/opus@xhigh"] for rung in ladder},
    )

    facts = gather_escalation_facts(artifacts_dir, incidents_used=0)

    assert facts.model_facts["provider"] == "claude"
    assert facts.model_facts["model"] == "opus"
    assert facts.model_facts["effort"] == "xhigh"
    assert facts.policy["pinned"] is expected_pinned
    assert facts.policy["respect_pinned_models"] is True
    assert facts.decision_request("question")["trigger"] == "question"
    assert facts.decision_request("question")["schema_version"] == 1


def test_lineage_writer_and_reader_use_agent_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.axe.run_agent_runner_setup import write_agent_meta

    artifacts_dir = tmp_path / "agent"
    artifacts_dir.mkdir()
    monkeypatch.setattr(
        "sase.axe.run_agent_runner_setup_meta.update_agent_artifact_index_for_marker_mutation",
        lambda _path: None,
    )
    write_agent_meta(str(artifacts_dir), {"name": "worker"})
    monkeypatch.setattr(
        "sase.axe.run_agent_helpers.update_agent_artifact_index_for_marker_mutation",
        lambda _path: None,
    )
    expected = EscalationLineage(
        incident_id="incident-1",
        trigger="question",
        from_rung="@medium",
        to_rung="@xlarge",
        predecessor="worker",
    )

    write_escalation_lineage(artifacts_dir, expected)

    assert read_escalation_lineage(artifacts_dir) == expected
