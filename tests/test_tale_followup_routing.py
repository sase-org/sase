"""Tale follow-up model routing, cross-tier stripping, and directive formatting."""

from __future__ import annotations

from pathlib import Path

from sase.axe.run_agent_exec_plan_accept_models import (
    plan_followup_base_meta,
    resolve_followup_model,
)
from sase.llm_provider._plan_utils import PlanApprovalResult
from sase.llm_provider.launch_selection import ALIAS_ORIGIN_DIRECTIVE, ALIAS_ORIGIN_NONE
from sase.llm_provider.load_balancing import rotation_state_path
from sase.plan_approval_actions import require_plan_approval_validation
from sase.sdd.frontmatter import parse_frontmatter
from sase.sdd.plan_archive import archive_plan_file
from sase.sdd.store import SddStore
from sase.tale_followup_routing import (
    validated_tale_followup_model_directive,
    validated_tale_followup_model_route,
)
from tests._axe_run_agent_exec_plan_helpers import make_ctx
from tests._axe_run_agent_exec_plan_followup_prompt_helpers import write_plan_file
from tests.plan_validation_helpers import VALID_EPIC_PLAN


def _epic_with_land_model(model: str = "claude/opus@xhigh") -> str:
    return VALID_EPIC_PLAN.replace(
        "title: Approved implementation\n",
        f"title: Approved implementation\nmodel: {model}\n",
    )


def test_explicit_concrete_plan_model_route(tmp_path: Path) -> None:
    plan_file = write_plan_file(tmp_path, size="medium", model="claude/opus@xhigh")
    route = validated_tale_followup_model_route(plan_file)

    assert route.directive == "claude/opus@xhigh"
    assert route.explicit_model is True
    assert validated_tale_followup_model_directive(plan_file) == "claude/opus@xhigh"


def test_size_derived_route_when_plan_model_is_unset(tmp_path: Path) -> None:
    plan_file = write_plan_file(tmp_path, size="small")
    route = validated_tale_followup_model_route(plan_file)

    assert route.directive == "@small"
    assert route.explicit_model is False


def test_followup_model_for_concrete_plan_model_clears_alias(
    tmp_path: Path,
) -> None:
    plan_file = write_plan_file(tmp_path, size="medium", model="claude/opus@xhigh")
    ctx = make_ctx(tmp_path, agent_model="opus", agent_llm_provider="claude")
    approval = PlanApprovalResult(action="approve", plan_file=plan_file)

    followup = resolve_followup_model(approval, ctx, followup_plan_file=plan_file)

    assert followup.model_prefix == "%model:claude/opus@xhigh\n"
    assert followup.model_alias is None
    assert followup.model_alias_trail == ()
    assert followup.model_alias_origin == ALIAS_ORIGIN_NONE
    assert followup.meta == ("claude", "opus")


def test_followup_model_for_xlarge_alias_keeps_directive_provenance(
    tmp_path: Path,
) -> None:
    plan_file = write_plan_file(tmp_path, size="small", model='"@xlarge"')
    ctx = make_ctx(tmp_path, agent_model="opus", agent_llm_provider="claude")
    approval = PlanApprovalResult(action="approve", plan_file=plan_file)
    before = (
        rotation_state_path().read_text(encoding="utf-8")
        if rotation_state_path().exists()
        else None
    )

    followup = resolve_followup_model(approval, ctx, followup_plan_file=plan_file)
    route = validated_tale_followup_model_route(plan_file)

    after = (
        rotation_state_path().read_text(encoding="utf-8")
        if rotation_state_path().exists()
        else None
    )
    assert followup.model_prefix == "%model:@xlarge\n"
    assert followup.model_alias == "xlarge"
    assert followup.model_alias_origin == ALIAS_ORIGIN_DIRECTIVE
    assert route.explicit_model is True
    assert after == before


def test_followup_model_for_xlarge_high_keeps_effort_and_skips_cursor(
    tmp_path: Path,
) -> None:
    plan_file = write_plan_file(tmp_path, size="medium", model='"@xlarge@high"')
    ctx = make_ctx(tmp_path, agent_model="opus", agent_llm_provider="claude")
    approval = PlanApprovalResult(action="approve", plan_file=plan_file)
    before = (
        rotation_state_path().read_text(encoding="utf-8")
        if rotation_state_path().exists()
        else None
    )

    followup = resolve_followup_model(approval, ctx, followup_plan_file=plan_file)

    after = (
        rotation_state_path().read_text(encoding="utf-8")
        if rotation_state_path().exists()
        else None
    )
    assert followup.model_prefix == "%model:@xlarge@high\n"
    assert followup.model_alias == "xlarge"
    assert followup.model_alias_origin == ALIAS_ORIGIN_DIRECTIVE
    assert after == before


