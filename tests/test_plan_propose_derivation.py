"""``sase plan propose`` derives candidate links for the archived plan."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from sase.agent.bead_binding import bind_turn_bead
from sase.main.plan_propose_handler import _proposal_bead_inputs
from sase.sdd.artifact_link_store import ArtifactLinkStore
from tests.conftest import redirect_sase_home
from tests.sdd._artifact_link_event_helpers import (
    install_fake_artifact_link_event_drain,
)
from tests.plan_command_handler_helpers import (
    clear_bead_work_association_env,
    invoke_plan as _invoke_plan,
    make_artifacts_dir as _make_artifacts_dir,
    read_staged_plan_payload as _read_staged_plan_payload,
)

_PLAN_WITH_BEAD = """---
tier: tale
title: Ship the planned change
goal: Ship the planned change
size: small
bead_id: sase-xx
---
# Plan

body
"""


@pytest.fixture(autouse=True)
def _clear_bead_work_association_env(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_bead_work_association_env(monkeypatch)


@pytest.fixture(autouse=True)
def _fake_artifact_link_event_drain(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_artifact_link_event_drain(monkeypatch)


def test_derives_an_implements_row_for_the_archived_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sase_home = tmp_path / ".sase"
    redirect_sase_home(monkeypatch, sase_home)
    artifacts_dir = _make_artifacts_dir(sase_home)
    plan_file = tmp_path / "my_plan.md"
    plan_file.write_text(_PLAN_WITH_BEAD, encoding="utf-8")
    monkeypatch.setenv("SASE_AGENT", "agent-x")
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts_dir))
    store = ArtifactLinkStore(
        project_key="test-project", sidecar_roots={"plan": sase_home / "plans"}
    )
    monkeypatch.setattr(
        "sase.sdd.artifact_link_store.resolve_artifact_link_store", lambda: store
    )
    monkeypatch.setattr(
        "sase.sdd.artifact_link_derivation._known_bead_ids",
        lambda _store: frozenset({"sase-xx"}),
    )

    with (
        patch("sase.file_references.format_with_prettier", side_effect=lambda raw: raw),
    ):
        assert _invoke_plan(plan_file) == 0

    rows = store.load_aggregate()["rows"]
    assert len(rows) == 1
    assert rows[0]["relation"] == "implements"
    assert rows[0]["target_ref"] == "bead:sase-xx"
    payload = _read_staged_plan_payload(artifacts_dir)
    archived_name = Path(payload["plan_file"]).name
    assert rows[0]["source_ref"].endswith(archived_name)


def test_plan_propose_reads_a_live_mid_turn_bead_binding(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifacts_dir = tmp_path / "artifacts"
    artifacts_dir.mkdir()
    (artifacts_dir / "agent_meta.json").write_text(
        '{"name": "agent-x"}', encoding="utf-8"
    )
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts_dir))
    clear_bead_work_association_env(monkeypatch)
    monkeypatch.setattr(
        "sase.agent._staged_handoff_admission._native_helper_is_active",
        lambda: False,
    )
    monkeypatch.setattr(
        "sase.core.agent_artifact_index_lifecycle.update_agent_artifact_index_for_marker_mutation",
        lambda _path: None,
    )
    bind_turn_bead(artifacts_dir, "sase-bound.1", env={})

    bead_inputs = _proposal_bead_inputs(str(artifacts_dir))

    assert bead_inputs["agent_bead"] == "sase-bound.1"
    assert bead_inputs["active_bead"] == "sase-bound.1"
