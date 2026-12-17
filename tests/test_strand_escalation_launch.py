"""Replay-safe durable launcher tests for strand escalation."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from sase.agent.strand_escalation_launch import (
    ESCALATION_LINEAGE_ENV,
    _build_strand_escalation_prompt,
    _strand_session_suffix,
    already_escalated_reason,
    launch_strand_escalation,
    planned_strand_successor_name,
)


PROJECT = "strand-demo"


def _write_bare_git_project(project: str = PROJECT) -> None:
    """Register a real on-disk project the tag catalog resolves to ``#git:``."""
    from sase.core.paths import sase_projects_dir
    from sase.project_tags.catalog import _clear_project_tag_catalog_cache

    root = sase_projects_dir() / project
    (root / "checkout" / ".git").mkdir(parents=True)
    (root / f"{project}.sase").write_text(
        f"BARE_REPO_DIR: {root / 'repo.git'}\nWORKSPACE_DIR: {root / 'checkout'}\n",
        encoding="utf-8",
    )
    _clear_project_tag_catalog_cache()


@pytest.fixture(name="strand_project")
def _strand_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    _write_bare_git_project()
    return PROJECT


def test_already_escalated_reason_is_stable() -> None:
    assert already_escalated_reason("@xlarge") == "already escalated to @xlarge"


def test_prompt_pins_the_concrete_floor_model(strand_project: str) -> None:
    prompt = _build_strand_escalation_prompt(
        project=strand_project,
        incident_id="inc-42",
        leaf_id="sase-1x4.6",
        last_turn="agent-a",
        cause="kept",
        concrete_model="claude/opus@xhigh",
    )

    assert prompt.startswith(f"%model:claude/opus@xhigh +{strand_project} ")
    assert "%id(escalation-inc-42, bead=sase-1x4.6)" in prompt
    assert "#fork(agent-a, target=turn)" in prompt
    assert "Continue stranded phase `sase-1x4.6`" in prompt


def test_prompt_launches_in_the_bead_project_and_never_home(
    strand_project: str,
) -> None:
    from sase.macro import normalize_default_vcs_workflow
    from sase.project_aliases import canonicalize_project_aliases_in_prompt
    from sase.project_tags import effective_vcs_workflow_tag

    prompt = _build_strand_escalation_prompt(
        project=strand_project,
        incident_id="inc-42",
        leaf_id="sase-1x4.6",
        last_turn="agent-a",
        cause="kept",
        concrete_model="claude/opus@xhigh",
    )

    assert normalize_default_vcs_workflow(prompt) == prompt
    assert "#git:home" not in normalize_default_vcs_workflow(prompt)
    assert (effective_vcs_workflow_tag(prompt) or "").strip() == f"#git:{PROJECT}"
    # The launcher expands tags before it normalizes; both orders must agree.
    launched = normalize_default_vcs_workflow(
        canonicalize_project_aliases_in_prompt(prompt)
    )
    assert "#git:home" not in launched
    assert f"#git:{PROJECT} " in launched


def test_session_attached_prompt_uses_short_member_and_exact_turn(
    strand_project: str,
) -> None:
    prompt = _build_strand_escalation_prompt(
        project=strand_project,
        incident_id="inc-42",
        leaf_id="sase-1x4.6",
        last_turn="agent-a",
        cause="kept",
        concrete_model="claude/opus@xhigh",
        payload={"attach_session": "session-root", "attach_suffix": "esc_abc12345"},
    )

    assert "%id(esc_abc12345, session=session-root, bead=sase-1x4.6)" in prompt
    assert "#fork(agent-a, target=turn)" in prompt
    assert "%tab:" not in prompt


def test_standalone_prompt_keeps_predecessor_tab_and_vcs_ref(
    strand_project: str, tmp_path: Path
) -> None:
    artifacts = tmp_path / "turn"
    artifacts.mkdir()
    (artifacts / "agent_meta.json").write_text(
        json.dumps({"agent_tab": "epic", "vcs_ref": ["git", "feature-branch"]}),
        encoding="utf-8",
    )
    prompt = _build_strand_escalation_prompt(
        project=strand_project,
        incident_id="inc-42",
        leaf_id="sase-1x4.6",
        last_turn="agent-a",
        cause="kept",
        concrete_model="claude/opus@xhigh",
        last_turn_artifact_dir=str(artifacts),
    )

    assert prompt.startswith("%model:claude/opus@xhigh #git:feature-branch %tab:epic ")
    assert "#fork(agent-a, target=turn)" in prompt