def test_picker_model_wins_over_plan_model(tmp_path: Path) -> None:
    plan_file = write_plan_file(tmp_path, size="medium", model="claude/opus@xhigh")
    ctx = make_ctx(tmp_path, agent_model="opus", agent_llm_provider="claude")
    approval = PlanApprovalResult(
        action="approve",
        plan_file=plan_file,
        coder_model="sonnet",
    )

    followup = resolve_followup_model(approval, ctx, followup_plan_file=plan_file)

    assert followup.model_prefix == "%model:sonnet\n"
    assert followup.model_alias is None


def test_worker_sentinel_falls_through_to_plan_model(tmp_path: Path) -> None:
    plan_file = write_plan_file(tmp_path, size="medium", model="claude/opus@xhigh")
    ctx = make_ctx(tmp_path, agent_model="opus", agent_llm_provider="claude")
    approval = PlanApprovalResult(
        action="approve",
        plan_file=plan_file,
        coder_model="worker",
    )

    followup = resolve_followup_model(approval, ctx, followup_plan_file=plan_file)

    assert followup.model_prefix == "%model:claude/opus@xhigh\n"
    assert followup.model_alias is None
    assert followup.model_alias_origin == ALIAS_ORIGIN_NONE


def test_plan_followup_base_meta_drops_inherited_reasoning_effort() -> None:
    assert plan_followup_base_meta(
        {"reasoning_effort": "xhigh", "model": "opus", "llm_provider": "claude"}
    ) == {"model": "opus", "llm_provider": "claude"}
    unchanged = {"model": "opus"}
    assert plan_followup_base_meta(unchanged) is unchanged


def test_explicit_plan_model_preserves_expect_commit(tmp_path: Path) -> None:
    plan_file = write_plan_file(tmp_path, size="medium", model="claude/opus@xhigh")
    validation = require_plan_approval_validation(plan_file, "tale")

    assert validation.ok
    assert validation.plan is not None
    assert validation.plan.expect_commit is True
    assert validation.plan.model == "claude/opus@xhigh"


def test_cross_tier_approval_strips_epic_land_model(tmp_path: Path) -> None:
    plan = tmp_path / "epic.md"
    original = _epic_with_land_model()
    plan.write_text(original, encoding="utf-8")

    validation = require_plan_approval_validation(plan, "tale")

    assert validation.ok
    assert validation.plan is not None
    assert validation.plan.model is None
    assert validation.plan.size == "medium"
    assert plan.read_text(encoding="utf-8") == original
    assert validated_tale_followup_model_directive(plan) == "@medium"


def test_archive_strips_epic_land_model_when_stored_as_tale(tmp_path: Path) -> None:
    plans_root = tmp_path / "repo--plans"
    plans_root.mkdir()
    store = SddStore("sidecar_repos", plans_root, plans_root)
    source = tmp_path / "artifacts" / "child.md"
    source.parent.mkdir()
    original = _epic_with_land_model("claude/opus")
    source.write_text(original, encoding="utf-8")

    result = archive_plan_file(
        source,
        store,
        tier="tale",
        yyyymm="202607",
        primary_root=tmp_path,
    )

    archived_frontmatter, _, _ = parse_frontmatter(
        result.path.read_text(encoding="utf-8")
    )
    source_frontmatter, _, _ = parse_frontmatter(source.read_text(encoding="utf-8"))
    assert result.written
    assert "model" not in archived_frontmatter
    assert archived_frontmatter.get("tier") == "tale"
    assert source_frontmatter.get("model") == "claude/opus"
    assert source.read_text(encoding="utf-8") == original


def test_archive_doctor_strips_epic_land_model_before_commit_inspect(
    tmp_path: Path, monkeypatch
) -> None:
    from sase.bead.plan_archive_doctor import _archive_validation_detail

    source = tmp_path / "epic.md"
    source.write_text(_epic_with_land_model("claude/opus"), encoding="utf-8")
    captured: dict[str, str] = {}

    def _capture(content: str, **_kwargs: object) -> tuple[()]:
        captured["content"] = content
        return ()

    monkeypatch.setattr(
        "sase.bead.plan_archive_doctor._tier_for_source",
        lambda *_args, **_kwargs: "tale",
    )
    monkeypatch.setattr(
        "sase.sdd.committed_plan_validation.inspect_committed_plan",
        _capture,
    )

    detail = _archive_validation_detail(
        source, relpath="202607/epic.md", fallback_tier="tale"
    )

    assert detail == ""
    frontmatter, _, _ = parse_frontmatter(captured["content"])
    assert "model" not in frontmatter
    assert frontmatter.get("tier") == "tale"
    source_frontmatter, _, _ = parse_frontmatter(source.read_text(encoding="utf-8"))
    assert source_frontmatter.get("model") == "claude/opus"
