from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests._validate_sase_core_rs_tool_helpers import (
    load_validate_sase_core_rs,
    module_with_required_bindings,
)


pytestmark = pytest.mark.contract


def test_validate_sase_core_rs_requires_artifact_read_query_contract() -> None:
    validator = load_validate_sase_core_rs()
    bindings = {
        "memory_audit_query",
        "memory_audit_query_wire_schema_version",
        "artifact_read_audit_query",
        "artifact_read_audit_query_wire_schema_version",
    }
    assert bindings <= set(validator.REQUIRED_BINDINGS)
    for binding in bindings:
        assert not validator._validate_bindings(
            module_with_required_bindings(validator, missing={binding})
        )
    assert validator._validate_artifact_read_audit_query_schema(
        SimpleNamespace(artifact_read_audit_query_wire_schema_version=lambda: 1)
    )
    assert not validator._validate_artifact_read_audit_query_schema(
        SimpleNamespace(artifact_read_audit_query_wire_schema_version=lambda: 2)
    )
    assert not validator._validate_artifact_read_audit_query_schema(SimpleNamespace())


def test_validate_sase_core_rs_requires_plan_validation_bindings() -> None:
    validator = load_validate_sase_core_rs()
    plan_bindings = {
        "plan_validate",
        "plan_frontmatter_schema",
        "plan_decisions_payload",
        "plan_decisions_digest",
        "plan_decisions_resolve",
        "plan_decision_quote_match",
        "plan_decision_sheet",
        "plan_decision_summary",
        "plan_decisions_prompt_block",
        "plan_reference_parse",
        "plan_reference_render",
        "plan_reference_canonicalize",
        "plan_reference_resolve",
        "plan_reference_resolution_wire_schema_version",
        "sdd_artifact_link_parse",
        "sdd_artifact_link_render",
        "sdd_artifact_link_upsert",
    }

    assert plan_bindings <= set(validator.REQUIRED_BINDINGS)
    assert validator._validate_bindings(module_with_required_bindings(validator))
    for binding in plan_bindings:
        assert not validator._validate_bindings(
            module_with_required_bindings(validator, missing={binding})
        )


