"""Metadata tests for agent directive extraction."""

import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from sase.agent.batch_predecessor import (
    SASE_AGENT_PREDECESSOR_CONTEXT_ENV,
    batch_predecessor_context,
    encode_batch_predecessor_context,
)
from sase.macro.models import Macro
from tests._agent_names_extract_fixtures import mock_provider, run_extract


def _predecessor_context_payload(
    tmp_path: Path,
    *,
    name: str | None = "builder",
) -> dict[str, object]:
    context = batch_predecessor_context(
        project_name="test",
        timestamp="260501_120000",
        artifact_dir=str(tmp_path / "previous_artifacts"),
        name=name,
    )
    return json.loads(encode_batch_predecessor_context(context))


class TestExtractDirectivesMetadata:
    def test_preserves_phase_launch_metadata_across_refreshed_extract(
        self, tmp_path: Path
    ) -> None:
        artifacts = tmp_path / "artifacts"
        artifacts.mkdir()
        timestamp = "2026-07-13T16:00:00+00:00"
        durable_metadata = {
            "wait_completed_at": timestamp,
            "sdd_plan_path": "sdd/plans/202607/epic.md",
            "epic_bead_id": "sase-6k",
            "phase_bead_id": "sase-6k.3",
            "bead_id": "sase-6k.3",
            "plan_committed": True,
            "agent_session": "sase-6k",
            "agent_session_role": "phase",
            "agent_session_parallel": True,
            "parent_timestamp": "20260713150000",
            "workspace_num": 11,
        }
        (artifacts / "agent_meta.json").write_text(
            json.dumps({"pid": 123, **durable_metadata}),
            encoding="utf-8",
        )

        result = run_extract(
            tmp_path,
            env_auto_dismiss=True,
            prompt="%wait(60s)\ndo stuff",
        )

        for key, value in durable_metadata.items():
            assert result["info"].meta[key] == value
            assert result["meta"][key] == value

    def test_persists_wait_runners_metadata(self, tmp_path: Path) -> None:
        result = run_extract(
            tmp_path,
            env_auto_dismiss=True,
            prompt="%queue(capacity=1)\ndo stuff",
        )

        assert result["info"].wait_runners == 1
        assert result["meta"]["queue_capacity"] == 1
        assert result["meta"]["queue_capacity_explicit"] is True

    def test_persists_capacity_multiplier_metadata(self, tmp_path: Path) -> None:
        result = run_extract(
            tmp_path,
            env_auto_dismiss=True,
            prompt="%queue(capacity=1.5x)\ndo stuff",
        )

        assert result["info"].wait_runners is None
        assert result["info"].queue_capacity_multiplier == 1.5
        assert result["meta"]["queue_capacity_multiplier"] == 1.5
        assert "queue_capacity" not in result["meta"]
        assert "queue_capacity_explicit" not in result["meta"]

    def test_persists_explicit_wait_priority_metadata(self, tmp_path: Path) -> None:
        result = run_extract(
            tmp_path,
            env_auto_dismiss=True,
            prompt="%queue(priority=20)\ndo stuff",
        )

        assert result["info"].wait_priority == 20
        assert result["meta"]["wait_priority"] == 20

    def test_omitted_wait_priority_is_not_persisted(self, tmp_path: Path) -> None:
        result = run_extract(tmp_path, env_auto_dismiss=True)

        assert result["info"].wait_priority is None
        assert "wait_priority" not in result["meta"]
        assert result["info"].queue_weight == 1.0
        assert result["info"].queue_weight_explicit is False
        assert result["meta"]["queue_weight"] == 1.0
        assert result["meta"]["queue_weight_explicit"] is False

    def test_persists_explicit_queue_weight_metadata(self, tmp_path: Path) -> None:
        result = run_extract(
            tmp_path,
            env_auto_dismiss=True,
            prompt="%queue(weight=0.25)\ndo stuff",
        )

        assert result["info"].queue_weight == 0.25
        assert result["info"].queue_weight_explicit is True
        assert result["meta"]["queue_weight"] == 0.25
        assert result["meta"]["queue_weight_explicit"] is True

    def test_fresh_explicit_queue_weight_overrides_preserved_metadata(
        self, tmp_path: Path
    ) -> None:
        artifacts = tmp_path / "artifacts"
        artifacts.mkdir()
        (artifacts / "agent_meta.json").write_text(
            json.dumps(
                {
                    "pid": 123,
                    "queue_weight": 2.0,
                    "queue_weight_explicit": False,
                }
            ),
            encoding="utf-8",
        )

        result = run_extract(
            tmp_path,
            env_auto_dismiss=True,
            prompt="%queue(weight=0.25)\ndo stuff",
        )

        assert result["info"].queue_weight == 0.25
        assert result["info"].queue_weight_explicit is True
        assert result["meta"]["queue_weight"] == 0.25
        assert result["meta"]["queue_weight_explicit"] is True

    def test_omitted_queue_weight_inherits_preserved_metadata(
        self, tmp_path: Path
    ) -> None:
        artifacts = tmp_path / "artifacts"
        artifacts.mkdir()
        (artifacts / "agent_meta.json").write_text(
            json.dumps(
                {
                    "pid": 123,
                    "queue_weight": 2.0,
                    "queue_weight_explicit": False,
                }
            ),
            encoding="utf-8",
        )

        result = run_extract(
            tmp_path,
            env_auto_dismiss=True,
            prompt="do stuff",
        )

        assert result["info"].queue_weight == 2.0
        assert result["info"].queue_weight_explicit is False
        assert result["meta"]["queue_weight"] == 2.0
        assert result["meta"]["queue_weight_explicit"] is False

    def test_persists_wait_beads_and_hoods_metadata(self, tmp_path: Path) -> None:
        result = run_extract(
            tmp_path,
            env_auto_dismiss=True,
            prompt="%wait(bead=sase-87.2)\n%wait(hood=sase-11l)\ndo stuff",
        )

        assert result["info"].wait_beads == ["sase-87.2"]
        assert result["info"].wait_hoods == ["sase-11l"]
        assert result["info"].wait_names == []
        assert result["meta"]["wait_for_beads"] == ["sase-87.2"]
        assert result["meta"]["wait_for_hoods"] == ["sase-11l"]
        assert "wait_for" not in result["meta"]

    def test_batch_predecessor_context_binds_bare_wait(
        self,
        tmp_path: Path,
    ) -> None:
        payload = _predecessor_context_payload(tmp_path)

        with (
            patch.dict(
                os.environ,
                {
                    SASE_AGENT_PREDECESSOR_CONTEXT_ENV: json.dumps(payload),
                },
                clear=False,
            ),
            patch(
                "sase.agent.names.get_most_recent_agent_name",
                side_effect=AssertionError("global wait resolver should not run"),
            ),
        ):
            result = run_extract(
                tmp_path,
                env_auto_dismiss=True,
                prompt="%wait\nReview",
            )

        assert result["info"].wait_names == ["builder"]
        assert result["info"].wait_identity_deps == [payload]
        assert result["meta"]["wait_for"] == ["builder"]
        assert result["meta"]["wait_for_artifacts"] == [payload]
        assert result["meta"]["batch_predecessor_context"] == payload

    def test_preserved_batch_predecessor_context_rebinds_refreshed_wait(
        self,
        tmp_path: Path,
    ) -> None:
        artifacts = tmp_path / "artifacts"
        artifacts.mkdir()
        payload = _predecessor_context_payload(tmp_path)
        (artifacts / "agent_meta.json").write_text(
            json.dumps({"pid": 123, "batch_predecessor_context": payload}),
            encoding="utf-8",
        )

        with patch(
            "sase.agent.names.get_most_recent_agent_name",
            side_effect=AssertionError("global wait resolver should not run"),
        ):
            result = run_extract(
                tmp_path,
                env_auto_dismiss=True,
                prompt="%wait\nReview",
            )

        assert result["info"].wait_names == ["builder"]
        assert result["info"].wait_identity_deps == [payload]
        assert result["meta"]["batch_predecessor_context"] == payload

    def test_batch_predecessor_context_binds_local_macro_wait(
        self,
        tmp_path: Path,
    ) -> None:
        from sase.agent.multi_prompt_launcher import _serialize_local_macros
        from sase.axe.run_agent_phases import extract_directives_and_write_meta

        workspace = tmp_path / "workspace"
        artifacts = tmp_path / "artifacts"
        workspace.mkdir()
        artifacts.mkdir()
        macros_path = _serialize_local_macros(
            {"_review": Macro(name="_review", content="%w()\nReview")}
        )
        payload = _predecessor_context_payload(tmp_path, name=None)

        with (
            patch.dict(
                os.environ,
                {
                    "SASE_AGENT_AUTO_DISMISS": "1",
                    "SASE_AGENT_LOCAL_MACROS": macros_path,
                    SASE_AGENT_PREDECESSOR_CONTEXT_ENV: json.dumps(payload),
                },
                clear=False,
            ),
            patch(
                "sase.agent.names.get_most_recent_agent_name",
                side_effect=AssertionError("global wait resolver should not run"),
            ),
            patch(
                "sase.llm_provider.registry.get_default_provider_name",
                return_value="test",
            ),
            patch(
                "sase.llm_provider.registry.get_provider", return_value=mock_provider()
            ),
            patch(
                "sase.llm_provider.registry.resolve_model_provider",
                return_value=("test", "test-model"),
            ),
            patch("sase.vcs_provider._registry.detect_vcs", return_value=None),
        ):
            info = extract_directives_and_write_meta(
                "#_review",
                str(workspace),
                str(artifacts),
            )
            assert SASE_AGENT_PREDECESSOR_CONTEXT_ENV not in os.environ
            assert "SASE_AGENT_LOCAL_MACROS" not in os.environ

        meta = json.loads((artifacts / "agent_meta.json").read_text(encoding="utf-8"))
        assert info.wait_names == []
        assert info.wait_identity_deps == [payload]
        assert meta["wait_for_artifacts"] == [payload]
        assert meta["batch_predecessor_context"] == payload
        assert "wait_for" not in meta
        assert not os.path.exists(macros_path)

    def test_batch_predecessor_contexts_bind_all_predecessors_and_survive_refresh(
        self,
        tmp_path: Path,
    ) -> None:
        first = batch_predecessor_context(
            project_name="test",
            timestamp="260501_120000",
            artifact_dir=str(tmp_path / "prev_a"),
            name="ag.sec",
        )
        second = batch_predecessor_context(
            project_name="test",
            timestamp="260501_120001",
            artifact_dir=str(tmp_path / "prev_b"),
            name=None,
        )
        encoded = encode_batch_predecessor_context([first, second])
        expected_list = json.loads(encoded)

        with (
            patch.dict(
                os.environ,
                {SASE_AGENT_PREDECESSOR_CONTEXT_ENV: encoded},
                clear=False,
            ),
            patch(
                "sase.agent.names.get_most_recent_agent_name",
                side_effect=AssertionError("global wait resolver should not run"),
            ),
        ):
            result = run_extract(
                tmp_path,
                env_auto_dismiss=True,
                prompt="%wait\nReview",
            )

        assert result["info"].wait_names == ["ag.sec"]
        assert result["info"].wait_identity_deps == expected_list
        assert result["meta"]["wait_for"] == ["ag.sec"]
        assert result["meta"]["wait_for_artifacts"] == expected_list
        assert result["meta"]["batch_predecessor_context"] == expected_list[0]
        assert result["meta"]["batch_predecessor_contexts"] == expected_list

        # Runner refresh re-exec (env consumed) recovers every predecessor.
        with patch(
            "sase.agent.names.get_most_recent_agent_name",
            side_effect=AssertionError("global wait resolver should not run"),
        ):
            refreshed = run_extract(
                tmp_path,
                env_auto_dismiss=True,
                prompt="%wait\nReview",
            )

        assert refreshed["info"].wait_names == ["ag.sec"]
        assert refreshed["info"].wait_identity_deps == expected_list
        assert refreshed["meta"]["batch_predecessor_contexts"] == expected_list

    def test_skips_auto_name_when_auto_dismiss(self, tmp_path: Path) -> None:
        """Auto-dismiss agents should not get an auto-assigned name."""
        result = run_extract(tmp_path, env_auto_dismiss=True)
        assert result["info"].name is None
        assert "name" not in result["meta"]

    def test_writes_hidden_when_auto_dismiss(self, tmp_path: Path) -> None:
        """Auto-dismiss agents should be marked hidden in agent_meta.json."""
        result = run_extract(tmp_path, env_auto_dismiss=True)
        assert result["meta"].get("hidden") is True
        assert result["info"].hidden is True

    def test_normal_agent_gets_name(self, tmp_path: Path) -> None:
        """Without auto-dismiss, agents get an auto-assigned name."""
        with patch.object(Path, "home", return_value=tmp_path):
            result = run_extract(tmp_path, env_auto_dismiss=False)
        assert result["info"].name is not None
        assert result["meta"].get("name") is not None

    def test_tribe_wait_uses_neutral_auto_name(self, tmp_path: Path) -> None:
        with (
            patch.object(Path, "home", return_value=tmp_path),
            patch(
                "sase.agent.names.allocate_wait_name",
                side_effect=AssertionError("tribe waits are not naming templates"),
            ),
            patch("sase.agent.names.get_next_auto_name", return_value="neutral"),
        ):
            result = run_extract(tmp_path, prompt="%wait:@epic\ndo stuff")

        assert result["info"].name == "neutral"
        assert result["info"].wait_names == ["@epic"]
        assert result["meta"]["wait_for"] == ["@epic"]

    def test_normal_agent_not_hidden(self, tmp_path: Path) -> None:
        """Without auto-dismiss, agents are not hidden."""
        with patch.object(Path, "home", return_value=tmp_path):
            result = run_extract(tmp_path, env_auto_dismiss=False)
        assert result["meta"].get("hidden") is not True
        assert result["info"].hidden is False

    def test_metadata_records_workspace_dir_without_vcs_provider(
        self, tmp_path: Path
    ) -> None:
        result = run_extract(tmp_path, env_auto_dismiss=True)
        expected = str(tmp_path / "workspace")
        assert result["meta"]["workspace_dir"] == expected
        assert result["meta"]["workspace_num"] == 0
        assert "vcs_provider" not in result["meta"]

    def test_metadata_records_claimed_workspace_num(self, tmp_path: Path) -> None:
        result = run_extract(
            tmp_path,
            env_auto_dismiss=True,
            workspace_num=12,
        )

        assert result["meta"]["workspace_num"] == 12

    def test_named_agent_writes_agent_metadata(self, tmp_path: Path) -> None:
        with patch.object(Path, "home", return_value=tmp_path):
            result = run_extract(
                tmp_path,
                prompt="%id:alpha do stuff",
                cl_name="feature-branch",
            )

        meta = result["meta"]
        assert meta["name"] == "alpha"
        assert meta["patch_name"] == "feature-branch"
        assert meta["changespec_name"] == "feature-branch"
        assert meta["cl_name"] == "feature-branch"

    def test_id_bead_publishes_metadata_and_environment(self, tmp_path: Path) -> None:
        result = run_extract(
            tmp_path,
            prompt="%id(bead=sase-8f.2)\nDo work",
        )

        assert result["info"].bead_id == "sase-8f.2"
        assert result["meta"]["bead_id"] == "sase-8f.2"
        assert result["bead_env"] == "sase-8f.2"

    def test_id_bead_accepts_matching_environment(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SASE_BEAD_ID", "sase-8f.2")

        result = run_extract(
            tmp_path,
            prompt="%id(worker, bead=sase-8f.2)\nDo work",
        )

        assert result["bead_env"] == "sase-8f.2"

    def test_id_bead_rejects_mismatching_environment(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SASE_BEAD_ID", "sase-other")

        with pytest.raises(RuntimeError, match="does not match SASE_BEAD_ID"):
            run_extract(
                tmp_path,
                prompt="%id(worker, bead=sase-8f.2)\nDo work",
            )

    def test_legacy_bead_environment_does_not_publish_launch_association(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SASE_BEAD_ID", "sase-legacy")

        result = run_extract(tmp_path, prompt="%id:legacy-worker\nDo work")

        assert result["info"].bead_id is None
        assert "bead_id" not in result["meta"]

    def test_id_bead_coexists_with_epic_role_metadata(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sase.bead.work import SASE_EPIC_BEAD_ID_ENV, SASE_PHASE_BEAD_ID_ENV

        monkeypatch.setenv(SASE_EPIC_BEAD_ID_ENV, "sase-8f")
        monkeypatch.setenv(SASE_PHASE_BEAD_ID_ENV, "sase-8f.2")

        result = run_extract(
            tmp_path,
            prompt="%id(worker, bead=sase-8f.2)\nDo work",
        )

        assert result["meta"]["bead_id"] == "sase-8f.2"
        assert result["meta"]["epic_bead_id"] == "sase-8f"
        assert result["meta"]["phase_bead_id"] == "sase-8f.2"

    def test_unnamed_auto_dismiss_agent_writes_basic_metadata(
        self, tmp_path: Path
    ) -> None:
        artifacts_dir = (
            tmp_path
            / ".sase"
            / "projects"
            / "proj"
            / "artifacts"
            / "ace-run"
            / "20260505120000"
        )
        workspace = tmp_path / "workspace"
        artifacts_dir.mkdir(parents=True)
        workspace.mkdir()

        from sase.axe.run_agent_phases import extract_directives_and_write_meta

        with (
            patch.dict(os.environ, {"SASE_AGENT_AUTO_DISMISS": "1"}, clear=False),
            patch("sase.macro.process_macro_references", side_effect=lambda p, **kw: p),
            patch(
                "sase.llm_provider.registry.get_default_provider_name",
                return_value="test",
            ),
            patch(
                "sase.llm_provider.registry.get_provider",
                return_value=mock_provider(),
            ),
            patch(
                "sase.llm_provider.registry.resolve_model_provider",
                return_value=("test", "test-model"),
            ),
            patch("sase.vcs_provider._registry.detect_vcs", return_value=None),
        ):
            info = extract_directives_and_write_meta(
                "do stuff",
                str(workspace),
                str(artifacts_dir),
                cl_name="feature-branch",
            )

        meta = json.loads((artifacts_dir / "agent_meta.json").read_text())
        assert info.name is None
        assert "name" not in meta
        assert meta["workspace_dir"] == str(workspace)
        assert meta["patch_name"] == "feature-branch"
        assert meta["changespec_name"] == "feature-branch"


def _extract(tmp_path: Path, prompt: str) -> dict:
    """Run the real launch path in isolation."""
    with patch.object(Path, "home", return_value=tmp_path / "work"):
        return run_extract(tmp_path / "work", prompt=prompt)


def test_auto_epic_writes_plan_auto_action(tmp_path: Path) -> None:
    """%auto:epic is plan-specific and does not enable full auto-approve."""
    result = _extract(tmp_path, "%auto:epic\nDraft the epic")

    assert result["info"].plan is True
    assert result["info"].approve is False
    record = result["meta"]["autonomy"]
    assert (record["profile"], record["selection"]) == ("epic", "epic")
    # Launches write no legacy keys; readers project them from the record.
    assert "auto_approve_plan_action" not in result["meta"]
    assert "approve" not in result["meta"]


def test_auto_tale_writes_plan_auto_action(tmp_path: Path) -> None:
    """%auto:tale is plan-specific and does not enable full auto-approve."""
    result = _extract(tmp_path, "%auto:tale\nDraft the tale")

    assert result["info"].plan is True
    assert result["info"].approve is False
    record = result["meta"]["autonomy"]
    assert (record["profile"], record["selection"]) == ("tale", "tale")
    # Launches write no legacy keys; readers project them from the record.
    assert "auto_approve_plan_action" not in result["meta"]
    assert "approve" not in result["meta"]
