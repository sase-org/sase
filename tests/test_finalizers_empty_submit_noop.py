"""Empty declaration means omission (empty_submit = noop)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from sase.finalizers.controller_context import ensure_current_declaration
from sase.finalizers.declaration import (
    FINAL_SUBMISSION_FILENAME,
    FinalizerDeclarationError,
    publish_final_context,
    submit_final_manifest,
)
from sase.finalizers.declaration_format import format_context_pretty
from sase.finalizers.commit_declaration import load_accepted_commit_declaration
from sase.llm_provider.types import InvokeResult
from sase.main.final_handler import _handle_submit

from .finalizer_declaration_channel_test_helpers import (
    attempt_records,
    clean_state,
    prepare_dirty_declaration,
)
from ._finalizers_prepared_bridge_helpers import (
    reservation,
    run_silent_check_catalog,  # noqa: F401 - autouse catalog stub for seal_prepared
    seal_prepared,
    stage_monitor,
)


def _empty_manifest(publication) -> dict:
    manifest = dict(publication.payload["manifest_template"])
    manifest["payloads"] = []
    return manifest


def _commit_payload_manifest(publication, repo_id: str) -> dict:
    import copy

    manifest = copy.deepcopy(publication.payload["manifest_template"])
    # Template is empty under prepared coverage; craft the forbidden payload.
    manifest["payloads"] = [
        {
            "instance_id": "commit",
            "payload": {
                "repositories": [
                    {
                        "repo_id": repo_id,
                        "action": "commit",
                        "message": "fix(final): prepared starter should omit",
                    }
                ],
                "deferrals": [],
            },
        }
    ]
    return manifest


def test_empty_submit_is_noop_and_clears_no_file(tmp_path, monkeypatch):
    prepare_dirty_declaration(monkeypatch, tmp_path)
    _sealed, prepared, _obs, repo_id = seal_prepared(monkeypatch, tmp_path)
    stage_monitor(
        monkeypatch,
        tmp_path,
        prepared_intent_ref=prepared.intent_ref,
        reservation=reservation(),
    )
    publication = publish_final_context()
    assert publication.submission_required is False
    assert publication.payload["manifest_template"]["payloads"] == []
    assert (
        publication.payload["commit_declaration"]["omitted_submission_default"]
        == "prepared_completion"
    )

    result = submit_final_manifest(_empty_manifest(publication))
    assert result.get("omitted") is True
    assert "staged verification monitor" in result.get("guidance", "")
    assert not (tmp_path / FINAL_SUBMISSION_FILENAME).exists()
    records = attempt_records(tmp_path)
    assert records[-1]["accepted"] is True
    assert records[-1]["code"] == "omitted_not_required"


def test_stale_prior_submission_is_cleared_by_empty_submit(tmp_path, monkeypatch):
    from sase.finalizers.declaration_store import FINAL_SUBMISSION_HOST_FILENAME

    prepare_dirty_declaration(monkeypatch, tmp_path)
    _sealed, prepared, _obs, _repo_id = seal_prepared(monkeypatch, tmp_path)
    stage_monitor(
        monkeypatch,
        tmp_path,
        prepared_intent_ref=prepared.intent_ref,
        reservation=reservation(),
    )
    publication = publish_final_context()
    assert publication.submission_required is False

    # Simulate a stale prior submission left by older code: files exist before
    # the empty submit arrives.
    (tmp_path / FINAL_SUBMISSION_FILENAME).write_text(
        '{"stale": true}', encoding="utf-8"
    )
    (tmp_path / FINAL_SUBMISSION_HOST_FILENAME).write_text(
        '{"stale": true}', encoding="utf-8"
    )

    result = submit_final_manifest(_empty_manifest(publication))
    assert result.get("omitted") is True
    assert not (tmp_path / FINAL_SUBMISSION_FILENAME).exists()
    assert not (tmp_path / FINAL_SUBMISSION_HOST_FILENAME).exists()


def test_carry_mode_empty_submit_writes_nothing_then_synthesizes(tmp_path, monkeypatch):
    from sase.agent.staged_handoff import write_staged_handoff

    prepare_dirty_declaration(monkeypatch, tmp_path)
    monkeypatch.setenv("SASE_AGENT", "1")
    monkeypatch.delenv("SASE_FINALIZER_OWNED_TURN", raising=False)
    monkeypatch.delenv("SASE_NATIVE_HELPER", raising=False)
    write_staged_handoff(
        {
            "schema_version": 1,
            "staged_id": "123e4567-e89b-12d3-a456-426614174000",
            "kind": "questions",
            "created_at": "2026-10-29T12:00:00Z",
            "payload": {},
            "successor_workspace": "inherit",
            "carry_allowed": True,
            "dirty_obligations_at_stage": [],
        },
        artifacts_dir=str(tmp_path),
        command="test stage",
    )
    publication = publish_final_context()
    assert publication.submission_required is False

    result = submit_final_manifest(_empty_manifest(publication))
    assert result.get("omitted") is True
    assert not (tmp_path / FINAL_SUBMISSION_FILENAME).exists()

    ensured = ensure_current_declaration(
        provider=object(),
        invoke_result=InvokeResult(content="provider response"),
        model_tier="large",
        suppress_output=True,
        model_override=None,
        artifacts_dir=str(tmp_path),
        options=None,
        original_prompt="test",
    )
    assert ensured.content == "provider response"
    assert (tmp_path / FINAL_SUBMISSION_FILENAME).is_file()


def test_clean_turn_empty_submit_succeeds(tmp_path, monkeypatch):
    prepare_dirty_declaration(
        monkeypatch, tmp_path, collect=lambda _root: clean_state(tmp_path)
    )
    publication = publish_final_context()
    assert publication.submission_required is False
    result = submit_final_manifest(_empty_manifest(publication))
    assert result.get("omitted") is True
    assert not (tmp_path / FINAL_SUBMISSION_FILENAME).exists()


def test_template_and_context_prepared_fields_and_pretty(tmp_path, monkeypatch):
    prepare_dirty_declaration(monkeypatch, tmp_path)
    _sealed, prepared, _obs, repo_id = seal_prepared(monkeypatch, tmp_path)
    stage_monitor(
        monkeypatch,
        tmp_path,
        prepared_intent_ref=prepared.intent_ref,
        reservation=reservation(),
    )
    publication = publish_final_context()
    assert publication.payload["manifest_template"]["payloads"] == []
    commit_decl = publication.payload["commit_declaration"]
    assert commit_decl["omitted_submission_default"] == "prepared_completion"
    assert commit_decl["covered_repo_ids"] == [repo_id]
    assert "Do not run `sase final submit`" in commit_decl["omitted_submission_rule"]
    pretty = format_context_pretty(publication.payload)
    assert "Omitted submission default: prepared_completion" in pretty
    assert repo_id in pretty
    assert "Do not run `sase final submit`" in pretty


def test_cli_omitted_message_and_forbidden_payload_guidance(
    tmp_path, monkeypatch, capsys
):
    prepare_dirty_declaration(monkeypatch, tmp_path)
    _sealed, prepared, _obs, repo_id = seal_prepared(monkeypatch, tmp_path)
    stage_monitor(
        monkeypatch,
        tmp_path,
        prepared_intent_ref=prepared.intent_ref,
        reservation=reservation(),
    )
    publication = publish_final_context()

    args = argparse.Namespace(manifest="-")
    # Patch stdin read path by submitting directly through handler file write.
    manifest_path = tmp_path / "empty.json"
    manifest_path.write_text(json.dumps(_empty_manifest(publication)), encoding="utf-8")
    args.manifest = str(manifest_path)
    assert _handle_submit(args) == 0
    out = capsys.readouterr().out
    assert "No declaration recorded:" in out
    assert "End the turn now." in out

    with pytest.raises(FinalizerDeclarationError) as exc_info:
        submit_final_manifest(_commit_payload_manifest(publication, repo_id))
    assert "End the turn now." in str(exc_info.value)
    assert "staged verification monitor" in str(exc_info.value)


def test_legacy_empty_artifact_routes_to_prepared_satisfaction(tmp_path, monkeypatch):
    from sase.finalizers.declaration import load_finalizer_plan
    from sase.core.finalizer_wire import finalizer_wire_to_json_dict
    from sase.finalizers.declaration_store import write_json_atomic

    prepare_dirty_declaration(monkeypatch, tmp_path)
    _sealed, prepared, observations, repo_id = seal_prepared(monkeypatch, tmp_path)
    stage_monitor(
        monkeypatch,
        tmp_path,
        prepared_intent_ref=prepared.intent_ref,
        reservation=reservation(),
    )
    publication = publish_final_context()

    # Bypass the new no-op: write an accepted empty submission directly.
    plan = load_finalizer_plan(tmp_path)
    assert plan is not None
    envelope = dict(publication.payload["manifest_template"])
    envelope["payloads"] = []
    stored = {
        "schema_version": 1,
        "accepted_at": "2026-12-10T00:00:00Z",
        "accepted_context": finalizer_wire_to_json_dict(publication.context),
        "submission": envelope,
        "validation": {
            "schema_version": 1,
            "submission_digest": "legacy",
            "accepted_instances": [],
        },
        "accepted_deferrals": [],
        "verdict_provenance": "unverified",
    }
    write_json_atomic(tmp_path / FINAL_SUBMISSION_FILENAME, stored)

    # It loads as an accepted empty declaration.
    envelope_loaded, accepted_context, _host, _def = load_accepted_commit_declaration(
        str(tmp_path)
    )
    assert envelope_loaded.get("payloads") == []

    # And the commit finalizer routes it to prepared-starter satisfaction
    # instead of the stale missing-decision failure.
    from sase.finalizers.commit_execution import _commit_payload_omitted

    assert _commit_payload_omitted(envelope_loaded, accepted_context, "commit") is True


def test_legacy_empty_without_coverage_reports_omitted_message(tmp_path, monkeypatch):
    from sase.finalizers.commit_execution import (
        _handle_missing_or_omitted_commit_declaration,
    )
    from sase.finalizers.commit import BuiltinCommitFinalizerError

    prepare_dirty_declaration(monkeypatch, tmp_path)
    publication = publish_final_context()
    # Clean tree would succeed; make it dirty so the failure path is reached.
    assert publication.submission_required is True
    with pytest.raises(BuiltinCommitFinalizerError) as exc_info:
        _handle_missing_or_omitted_commit_declaration(
            str(tmp_path),
            type("S", (), {"dirty_state": type("D", (), {"is_clean": False})()})(),
            tmp_path,
            instance_id="commit",
            invoke_result=InvokeResult(content="x"),
            ledger=None,
            detail="commit payload omitted and no prepared coverage or carry applies",
            exc=None,
        )
    assert "commit payload omitted and no prepared coverage or carry applies" in str(
        exc_info.value
    )
    assert "missing decision" not in str(exc_info.value)


def test_incident_regression_empty_submit_then_prepared_success(tmp_path, monkeypatch):
    import json as _json

    from sase.finalizers.commit_carry import PREPARED_EVIDENCE_KIND
    from sase.macro.directives import PromptDirectives
    from sase.finalizers.plan import resolve_and_persist_finalizer_plan

    from .finalizers_protocol_harness_test_helpers import (
        dirty_repo,
        patch_dirty as patch_controller_dirty,
        prepare_agent_env as prepare_controller_env,
        run_controller,
        successful_stitch,
    )

    repo = tmp_path / "repo"
    repo.mkdir()
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    prepare_controller_env(monkeypatch, artifacts, repo)
    monkeypatch.setenv("SASE_WORKSPACE_NUM", "20")
    (artifacts / "agent_meta.json").write_text(
        _json.dumps({"name": "agent-1"}), encoding="utf-8"
    )
    dirty = {"repos": (dirty_repo(repo),)}
    patch_controller_dirty(monkeypatch, repo, dirty)
    resolve_and_persist_finalizer_plan(PromptDirectives(), artifacts_dir=str(artifacts))

    from ._finalizers_prepared_bridge_helpers import (
        COMMAND as _COMMAND,
        FINGERPRINT as _FINGERPRINT,
        MONITOR_ID as _MONITOR_ID,
        STAGED_ID as _STAGED_ID,
        seal_prepared as _seal_prepared,
        stage_monitor as _stage_monitor,
    )
    from sase.finalizers._prepare_reservations import reserve_prepared_intent

    _sealed, prepared, observations, repo_id = _seal_prepared(monkeypatch, artifacts)
    _reservation = {
        "staged_id": _STAGED_ID,
        "monitor_id": _MONITOR_ID,
        "request_fingerprint": _FINGERPRINT,
        "command": list(_COMMAND),
    }
    reserve_prepared_intent(prepared.intent_ref, _reservation, artifacts_dir=artifacts)
    _stage_monitor(
        monkeypatch,
        artifacts,
        prepared_intent_ref=prepared.intent_ref,
        reservation=_reservation,
    )

    publication = publish_final_context(artifacts_dir=str(artifacts))
    assert publication.submission_required is False
    assert publication.payload["manifest_template"]["payloads"] == []

    result = submit_final_manifest(
        dict(publication.payload["manifest_template"]), artifacts_dir=str(artifacts)
    )
    assert result.get("omitted") is True
    assert not (artifacts / FINAL_SUBMISSION_FILENAME).exists()

    host_stitches: list[str] = []
    monkeypatch.setattr(
        "sase.finalizers.commit_execution.run_stitch_create",
        successful_stitch(artifacts, dirty, host_stitches),
    )
    monkeypatch.setattr(
        "sase.finalizers.commit_dispatch._maybe_write_revision_pin",
        lambda *_args, **_kwargs: ("pin", None),
    )
    outcome = run_controller(artifacts)
    assert outcome.content == "done"
    payload = _json.loads((artifacts / "finalizer_result.json").read_text())
    assert payload["status"] == "success"
    kinds = [item["kind"] for item in payload["instances"][0]["evidence"]]
    assert PREPARED_EVIDENCE_KIND in kinds
    assert host_stitches == []
    assert not (artifacts / FINAL_SUBMISSION_FILENAME).exists()