def test_validate_sase_core_rs_requires_artifact_link_bindings() -> None:
    validator = load_validate_sase_core_rs()
    bindings = {
        "artifact_link_row_schema_version",
        "artifact_row_resolution_wire_schema_version",
        "artifact_link_publication_state_wire_schema_version",
        "artifact_link_publication_record_key",
        "artifact_link_publication_register_pending",
        "artifact_link_publication_due",
        "artifact_link_publication_mark_attempt",
        "artifact_link_project_identity_wire_schema_version",
        "artifact_link_project_identity_parse",
        "artifact_link_project_identity_accepted_keys",
        "artifact_link_project_identity_adopt",
        "artifact_link_event_schema_version",
        "artifact_link_derived_producer_id",
        "artifact_link_alias_producer_id",
        "artifact_link_machine_run_id",
        "artifact_link_stable_fact_created_at",
        "artifact_link_stable_operation_id",
        "artifact_link_event_canonicalize",
        "artifact_link_event_canonical_json",
        "artifact_link_event_digest",
        "artifact_link_event_path_for_digest",
        "artifact_link_event_validate_path",
        "artifact_link_event_validate_bytes",
        "artifact_link_event_resolve_aliases",
        "artifact_link_events_reduce",
        "artifact_link_collision_wire_schema_version",
        "artifact_link_quarantine_wire_schema_version",
        "artifact_link_collision_partition",
        "artifact_link_quarantine_record_path",
        "artifact_link_quarantine_record_canonical_json",
        "artifact_link_quarantine_record_validate",
        "artifact_link_publication_ownership_wire_schema_version",
        "artifact_link_event_owner_requirements",
        "artifact_link_publication_receipt",
        "artifact_link_ref_parts",
        "artifact_row_index_keys",
        "artifact_row_ref_lookup_keys",
        "artifact_row_resolve",
        "artifact_link_canonicalize",
        "artifact_link_validate_row",
        "artifact_link_upsert_row",
        "artifact_link_merge_indexes",
        "artifact_relations_builtins",
        "artifact_relation_lookup",
        "artifact_relation_label",
        "links_block_parse",
        "links_block_render",
        "links_block_upsert",
        "links_block_remove",
        "links_block_strip",
        "artifact_md_path",
        "companion_md_path",
        "artifact_link_frontmatter_inlet",
    }

    assert bindings <= set(validator.REQUIRED_BINDINGS)
    for binding in bindings:
        assert not validator._validate_bindings(
            module_with_required_bindings(validator, missing={binding})
        )
    assert validator._validate_artifact_link_schema(
        SimpleNamespace(
            artifact_link_row_schema_version=lambda: 2,
            artifact_link_event_schema_version=lambda: 1,
            artifact_link_project_identity_wire_schema_version=lambda: 1,
            artifact_row_resolution_wire_schema_version=lambda: 1,
            artifact_link_publication_state_wire_schema_version=lambda: 1,
            artifact_link_publication_ownership_wire_schema_version=lambda: 1,
            artifact_link_collision_wire_schema_version=lambda: 1,
            artifact_link_quarantine_wire_schema_version=lambda: 1,
        )
    )
    assert not validator._validate_artifact_link_schema(
        SimpleNamespace(
            artifact_link_row_schema_version=lambda: 1,
            artifact_link_event_schema_version=lambda: 1,
            artifact_row_resolution_wire_schema_version=lambda: 1,
            artifact_link_publication_state_wire_schema_version=lambda: 1,
            artifact_link_publication_ownership_wire_schema_version=lambda: 1,
        )
    )
    assert not validator._validate_artifact_link_schema(
        SimpleNamespace(
            artifact_link_row_schema_version=lambda: 2,
            artifact_link_event_schema_version=lambda: 2,
            artifact_row_resolution_wire_schema_version=lambda: 1,
            artifact_link_publication_state_wire_schema_version=lambda: 1,
            artifact_link_publication_ownership_wire_schema_version=lambda: 1,
        )
    )
    assert not validator._validate_artifact_link_schema(
        SimpleNamespace(
            artifact_link_row_schema_version=lambda: 2,
            artifact_link_event_schema_version=lambda: 1,
            artifact_row_resolution_wire_schema_version=lambda: 2,
            artifact_link_publication_state_wire_schema_version=lambda: 1,
            artifact_link_publication_ownership_wire_schema_version=lambda: 1,
        )
    )
    assert not validator._validate_artifact_link_schema(
        SimpleNamespace(
            artifact_link_row_schema_version=lambda: 2,
            artifact_link_event_schema_version=lambda: 1,
            artifact_row_resolution_wire_schema_version=lambda: 1,
            artifact_link_publication_state_wire_schema_version=lambda: 2,
            artifact_link_publication_ownership_wire_schema_version=lambda: 1,
        )
    )
    assert not validator._validate_artifact_link_schema(
        SimpleNamespace(
            artifact_link_row_schema_version=lambda: 2,
            artifact_link_event_schema_version=lambda: 1,
            artifact_row_resolution_wire_schema_version=lambda: 1,
            artifact_link_publication_state_wire_schema_version=lambda: 1,
            artifact_link_publication_ownership_wire_schema_version=lambda: 2,
        )
    )


def test_validate_sase_core_rs_requires_link_location_bindings() -> None:
    validator = load_validate_sase_core_rs()
    bindings = {
        "artifact_ref_split_link_location",
        "artifact_ref_link_location_wire_schema_version",
    }

    assert bindings <= set(validator.REQUIRED_BINDINGS)
    for binding in bindings:
        assert not validator._validate_bindings(
            module_with_required_bindings(validator, missing={binding})
        )
    assert not validator._validate_artifact_ref_schemas(
        module_with_required_bindings(
            validator,
            missing={"artifact_ref_link_location_wire_schema_version"},
        )
    )