def test_strand_session_suffix_is_valid_and_bounded() -> None:
    assert _strand_session_suffix("8496cbbc-f125-4ba4-8fe6-0f4a8420ee84") == (
        "esc_8496cbbc"
    )
    long_suffix = _strand_session_suffix("incident id with / many characters " * 3)
    assert len(long_suffix) <= 24
    assert long_suffix.startswith("esc_")
    assert all(char.isalnum() or char == "_" for char in long_suffix)


def test_planned_successor_name_uses_attached_session_when_present() -> None:
    assert (
        planned_strand_successor_name(
            {
                "incident_id": "inc-42",
                "payload": {
                    "attach_session": "session-root",
                    "attach_suffix": "esc_1234abcd",
                },
            }
        )
        == "session-root--esc_1234abcd"
    )
    assert planned_strand_successor_name({"incident_id": "inc-42"}) == (
        "escalation-inc-42"
    )


def test_reservation_persists_owner_and_attachable_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.agent.strand_escalation_launch import reserve_strand_escalation_incident

    seen: dict[str, object] = {}
    monkeypatch.setattr("sase.agent.escalation_ledger.stamp_event", lambda event: event)
    monkeypatch.setattr(
        "sase.agent.escalation_ledger.apply_incident_event",
        lambda event: {"incident": event},
    )

    def _attach(**kwargs: object) -> tuple[str, str]:
        seen.update(kwargs)
        return "session-root", str(kwargs["suffix"])

    monkeypatch.setattr(
        "sase.agent.strand_escalation_launch._resolve_attachable_strand_session",
        _attach,
    )
    incident = reserve_strand_escalation_incident(
        "demo",
        bead_id="sase-demo.1",
        stranded_since=1.0,
        last_turn="session-root--plan",
        last_turn_artifact_dir=None,
        cause="kept",
        episode_key={"bead_id": "sase-demo.1"},
        decision={"from_rung": "@small", "to_rung": "@xlarge"},
        predecessor="session-root--plan",
        stranded_assignee="session-root",
        session="session-root",
    )

    assert seen["candidate_session"] == "session-root"
    assert incident["payload"]["stranded_assignee"] == "session-root"
    assert incident["payload"]["attach_session"] == "session-root"
    assert incident["payload"]["attach_suffix"].startswith("esc_")


@pytest.mark.parametrize("project", ["no-such-project", "providerless"])
def test_prompt_refuses_a_project_that_cannot_launch(
    strand_project: str, project: str
) -> None:
    from sase.core.paths import sase_projects_dir
    from sase.project_tags.catalog import _clear_project_tag_catalog_cache

    # ``providerless`` is in the catalog, but no workspace plugin claims it.
    root = sase_projects_dir() / "providerless"
    root.mkdir(parents=True)
    (root / "providerless.sase").write_text("NAME: x\n", encoding="utf-8")
    _clear_project_tag_catalog_cache()

    with pytest.raises(ValueError, match=project):
        _build_strand_escalation_prompt(
            project=project,
            incident_id="inc-42",
            leaf_id="sase-1x4.6",
            last_turn="agent-a",
            cause="kept",
            concrete_model="claude/opus@xhigh",
        )


