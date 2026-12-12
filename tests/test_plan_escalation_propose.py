"""``sase plan propose`` conversion to an escalation pipe at the plan floor."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from sase.agent.escalation_stage import ESCALATION_NAME_TOKEN
from sase.agent.staged_handoff import STAGED_HANDOFF_FILENAME
from sase.main import plan_command_handler
from tests._escalation_helpers import write_stage_meta
from tests._plan_escalation_helpers import ESCALATE_DECISION, patch_plan_stage_core
from tests.conftest import redirect_sase_home
from tests.plan_command_handler_helpers import (
    VALID_EPIC,
    VALID_TALE,
    clear_bead_work_association_env,
    make_artifacts_dir,
)


@pytest.fixture(autouse=True)
def _clear_bead_work_association_env_fixture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_bead_work_association_env(monkeypatch)


def _prepare_propose(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: str
) -> tuple[Path, Path, Path]:
    sase_home = tmp_path / ".sase"
    redirect_sase_home(monkeypatch, sase_home)
    artifacts_dir = make_artifacts_dir(sase_home)
    write_stage_meta(artifacts_dir)
    plan_file = tmp_path / "plan.md"
    plan_file.write_text(content, encoding="utf-8")
    monkeypatch.setenv("SASE_AGENT", "agent-x")
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts_dir))
    return artifacts_dir, plan_file, sase_home


def test_below_floor_tale_converts_before_archive(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    artifacts_dir, plan_file, sase_home = _prepare_propose(
        tmp_path, monkeypatch, VALID_TALE
    )
    patch_plan_stage_core(monkeypatch, decision=dict(ESCALATE_DECISION))
    with (
        patch(
            "sase.file_references.format_with_prettier",
            side_effect=lambda raw: raw,
        ),
        pytest.raises(SystemExit) as staged_exit,
    ):
        plan_command_handler.handle_plan_propose_command(str(plan_file))

    assert staged_exit.value.code == 0
    record = json.loads(
        (artifacts_dir / STAGED_HANDOFF_FILENAME).read_text(encoding="utf-8")
    )
    assert record["kind"] == "pipe"
    assert record["payload"]["name_token"] == ESCALATION_NAME_TOKEN
    assert record["payload"]["escalation"]["trigger"] == "tale_plan"
    assert "sase plan propose" in record["payload"]["prompt"]
    # The draft is carried, never archived: the scratch file is untouched.
    assert plan_file.read_text(encoding="utf-8") == VALID_TALE
    assert list((sase_home / "plans").rglob("*.md")) == []
    output = capsys.readouterr().out
    assert "Staged escalation to @large (below tale plan floor)" in output
    assert output.rstrip().endswith("Finish with /sase_final.")


def test_below_floor_epic_converts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts_dir, plan_file, _sase_home = _prepare_propose(
        tmp_path, monkeypatch, VALID_EPIC
    )
    patch_plan_stage_core(monkeypatch, decision=dict(ESCALATE_DECISION))
    with (
        patch(
            "sase.file_references.format_with_prettier",
            side_effect=lambda raw: raw,
        ),
        pytest.raises(SystemExit) as staged_exit,
    ):
        plan_command_handler.handle_plan_propose_command(str(plan_file))

    assert staged_exit.value.code == 0
    record = json.loads(
        (artifacts_dir / STAGED_HANDOFF_FILENAME).read_text(encoding="utf-8")
    )
    assert record["kind"] == "pipe"
    assert record["payload"]["escalation"]["trigger"] == "epic_plan"


def test_at_floor_stages_plan_with_asker_rank(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts_dir, plan_file, sase_home = _prepare_propose(
        tmp_path, monkeypatch, VALID_TALE
    )
    patch_plan_stage_core(
        monkeypatch,
        decision={"verdict": "proceed", "policy_digest": "applied-plan-digest"},
    )
    with (
        patch(
            "sase.file_references.format_with_prettier",
            side_effect=lambda raw: raw,
        ),
        pytest.raises(SystemExit) as staged_exit,
    ):
        plan_command_handler.handle_plan_propose_command(str(plan_file))

    assert staged_exit.value.code == 0
    record = json.loads(
        (artifacts_dir / STAGED_HANDOFF_FILENAME).read_text(encoding="utf-8")
    )
    assert record["kind"] == "plan"
    assert record["payload"]["asker_rank"]["rung"] == "@medium"
    assert record["payload"]["asker_rank"]["trigger"] == "tale_plan"
    assert record["payload"]["asker_rank"]["policy_digest"] == "applied-plan-digest"
    assert Path(record["payload"]["plan_file"]).is_file()
    assert not plan_file.exists()


def test_auto_below_floor_converts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts_dir, plan_file, _sase_home = _prepare_propose(
        tmp_path, monkeypatch, VALID_TALE
    )
    write_stage_meta(artifacts_dir, approve=True)
    patch_plan_stage_core(monkeypatch, decision=dict(ESCALATE_DECISION))
    with (
        patch(
            "sase.file_references.format_with_prettier",
            side_effect=lambda raw: raw,
        ),
        pytest.raises(SystemExit) as staged_exit,
    ):
        plan_command_handler.handle_plan_propose_command(str(plan_file))

    assert staged_exit.value.code == 0
    record = json.loads(
        (artifacts_dir / STAGED_HANDOFF_FILENAME).read_text(encoding="utf-8")
    )
    assert record["kind"] == "pipe"


def test_auto_at_floor_stages_plan_as_today(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    artifacts_dir, plan_file, _sase_home = _prepare_propose(
        tmp_path, monkeypatch, VALID_TALE
    )
    write_stage_meta(artifacts_dir, approve=True)
    patch_plan_stage_core(monkeypatch, decision={"verdict": "proceed"})
    with (
        patch(
            "sase.file_references.format_with_prettier",
            side_effect=lambda raw: raw,
        ),
        pytest.raises(SystemExit) as staged_exit,
    ):
        plan_command_handler.handle_plan_propose_command(str(plan_file))

    assert staged_exit.value.code == 0
    record = json.loads(
        (artifacts_dir / STAGED_HANDOFF_FILENAME).read_text(encoding="utf-8")
    )
    assert record["kind"] == "plan"
    output = capsys.readouterr().out
    assert "Staged plan proposal" in output


def test_lineage_plan_forwards_after_handoff_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts_dir, plan_file, _sase_home = _prepare_propose(
        tmp_path, monkeypatch, VALID_TALE
    )
    write_stage_meta(
        artifacts_dir,
        escalation_lineage={
            "incident_id": "inc-plan-forward",
            "trigger": "question",
            "from_rung": "@medium",
            "to_rung": "@xlarge",
            "predecessor": "sess--code",
        },
    )
    patch_plan_stage_core(
        monkeypatch,
        decision={"verdict": "proceed", "policy_digest": "forward-plan-digest"},
    )
    order: list[str] = []
    monkeypatch.setattr(
        "sase.agent.staged_handoff.write_staged_handoff",
        lambda *_args, **_kwargs: order.append("write"),
    )
    monkeypatch.setattr(
        "sase.agent.escalation_stage.forward_escalation_incident",
        lambda *_args, **_kwargs: order.append("forward"),
    )

    with (
        patch("sase.file_references.format_with_prettier", side_effect=lambda raw: raw),
        pytest.raises(SystemExit) as staged_exit,
    ):
        plan_command_handler.handle_plan_propose_command(str(plan_file))

    assert staged_exit.value.code == 0
    assert order == ["write", "forward"]


def test_auto_approved_lineage_plan_is_not_forwarded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts_dir, plan_file, _sase_home = _prepare_propose(
        tmp_path, monkeypatch, VALID_TALE
    )
    write_stage_meta(
        artifacts_dir,
        approve=True,
        escalation_lineage={
            "incident_id": "inc-plan-auto",
            "trigger": "question",
            "from_rung": "@medium",
            "to_rung": "@xlarge",
            "predecessor": "sess--code",
        },
    )
    patch_plan_stage_core(monkeypatch, decision={"verdict": "proceed"})
    forwarded: list[str] = []
    monkeypatch.setattr(
        "sase.agent.escalation_stage.forward_escalation_incident",
        lambda incident_id, **_kwargs: forwarded.append(incident_id),
    )

    with (
        patch("sase.file_references.format_with_prettier", side_effect=lambda raw: raw),
        pytest.raises(SystemExit) as staged_exit,
    ):
        plan_command_handler.handle_plan_propose_command(str(plan_file))

    assert staged_exit.value.code == 0
    assert forwarded == []


def test_failed_plan_handoff_write_does_not_forward(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agent.staged_handoff import StagedHandoffError

    artifacts_dir, plan_file, _sase_home = _prepare_propose(
        tmp_path, monkeypatch, VALID_TALE
    )
    write_stage_meta(
        artifacts_dir,
        escalation_lineage={
            "incident_id": "inc-plan-failed-write",
            "trigger": "question",
            "from_rung": "@medium",
            "to_rung": "@xlarge",
            "predecessor": "sess--code",
        },
    )
    patch_plan_stage_core(monkeypatch, decision={"verdict": "proceed"})
    monkeypatch.setattr(
        "sase.agent.staged_handoff.write_staged_handoff",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            StagedHandoffError("stage write failed")
        ),
    )
    forwarded: list[str] = []
    monkeypatch.setattr(
        "sase.agent.escalation_stage.forward_escalation_incident",
        lambda incident_id, **_kwargs: forwarded.append(incident_id),
    )

    with (
        patch("sase.file_references.format_with_prettier", side_effect=lambda raw: raw),
        pytest.raises(SystemExit) as staged_exit,
    ):
        plan_command_handler.handle_plan_propose_command(str(plan_file))

    assert staged_exit.value.code == 1
    assert forwarded == []


def test_fail_open_stages_plan_with_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts_dir, plan_file, _sase_home = _prepare_propose(
        tmp_path, monkeypatch, VALID_TALE
    )
    patch_plan_stage_core(
        monkeypatch,
        decision={
            "verdict": "fail_open",
            "reason": "no candidate",
            "policy_digest": "fail-open-plan-digest",
        },
    )
    with (
        patch(
            "sase.file_references.format_with_prettier",
            side_effect=lambda raw: raw,
        ),
        pytest.raises(SystemExit) as staged_exit,
    ):
        plan_command_handler.handle_plan_propose_command(str(plan_file))

    assert staged_exit.value.code == 0
    record = json.loads(
        (artifacts_dir / STAGED_HANDOFF_FILENAME).read_text(encoding="utf-8")
    )
    assert record["kind"] == "plan"
    assert (
        record["payload"]["escalation_unavailable"]
        == "escalation unavailable: no candidate"
    )
    assert record["payload"]["asker_rank"]["policy_digest"] == "fail-open-plan-digest"