def test_validate_sase_core_rs_requires_continuation_resume_retention_bindings() -> (
    None
):
    validator = load_validate_sase_core_rs()
    bindings = {
        "continuation_decide_resume_adoption",
        "continuation_plan_retention",
    }

    assert bindings <= set(validator.REQUIRED_BINDINGS)
    assert validator._validate_bindings(module_with_required_bindings(validator))
    for binding in bindings:
        assert not validator._validate_bindings(
            module_with_required_bindings(validator, missing={binding})
        )


def test_validate_sase_core_rs_requires_bead_action_bindings() -> None:
    validator = load_validate_sase_core_rs()
    bindings = {
        "bead_action_wire_schema_version",
        "parse_bead_action_field",
        "decide_bead_action",
        "validate_finalizer_bead_decision",
        "validate_finalizer_assigned_bead_binding",
    }

    assert bindings <= set(validator.REQUIRED_BINDINGS)
    assert validator._validate_bindings(module_with_required_bindings(validator))
    for binding in bindings:
        assert not validator._validate_bindings(
            module_with_required_bindings(validator, missing={binding})
        )


def test_validate_sase_core_rs_probes_artifact_link_event_contract() -> None:
    validator = load_validate_sase_core_rs()
    digest = "a" * 64
    path = f"link-events/v1/{digest[:2]}/{digest}.json"
    good = SimpleNamespace(
        artifact_link_event_canonicalize=lambda event: event,
        artifact_link_event_canonical_json=lambda event: "{}\n",
        artifact_link_event_digest=lambda event: digest,
        artifact_link_event_path_for_digest=lambda value: path,
        artifact_link_event_validate_path=lambda value, expected: value,
        artifact_link_event_validate_bytes=lambda payload, value: {
            "digest": digest,
            "path": value,
        },
        artifact_link_derived_producer_id=lambda: "sase.artifact-link-derived",
        artifact_link_alias_producer_id=lambda: "sase.artifact-link-renames",
        artifact_link_machine_run_id=lambda: "machine",
        artifact_link_stable_fact_created_at=lambda: "1970-01-01T00:00:00Z",
        artifact_link_stable_operation_id=lambda parts: "c" * 32,
        artifact_link_event_resolve_aliases=lambda aliases, refs: {
            "resolved_refs": {
                "plan:202609/old.md": "plan:202609/new.md",
            }
        },
        artifact_link_event_owner_requirements=lambda event, document_kinds: {
            "schema_version": 1,
            "operation_id": event["operation_id"],
            "document_refs": [{"reference": "plan:202609/old.md", "kind": "plan"}],
            "bead_refs": [],
            "unowned_refs": ["agent:reader"],
        },
        artifact_link_publication_receipt=lambda requirements, evidence: {
            "schema_version": 1,
            "operation_id": requirements["operation_id"],
            "acknowledged": bool(evidence["durable_roots"]),
            "pending_reasons": (
                []
                if evidence["durable_roots"]
                else [
                    "artifact-link event owner plan:202609/old.md of kind plan has no resolved sidecar root"
                ]
            ),
        },
        artifact_link_events_reduce=lambda events, aliases: {
            "rows": [
                {
                    "target_ref": "plan:202609/new.md",
                    "description": "updated description",
                    "uses": 2,
                }
            ]
        },
        artifact_link_collision_partition=lambda request: {
            "schema_version": 1,
            "accepted": [],
            "groups": [{"rejected": [{"digest": "d" * 64}]}],
        },
        artifact_link_quarantine_record_path=lambda operation_id, digest: (
            f"link-events/quarantine/v1/{operation_id}/{digest}.json"
        ),
    )
    assert validator._validate_artifact_link_event_contract(good)

    stale = SimpleNamespace(
        **{
            **good.__dict__,
            "artifact_link_events_reduce": lambda events, aliases: {
                "rows": [
                    {
                        "target_ref": "plan:202609/old.md",
                        "description": "stale",
                        "uses": 4,
                    }
                ]
            },
        }
    )
    assert not validator._validate_artifact_link_event_contract(stale)