def test_prompt_identity_is_parsed_and_found_by_real_agent_lookup(
    strand_project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agent.launch_validation import (
        iter_explicit_launch_name_directives,
        preflight_launch_name_requests,
    )
    from sase.agent.names import find_named_agent
    from sase.core.agent_identity_facade import AgentIdentitySnapshot
    from sase.core.agent_scan_facade import (
        default_agent_artifact_index_path,
        rebuild_agent_artifact_index,
    )
    from sase.core.paths import sase_projects_dir

    prompt = _build_strand_escalation_prompt(
        project=strand_project,
        incident_id="inc-42",
        leaf_id="sase-1x4.6",
        last_turn="agent-a",
        cause="kept",
        concrete_model="claude/opus@xhigh",
    )
    preflight_launch_name_requests([prompt])
    parsed = iter_explicit_launch_name_directives(prompt)
    assert len(parsed) == 1
    assert parsed[0].name == "escalation-inc-42"
    assert parsed[0].bead_id == "sase-1x4.6"

    monkeypatch.setattr(
        AgentIdentitySnapshot,
        "current",
        classmethod(lambda _cls: AgentIdentitySnapshot.unconfigured()),
    )
    artifact_dir = (
        sase_projects_dir() / "demo" / "artifacts" / "ace-run" / "20261212000000"
    )
    artifact_dir.mkdir(parents=True)
    (artifact_dir / "agent_meta.json").write_text(
        json.dumps({"name": parsed[0].name}), encoding="utf-8"
    )
    (artifact_dir / "done.json").write_text(
        json.dumps({"outcome": "completed"}), encoding="utf-8"
    )
    rebuild_agent_artifact_index(
        default_agent_artifact_index_path(), sase_projects_dir()
    )

    successor = find_named_agent(parsed[0].name)
    assert successor is not None
    assert successor.name == "escalation-inc-42"
    assert successor.artifacts_dir == str(artifact_dir)


def test_launcher_submits_stable_custodied_proc_with_lineage(
    strand_project: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sase.dev_update.code_swap_lock as code_swap_lock
    import sase.workspace_provider.lease as lease_module

    lease = SimpleNamespace(checkout_dir=Path("/workspace/project"))
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        code_swap_lock,
        "guarded_exec_argv",
        lambda argv: ["guarded", *argv],
    )
    monkeypatch.setattr(
        lease_module,
        "acquire_operational_lease",
        lambda project, **kwargs: (
            captured.update({"project": project, "lease_kwargs": kwargs}) or lease
        ),
    )
    monkeypatch.setattr(
        lease_module,
        "submit_via_lease",
        lambda request, actual_lease: (
            captured.update({"request": request, "submitted_lease": actual_lease})
            or SimpleNamespace(proc_id="escalation-strand-inc-42")
        ),
    )

    proc = launch_strand_escalation(
        strand_project,
        "sase-1x4.6",
        incident={
            "incident_id": "inc-42",
            "trigger": "strand",
            "from_rung": "@medium",
            "to_rung": "@xlarge",
            "concrete": "claude/opus@xhigh",
            "predecessor": "agent-a",
        },
        last_turn="agent-a",
        cause="kept",
    )

    request = captured["request"]
    assert proc.proc_id == "escalation-strand-inc-42"
    assert captured["project"] == strand_project
    assert captured["lease_kwargs"] == {
        "workflow": "escalation-strand",
        "holder": "escalation-strand:inc-42",
    }
    assert captured["submitted_lease"] is lease
    assert request.proc_id == "escalation-strand-inc-42"
    assert request.request_fingerprint == "escalation-strand:inc-42"
    assert request.cwd == "/workspace/project"
    assert request.argv[0] == "guarded"
    assert request.env.get("SASE_AGENT_PLANNED_NAME") is None
    assert request.env["SASE_AGENT_PINNED_WORKSPACE_FALLBACK"] == "pool"
    assert "%id(escalation-inc-42, bead=sase-1x4.6)" in request.command[2]
    assert f"+{strand_project} " in request.command[2]
    assert json.loads(request.env[ESCALATION_LINEAGE_ENV]) == {
        "incident_id": "inc-42",
        "trigger": "strand",
        "from_rung": "@medium",
        "to_rung": "@xlarge",
        "predecessor": "agent-a",
    }


def test_reserved_replay_uses_same_launch_and_successor_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.agent.strand_escalation_launch import submit_reserved_strand_escalation

    launches: list[tuple[str, str, str]] = []
    transitions: list[dict[str, str]] = []
    monkeypatch.setattr(
        "sase.agent.strand_escalation_launch.launch_strand_escalation",
        lambda _project, _bead, *, incident, last_turn, cause: (
            launches.append((str(incident["incident_id"]), last_turn, cause))
            or SimpleNamespace(proc_id="escalation-strand-inc-42")
        ),
    )
    monkeypatch.setattr(
        "sase.agent.escalation_ledger.launch_incident",
        lambda **fields: (
            transitions.append(fields) or {"incident": {"state": "launched"}}
        ),
    )
    incident = {
        "incident_id": "inc-42",
        "trigger": "strand",
        "staged_identity": "strand:inc-42",
        "payload": {
            "project": "demo",
            "bead_id": "sase-demo.1",
            "last_turn": "agent-a",
            "cause": "kept",
        },
    }

    submit_reserved_strand_escalation(incident)
    submit_reserved_strand_escalation(incident)

    assert launches == [("inc-42", "agent-a", "kept")] * 2
    assert [item["launch_identity"] for item in transitions] == [
        "escalation-strand-inc-42",
        "escalation-strand-inc-42",
    ]
    assert [item["successor"] for item in transitions] == [
        "escalation-inc-42",
        "escalation-inc-42",
    ]

    attached = dict(incident)
    attached["payload"] = {
        **incident["payload"],
        "attach_session": "session-root",
        "attach_suffix": "esc_1234abcd",
    }
    submit_reserved_strand_escalation(attached)
    assert transitions[-1]["successor"] == "session-root--esc_1234abcd"
