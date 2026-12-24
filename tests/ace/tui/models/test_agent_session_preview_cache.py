"""Cache-key, TTL, and root-then-member resolution tests for agent session previews."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

import sase.ace.tui.models.agent_associated_plan as plan_model
import sase.ace.tui.models.agent_session_preview_cache as cache_model
from sase.ace.tui.models.agent import Agent
from sase.ace.tui.models.agent_session_preview_cache import (
    AGENT_SESSION_PREVIEW_CACHE_MISS,
    _agent_session_plan_preview_cache_key,
    cached_agent_session_plan_preview,
    forget_bead_session_previews,
    should_resolve_agent_session_plan_preview,
    warm_agent_session_plan_previews,
)
from sase.agent_session_plan_preview import AgentSessionPlanPreview
from tests.ace.tui.models._agent_associated_plan_helpers import write_epic, write_plan
from tests.ace.tui.widgets._agent_display_helpers import make_agent


@pytest.fixture(autouse=True)
def _clear_caches() -> Iterator[None]:
    cache_model._AGENT_SESSION_PREVIEW_CACHE.clear()
    plan_model._PLAN_FILE_CACHE.clear()
    plan_model._PLAN_ASSOCIATION_CACHE.clear()
    yield
    cache_model._AGENT_SESSION_PREVIEW_CACHE.clear()
    plan_model._PLAN_FILE_CACHE.clear()
    plan_model._PLAN_ASSOCIATION_CACHE.clear()


def _agent_session_root(**overrides: object) -> Agent:
    defaults: dict[str, object] = {
        "agent_name": "fam",
        "agent_session": "fam",
        "agent_session_role": "root",
    }
    defaults.update(overrides)
    return make_agent(**defaults)


def _agent_session_member(**overrides: object) -> Agent:
    defaults: dict[str, object] = {
        "agent_name": "fam.2",
        "parent_timestamp": "ts1",
    }
    defaults.update(overrides)
    return make_agent(**defaults)


class TestAgentSessionPlanPreviewCacheKey:
    def test_non_agent_session_agent_has_no_key(self) -> None:
        agent = make_agent(agent_name="lonely")
        assert _agent_session_plan_preview_cache_key(agent) is None

    def test_stable_across_a_simulated_reload(self) -> None:
        first = _agent_session_root(epic_bead_id="sase-1", phase_bead_id="sase-1.1")
        second = _agent_session_root(epic_bead_id="sase-1", phase_bead_id="sase-1.1")

        assert _agent_session_plan_preview_cache_key(
            first
        ) == _agent_session_plan_preview_cache_key(second)

    def test_changes_when_association_field_changes(self) -> None:
        first = _agent_session_root(epic_bead_id="sase-1")
        second = _agent_session_root(epic_bead_id="sase-2")

        assert _agent_session_plan_preview_cache_key(
            first
        ) != _agent_session_plan_preview_cache_key(second)

    def test_changes_when_a_concrete_member_is_attached(self, tmp_path: Path) -> None:
        replacement = write_plan(
            tmp_path / "replacement.md",
            "Implement the accepted replacement",
        )
        root = _agent_session_root(workspace_dir=str(tmp_path))
        before = _agent_session_plan_preview_cache_key(root)

        root.followup_agents.append(
            _agent_session_member(
                raw_suffix="20260822101010",
                parent_timestamp=root.raw_suffix,
                plan_path=str(replacement),
                workspace_dir=str(tmp_path),
            )
        )

        assert before != _agent_session_plan_preview_cache_key(root)


class TestShouldResolveAgentSessionPlanPreview:
    def test_false_for_non_agent_session_row(self) -> None:
        agent = make_agent(agent_name="plain")
        assert should_resolve_agent_session_plan_preview(agent) is False

    def test_false_for_clan_container(self) -> None:
        agent = _agent_session_root(is_clan_container=True)
        assert should_resolve_agent_session_plan_preview(agent) is False

    def test_true_for_an_unresolved_agent_session_root(self) -> None:
        agent = _agent_session_root()
        assert should_resolve_agent_session_plan_preview(agent) is True

    def test_false_once_warmed_within_ttl(self) -> None:
        agent = _agent_session_root()
        warm_agent_session_plan_previews([agent])
        assert should_resolve_agent_session_plan_preview(agent) is False


class TestCachedAgentSessionPlanPreview:
    def test_reports_cache_miss_before_resolution(self) -> None:
        agent = _agent_session_root()
        assert (
            cached_agent_session_plan_preview(agent) is AGENT_SESSION_PREVIEW_CACHE_MISS
        )

    def test_reports_none_after_an_empty_resolution(self) -> None:
        agent = _agent_session_root()
        warm_agent_session_plan_previews([agent])
        assert cached_agent_session_plan_preview(agent) is None

    def test_reports_the_preview_after_a_resolved_root(self, tmp_path: Path) -> None:
        plan = write_plan(tmp_path / "tale.md", "Ship the thing", tier="tale")
        agent = _agent_session_root(
            archived_plan_path=str(plan),
            plan_path=str(plan),
            plan_committed=True,
            workspace_dir=str(tmp_path),
        )

        warm_agent_session_plan_previews([agent])
        preview = cached_agent_session_plan_preview(agent)

        assert isinstance(preview, AgentSessionPlanPreview)
        assert preview.kind == "tale"
        assert preview.title == "Associated plan metadata"


class TestWarmAgentSessionPlanPreviews:
    def test_resolves_the_root_entry_directly(self, tmp_path: Path) -> None:
        plan = write_plan(tmp_path / "tale.md", "Ship the thing", tier="tale")
        agent = _agent_session_root(
            archived_plan_path=str(plan),
            plan_path=str(plan),
            plan_committed=True,
            workspace_dir=str(tmp_path),
        )

        changed = warm_agent_session_plan_previews([agent])
        key = _agent_session_plan_preview_cache_key(agent)

        assert key is not None
        preview = changed[key]
        assert isinstance(preview, AgentSessionPlanPreview)
        assert preview.kind == "tale"

    def test_falls_back_to_the_first_concrete_member_when_root_is_empty(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        write_epic(tmp_path / "plans" / "epic.md")
        monkeypatch.setattr(plan_model, "_lookup_issue", lambda *_a, **_kw: None)

        member = _agent_session_member(
            epic_bead_id="sase-1",
            phase_bead_id="sase-1.1",
            epic_plan_ref="plans/epic.md",
            workspace_dir=str(tmp_path),
        )
        root = _agent_session_root(
            workspace_dir=str(tmp_path),
            followup_agents=[member],
        )

        changed = warm_agent_session_plan_previews([root])
        key = _agent_session_plan_preview_cache_key(root)

        assert key is not None
        preview = changed[key]
        assert preview is not None
        assert preview.kind == "phase"
        assert preview.title == "Canonical phase summaries"
        assert preview.parent_title == "Epic phase metadata"

    def test_forgetting_a_bead_drops_only_previews_resolved_from_it(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        write_epic(tmp_path / "plans" / "epic.md")
        monkeypatch.setattr(plan_model, "_lookup_issue", lambda *_a, **_kw: None)
        noted, other = (
            _agent_session_root(
                agent_name=name,
                agent_session=name,
                epic_bead_id="sase-1",
                phase_bead_id="sase-1.1",
                epic_plan_ref="plans/epic.md",
                workspace_dir=str(tmp_path),
                project_file=f"/projects/{name}/{name}.sase",
            )
            for name in ("alpha", "beta")
        )
        warm_agent_session_plan_previews([noted, other])

        forget_bead_session_previews("alpha", "sase-1.2")
        assert not should_resolve_agent_session_plan_preview(noted)
        forget_bead_session_previews("alpha", "sase-1.1")
        assert should_resolve_agent_session_plan_preview(noted)
        assert not should_resolve_agent_session_plan_preview(other)

    def test_authored_plan_wins_over_bead_identity(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        write_epic(tmp_path / "plans" / "epic.md")
        submitted = write_plan(
            tmp_path / "submitted.md",
            "Ship the phase's own plan",
            tier="tale",
        )
        monkeypatch.setattr(plan_model, "_lookup_issue", lambda *_a, **_kw: None)

        agent = _agent_session_root(
            agent_name="fam",
            agent_session="fam",
            phase_bead_id="sase-1.1",
            epic_bead_id="sase-1",
            epic_plan_ref="plans/epic.md",
            archived_plan_path=str(submitted),
            plan_action="tale",
            workspace_dir=str(tmp_path),
        )

        changed = warm_agent_session_plan_previews([agent])
        key = _agent_session_plan_preview_cache_key(agent)

        assert key is not None
        preview = changed[key]
        assert preview is not None
        assert preview.kind == "tale"
        assert preview.title == "Associated plan metadata"

    def test_newest_concrete_member_plan_wins_over_root_plan(
        self,
        tmp_path: Path,
    ) -> None:
        rejected = write_plan(
            tmp_path / "inspectable_monitor_indicator.md",
            "Rejected first proposal",
            title="Inspectable monitor indicator",
        )
        accepted = write_plan(
            tmp_path / "monitor_kill_lifecycle.md",
            "Accepted replacement proposal",
            title="Monitor kill lifecycle",
        )
        code = _agent_session_member(
            agent_name="fam--code",
            raw_suffix="20260822101010",
            parent_timestamp="20260822100000",
            plan_path=str(accepted),
            workspace_dir=str(tmp_path),
        )
        root = _agent_session_root(
            agent_name="fam--plan",
            raw_suffix="20260822100000",
            plan_chain_root=True,
            plan_path=str(rejected),
            workspace_dir=str(tmp_path),
            followup_agents=[code],
        )

        changed = warm_agent_session_plan_previews([root])
        key = _agent_session_plan_preview_cache_key(root)

        assert key is not None
        preview = changed[key]
        assert preview is not None
        assert preview.title == "Monitor kill lifecycle"

    def test_malformed_newer_member_plan_falls_back_to_root_plan(
        self,
        tmp_path: Path,
    ) -> None:
        root_plan = write_plan(
            tmp_path / "inspectable_monitor_indicator.md",
            "First proposal",
            title="Inspectable monitor indicator",
        )
        broken = tmp_path / "monitor_kill_lifecycle.md"
        broken.write_text("not frontmatter\n", encoding="utf-8")
        code = _agent_session_member(
            agent_name="fam--code",
            raw_suffix="20260822101010",
            parent_timestamp="20260822100000",
            plan_path=str(broken),
            workspace_dir=str(tmp_path),
        )
        root = _agent_session_root(
            agent_name="fam--plan",
            raw_suffix="20260822100000",
            plan_chain_root=True,
            plan_path=str(root_plan),
            workspace_dir=str(tmp_path),
            followup_agents=[code],
        )

        changed = warm_agent_session_plan_previews([root])
        key = _agent_session_plan_preview_cache_key(root)

        assert key is not None
        preview = changed[key]
        assert preview is not None
        assert preview.title == "Inspectable monitor indicator"

    def test_caches_none_when_nothing_resolves(self, tmp_path: Path) -> None:
        agent = _agent_session_root(workspace_dir=str(tmp_path))

        changed = warm_agent_session_plan_previews([agent])
        key = _agent_session_plan_preview_cache_key(agent)

        assert key is not None
        assert key in changed
        assert changed[key] is None

    def test_never_raises_when_one_agent_session_fails_to_resolve(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        plan = write_plan(tmp_path / "tale.md", "Ship the thing", tier="tale")
        good = _agent_session_root(
            agent_name="good",
            agent_session="good",
            archived_plan_path=str(plan),
            plan_path=str(plan),
            plan_committed=True,
            workspace_dir=str(tmp_path),
        )
        bad = _agent_session_root(
            agent_name="bad",
            agent_session="bad",
            workspace_dir=str(tmp_path),
        )

        real_resolve = cache_model.resolve_agent_plan_enrichment

        def flaky_resolve(candidate: Agent, **kwargs: object) -> object:
            if candidate.agent_name == "bad":
                raise RuntimeError("boom")
            return real_resolve(candidate, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(cache_model, "resolve_agent_plan_enrichment", flaky_resolve)

        changed = warm_agent_session_plan_previews([bad, good])

        good_key = _agent_session_plan_preview_cache_key(good)
        bad_key = _agent_session_plan_preview_cache_key(bad)
        assert good_key is not None
        assert bad_key is not None
        assert changed[good_key] is not None
        assert bad_key not in changed