def test_validate_sase_core_rs_requires_bead_link_projection_batch_binding() -> None:
    validator = load_validate_sase_core_rs()

    assert "bead_set_link_projections" in validator.REQUIRED_BINDINGS
    assert validator._validate_bindings(module_with_required_bindings(validator))
    assert not validator._validate_bindings(
        module_with_required_bindings(validator, missing={"bead_set_link_projections"})
    )


def test_validate_sase_core_rs_requires_machine_setup_bindings() -> None:
    validator = load_validate_sase_core_rs()
    bindings = {
        "machine_setup_wire_schema_version",
        "classify_tailnet_health",
        "classify_tailnet_discovery",
        "reconcile_machine_enrollments",
        "fleet_followed_batch_agent_session_promotions",
        "fleet_normalize_federation_response",
        "fleet_count_focus_and_fleet_from_federation",
    }

    assert bindings <= set(validator.REQUIRED_BINDINGS)
    assert validator._validate_bindings(module_with_required_bindings(validator))
    for binding in bindings:
        assert not validator._validate_bindings(
            module_with_required_bindings(validator, missing={binding})
        )


def test_validate_sase_core_rs_requires_pending_commit_checkpoint_bindings() -> None:
    validator = load_validate_sase_core_rs()
    bindings = {
        "pending_commit_checkpoint_wire_schema_version",
        "decide_pending_commit_checkpoint_recovery",
    }

    assert bindings <= set(validator.REQUIRED_BINDINGS)
    assert validator._validate_bindings(module_with_required_bindings(validator))
    for binding in bindings:
        assert not validator._validate_bindings(
            module_with_required_bindings(validator, missing={binding})
        )


def test_validate_sase_core_rs_requires_artifact_context_query_bindings() -> None:
    validator = load_validate_sase_core_rs()
    bindings = {
        "artifact_context_query",
        "artifact_context_query_wire_schema_version",
    }

    assert bindings <= set(validator.REQUIRED_BINDINGS)
    assert validator._validate_bindings(module_with_required_bindings(validator))
    for binding in bindings:
        assert not validator._validate_bindings(
            module_with_required_bindings(validator, missing={binding})
        )


def test_validate_sase_core_rs_requires_bead_link_mutation_bindings() -> None:
    validator = load_validate_sase_core_rs()
    bindings = {"bead_add_link", "bead_remove_link"}

    assert bindings <= set(validator.REQUIRED_BINDINGS)
    for binding in bindings:
        assert not validator._validate_bindings(
            module_with_required_bindings(validator, missing={binding})
        )


def test_validate_sase_core_rs_requires_feature_flag_state_bindings() -> None:
    validator = load_validate_sase_core_rs()
    bindings = {
        "feature_flag_state_get",
        "feature_flag_state_set",
        "feature_flag_state_reconcile",
    }

    assert bindings <= set(validator.REQUIRED_BINDINGS)
    for binding in bindings:
        assert not validator._validate_bindings(
            module_with_required_bindings(validator, missing={binding})
        )


def test_validate_sase_core_rs_requires_fleet_contract_bindings() -> None:
    validator = load_validate_sase_core_rs()
    bindings = {
        "fleet_contract_schema_version",
        "fleet_installation_identity_load",
        "fleet_installation_identity_ensure",
        "fleet_installation_identity_rotate",
        "fleet_installation_identity_migrate",
        "fleet_logical_locator_key",
        "fleet_instance_locator_key",
        "fleet_associate_owner_display_name",
        "fleet_project_resolved_agent_summary",
        "fleet_project_resolved_agent_detail",
        "fleet_validate_resolved_agent_summary",
        "fleet_count_logical_agents",
        "fleet_follow_record_key",
        "fleet_reconcile_follow_records",
        "fleet_followed_batch_agent_session_promotions",
        "fleet_count_focus_and_fleet",
        "fleet_normalize_federation_response",
        "fleet_count_focus_and_fleet_from_federation",
        "fleet_classify_cursor_replay",
        "fleet_operation_payload_fingerprint",
        "fleet_decide_operation_replay",
        "fleet_mutation_payload_fingerprint",
        "fleet_validate_mutation_request",
        "fleet_evaluate_mutation_precondition",
        "fleet_partition_bulk_targets",
        "fleet_validate_connection_plan",
        "machine_setup_wire_schema_version",
        "classify_tailnet_health",
        "classify_tailnet_discovery",
        "reconcile_machine_enrollments",
        "federation_worker_main",
        "fleet_classify_runtime_duration",
        "fleet_classify_cache_freshness",
    }

    assert bindings <= set(validator.REQUIRED_BINDINGS)
    for binding in bindings:
        assert not validator._validate_bindings(
            module_with_required_bindings(validator, missing={binding})
        )


