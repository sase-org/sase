"""Unobserved sidecar cutover: missing clones prove nothing."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from sase.core.rust import require_rust_binding
from sase.sdd._artifact_link_cutover_state import (
    ArtifactLinkBaselineEventIdentity,
    ArtifactLinkCutoverImportIdentity,
    ArtifactLinkCutoverRole,
    artifact_link_cutover_marker_path,
    artifact_link_indexes_imported,
    build_artifact_link_cutover_marker_payload,
    inspect_artifact_link_cutover_markers,
    parse_artifact_link_cutover_marker_payload,
)
from sase.sdd.artifact_link_import_indexes import (
    artifact_link_legacy_links_tree_identity,
)
from sase.sdd.artifact_link_store import ArtifactLinkStore, artifact_link_aggregate_path
from sase.sdd.store import SddStore
from tests._conftest_environment import redirect_sase_home
from tests.sdd._artifact_link_store_helpers import _row, allow_machine_sidecar_writes
import json


PROJECT_KEY = "gh_sase-org__sase"


def _marker_payload(*, plans: Path, research_missing: Path) -> dict:
    plans_tree = artifact_link_legacy_links_tree_identity(plans)
    # Missing research root contributes an empty links tree identity.
    research_tree = artifact_link_legacy_links_tree_identity(research_missing)
    digest = "a" * 64
    return build_artifact_link_cutover_marker_payload(
        state="imported",
        project_key=PROJECT_KEY,
        event_store_schema_version=1,
        event_store_minimum_event_schema_version=int(
            require_rust_binding("artifact_link_event_schema_version")()
        ),
        import_identity=ArtifactLinkCutoverImportIdentity(
            import_id="legacy-v2-links-test",
            operation_id="b" * 32,
            source_head="sha256:" + "c" * 64,
            created_at="2026-09-10T00:00:00Z",
        ),
        roles=(
            ArtifactLinkCutoverRole(
                role="plans",
                kind="plan",
                head="d" * 40,
                links_tree=plans_tree,
                remote_url="<none>",
            ),
            ArtifactLinkCutoverRole(
                role="research",
                kind="research",
                head="e" * 40,
                links_tree=research_tree,
                remote_url="<none>",
            ),
        ),
        baseline_event=ArtifactLinkBaselineEventIdentity(
            digest=digest,
            path=f"link-events/v1/{digest[:2]}/{digest}.json",
        ),
    )


def _write_plans_marker_only(plans: Path, payload: dict) -> None:
    marker_bytes = parse_artifact_link_cutover_marker_payload(payload).canonical_bytes
    path = artifact_link_cutover_marker_path(plans)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(marker_bytes)


def test_imported_plans_with_absent_research_is_imported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    plans = tmp_path / "plans"
    plans.mkdir()
    missing_research = tmp_path / "research-missing"
    payload = _marker_payload(plans=plans, research_missing=missing_research)
    _write_plans_marker_only(plans, payload)

    inspection = inspect_artifact_link_cutover_markers(
        {"plan": plans, "research": missing_research},
        project_key=PROJECT_KEY,
    )

    assert inspection.state == "imported"
    assert inspection.unobserved_roles == ("research",)
    assert (
        artifact_link_indexes_imported(
            {"plan": plans, "research": missing_research},
            project_key=PROJECT_KEY,
        )
        is True
    )


def test_present_research_without_marker_is_still_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    plans = tmp_path / "plans"
    plans.mkdir()
    research = tmp_path / "research"
    research.mkdir()
    # Present clone without a marker stays observed.
    import subprocess

    subprocess.run(["git", "init", "-q", "-b", "main", str(research)], check=True)
    missing = tmp_path / "research-missing"
    payload = _marker_payload(plans=plans, research_missing=missing)
    _write_plans_marker_only(plans, payload)

    inspection = inspect_artifact_link_cutover_markers(
        {"plan": plans, "research": research},
        project_key=PROJECT_KEY,
    )

    assert inspection.state == "incomplete"
    assert inspection.unobserved_roles == ()
    assert "artifact-link cutover markers are partial" in " ".join(
        inspection.diagnostics
    )


def test_both_roots_absent_is_none(tmp_path: Path) -> None:
    inspection = inspect_artifact_link_cutover_markers(
        {"plan": tmp_path / "no-plans", "research": tmp_path / "no-research"},
        project_key=PROJECT_KEY,
    )

    assert inspection.state == "none"
    assert inspection.unobserved_roles == ("plans", "research")


def test_unobserved_research_row_survives_rebuild(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    allow_machine_sidecar_writes(monkeypatch)
    plans = tmp_path / "plans"
    plans.mkdir()
    missing_research = tmp_path / "research-missing"
    payload = _marker_payload(plans=plans, research_missing=missing_research)
    _write_plans_marker_only(plans, payload)
    store = ArtifactLinkStore(
        project_key=PROJECT_KEY,
        sidecar_roots={"plan": plans, "research": missing_research},
    )
    prior_row = dict(
        _row(
            source="research:202608/a.md",
            relation="cites",
            target="research:202608/b.md",
        )
    )
    agg_path = artifact_link_aggregate_path(PROJECT_KEY)
    agg_path.parent.mkdir(parents=True, exist_ok=True)
    agg_path.write_text(
        json.dumps({"schema_version": 2, "generation": 1, "rows": [prior_row]}) + "\n",
        encoding="utf-8",
    )

    rebuilt = store.rebuild_aggregate()

    assert prior_row in rebuilt["rows"]


def test_plan_inlet_with_research_target_succeeds_when_research_unobserved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    redirect_sase_home(monkeypatch, tmp_path / ".sase")
    allow_machine_sidecar_writes(monkeypatch)
    plans = tmp_path / "plans"
    plans.mkdir()
    missing_research = tmp_path / "research-missing"
    payload = _marker_payload(plans=plans, research_missing=missing_research)
    _write_plans_marker_only(plans, payload)
    sdd_store = SddStore(
        "sidecar_repos",
        plans,
        plans,
        sidecar_dirs={"research": missing_research},
    )
    link_store = ArtifactLinkStore.from_sdd_store(sdd_store, PROJECT_KEY)
    publication_store = ArtifactLinkStore(project_key=PROJECT_KEY, sidecar_roots={})
    from sase.sdd.artifact_link_inlet import parse_plan_artifact_link_inlet
    from sase.sdd.artifact_link_inlet import publish_plan_artifact_link_inlet
    from sase.sdd.artifact_link_event_publisher import rows_from_events

    doc = tmp_path / "plan.md"
    doc.write_text(
        "---\n"
        "tier: tale\n"
        "title: inlet\n"
        "links:\n"
        "  - ref: research:202608/source.md\n"
        "    relation: derives-from\n"
        "    description: uses source report\n"
        "---\n\n# Body\n",
        encoding="utf-8",
    )
    inlet = parse_plan_artifact_link_inlet(doc.read_text(encoding="utf-8"))
    published: list[dict] = []

    def _fake_publish(_store: object, events: object, **_kwargs: object) -> object:
        batch = tuple(dict(event) for event in events)  # type: ignore[arg-type]
        published.extend(batch)
        return SimpleNamespace(
            attempted=len(batch),
            published=len(batch),
            committed=bool(batch),
            event_paths=(),
            durable_event_paths=(),
            published_operation_ids=tuple(
                str(event["operation_id"]) for event in batch
            ),
            beads_changed=False,
            aggregate_rows=rows_from_events(batch),
            publication_error=None,
            skip_diagnostics=(),
        )

    monkeypatch.setattr(
        "sase.sdd.artifact_link_inlet.publish_artifact_link_events",
        _fake_publish,
    )

    [row] = publish_plan_artifact_link_inlet(
        doc,
        source_ref="plan:202612/inlet.md",
        inlet=inlet,
        store=link_store,
        publication_store=publication_store,
    )

    assert row["target_ref"] == "research:202608/source.md"
    assert row["relation"] == "derives-from"
    assert published