def test_validate_sase_core_rs_requires_project_onboarding_bindings() -> None:
    validator = load_validate_sase_core_rs()
    bindings = {
        "project_onboarding_wire_schema_version",
        "classify_project_candidates",
        "evaluate_repo_creation_form",
        "plan_project_onboarding",
    }

    assert bindings <= set(validator.REQUIRED_BINDINGS)
    assert validator._validate_bindings(module_with_required_bindings(validator))
    for binding in bindings:
        assert not validator._validate_bindings(
            module_with_required_bindings(validator, missing={binding})
        )


def test_validate_sase_core_rs_requires_inline_code_binding() -> None:
    validator = load_validate_sase_core_rs()

    assert "inline_code_ranges" in validator.REQUIRED_BINDINGS
    assert not validator._validate_bindings(
        module_with_required_bindings(
            validator,
            missing={"inline_code_ranges"},
        )
    )


def test_validate_sase_core_rs_requires_fenced_code_bindings() -> None:
    validator = load_validate_sase_core_rs()
    bindings = {
        "fenced_block_ranges",
        "fenced_block_details",
        "scan_directive_owned_fences",
        "code_value_wire_schema_version",
    }

    assert bindings <= set(validator.REQUIRED_BINDINGS)
    for binding in bindings:
        assert not validator._validate_bindings(
            module_with_required_bindings(validator, missing={binding})
        )


def test_validate_sase_core_rs_requires_prompt_archive_bindings() -> None:
    validator = load_validate_sase_core_rs()
    bindings = {
        "prompt_archive_inventory",
        "prompt_archive_inventory_wire_schema_version",
    }

    assert bindings <= set(validator.REQUIRED_BINDINGS)
    for binding in bindings:
        assert not validator._validate_bindings(
            module_with_required_bindings(validator, missing={binding})
        )


def test_validate_sase_core_rs_requires_run_trash_bindings() -> None:
    validator = load_validate_sase_core_rs()
    bindings = {
        "agent_artifact_run_trash_wire_schema_version",
        "quarantine_agent_artifact_runs",
        "list_agent_artifact_run_trash",
        "restore_agent_artifact_run_trash",
        "purge_agent_artifact_run_trash",
    }

    assert bindings <= set(validator.REQUIRED_BINDINGS)
    for binding in bindings:
        assert not validator._validate_bindings(
            module_with_required_bindings(validator, missing={binding})
        )


def test_validate_sase_core_rs_run_trash_wire_schema() -> None:
    from sase.core.agent_artifact_run_trash import (
        AGENT_ARTIFACT_RUN_TRASH_WIRE_SCHEMA_VERSION,
    )

    validator = load_validate_sase_core_rs()
    assert (
        validator.EXPECTED_AGENT_ARTIFACT_RUN_TRASH_WIRE_SCHEMA_VERSION
        == AGENT_ARTIFACT_RUN_TRASH_WIRE_SCHEMA_VERSION
    )
    assert validator._validate_agent_artifact_run_trash_wire_schema(
        SimpleNamespace(
            agent_artifact_run_trash_wire_schema_version=lambda: (
                AGENT_ARTIFACT_RUN_TRASH_WIRE_SCHEMA_VERSION
            )
        )
    )
    assert not validator._validate_agent_artifact_run_trash_wire_schema(
        SimpleNamespace(agent_artifact_run_trash_wire_schema_version=lambda: 1)
    )
    assert not validator._validate_agent_artifact_run_trash_wire_schema(
        SimpleNamespace(agent_artifact_run_trash_wire_schema_version=lambda: 999)
    )
