"""Prompt rendering edge-case tests for bead work plans."""

from __future__ import annotations

import sqlite3

import pytest

from sase.bead.model import PhaseSize
from sase.bead.work import (
    PatchLaunchContext,
    EPIC_CLAN_SUMMARY_SCRIPT,
    EpicWorkPlan,
    SASE_BEAD_ID_ENV,
    SASE_EPIC_BEAD_ID_ENV,
    SASE_EPIC_CLAN_SUMMARY_SCRIPT_ENV,
    SASE_EPIC_CLAN_TRIBE_ENV,
    SASE_EPIC_PLAN_REF_ENV,
    SASE_EPIC_PLAN_SNAPSHOT_ENV,
    SASE_PHASE_BEAD_ID_ENV,
    VCSLaunchContext,
    epic_work_segment_env,
    render_multi_prompt,
)
from sase.bead.work_plan import (
    _PhaseAssignment as PhaseAssignment,
)
from sase.agent.launch_bead import SASE_LAUNCH_BEAD_ID_ENV
from sase.agent.launch_validation import INTERNAL_AGENT_NAME_BYPASS_ENV
from sase.axe.commit_expectation_stamp import SASE_COMMIT_EXPECTATION_ENV
from sase.macro.directive_edit import PromptWaitDirective
from sase.macro.directives import DirectiveError, extract_prompt_directives
from sase.macro.workflow_models import Workflow

from .work_test_helpers import depends, epic, phase, seed, plan_from_conn


def _bead_wait_lines(rendered: str) -> list[str]:
    return [line for line in rendered.splitlines() if line.startswith("%w(bead=")]


class TestRenderEdgeCases:
    def test_legend_guidance_is_limited_to_xlarge_phase_segments(self) -> None:
        plan = EpicWorkPlan(
            epic_id="sase-legend",
            launch_tag_id="sase-legend",
            total_phase_count=2,
            phase_bead_ids=("sase-legend.1", "sase-legend.2"),
            waves=(
                (
                    PhaseAssignment(
                        bead_id="sase-legend.1",
                        agent_name="sase-legend.1",
                        waits_on=(),
                        blocker_bead_ids=(),
                        wave=0,
                        size=PhaseSize.XLARGE,
                    ),
                    PhaseAssignment(
                        bead_id="sase-legend.2",
                        agent_name="sase-legend.2",
                        waits_on=(),
                        blocker_bead_ids=(),
                        wave=0,
                        size=PhaseSize.SMALL,
                    ),
                ),
            ),
            land_agent_name="sase-legend.land",
            land_waits_on=("sase-legend.1", "sase-legend.2"),
        )

        rendered = render_multi_prompt(
            plan,
            work_phase_macro=Workflow(name="bd/work_phase_bead"),
            land_epic_macro=Workflow(name="bd/land_epic"),
            legend_plan=True,
        )
        epic_phase, support_phase, _land = rendered.split("\n---\n")

        assert "Legend phase: own one commissioned child epic" in epic_phase
        assert "RESEARCH in `sase bead read`" in epic_phase
        assert "Use a tale if earlier phases covered most of this scope." in epic_phase
        assert "Legend phase:" not in support_phase

    def test_vcs_context_prefixes_every_regular_epic_segment(
        self, conn: sqlite3.Connection
    ) -> None:
        seed(conn, [epic("e1"), phase("p1"), phase("p2")])
        plan = plan_from_conn(conn, "e1")

        rendered = render_multi_prompt(
            plan,
            work_phase_macro=Workflow(name="bd/work_phase_bead"),
            land_epic_macro=Workflow(name="bd/land_epic"),
            vcs_context=VCSLaunchContext(vcs_workflow="git", project_name="sase"),
        )

        segments = rendered.split("\n---\n")
        assert len(segments) == 3
        assert all(segment.startswith("+sase\n") for segment in segments)
        assert "#bd/work_phase_bead:p1" in rendered
        assert "#bd/work_phase_bead:p2" in rendered
        assert "#bd/land_epic:e1" in rendered

    def test_vcs_and_patch_wrappers_preserve_identical_bead_waits(
        self, conn: sqlite3.Connection
    ) -> None:
        seed(conn, [epic("e1"), phase("p1"), phase("p2")])
        depends(conn, "p2", "p1")
        plan = plan_from_conn(conn, "e1")

        vcs_rendered = render_multi_prompt(
            plan,
            work_phase_macro=Workflow(name="bd/work_phase_bead"),
            land_epic_macro=Workflow(name="bd/land_epic"),
            vcs_context=VCSLaunchContext(vcs_workflow="git", project_name="sase"),
        )
        patch_rendered = render_multi_prompt(
            plan,
            work_phase_macro=Workflow(name="bd/work_phase_bead"),
            land_epic_macro=Workflow(name="bd/land_epic"),
            patch_context=PatchLaunchContext(
                changespec_name="feature_epic",
                vcs_workflow="git",
                project_name="sase",
            ),
        )

        expected = ["%w(bead=p1)", "%w(bead=p1)", "%w(bead=p2)"]
        assert _bead_wait_lines(vcs_rendered) == expected
        assert _bead_wait_lines(patch_rendered) == expected

    def test_user_override_macro_names_propagate(
        self, conn: sqlite3.Connection
    ) -> None:
        seed(conn, [epic("e1"), phase("p1")])
        plan = plan_from_conn(conn, "e1")

        rendered = render_multi_prompt(
            plan,
            work_phase_macro=Workflow(name="custom/work_phase"),
            land_epic_macro=Workflow(name="custom/land"),
        )

        assert "#custom/work_phase:p1" in rendered
        assert "#custom/land:e1" in rendered

    def test_phase_agent_name_uses_bead_id(self, conn: sqlite3.Connection) -> None:
        seed(
            conn,
            [
                epic("sase-r"),
                phase("sase-r.1", parent_id="sase-r"),
            ],
        )
        plan = plan_from_conn(conn, "sase-r")
        assert plan.waves[0][0].agent_name == "sase-r.1"
        assert plan.land_agent_name == "sase-r.land"

    def test_nested_epic_declares_once_and_joins_land_segment(self) -> None:
        plan = EpicWorkPlan(
            epic_id="sase-42.3",
            launch_tag_id="sase-42.3",
            total_phase_count=1,
            phase_bead_ids=("sase-42.3.1",),
            waves=(
                (
                    PhaseAssignment(
                        bead_id="sase-42.3.1",
                        agent_name="sase-42.3.1",
                        waits_on=(),
                        blocker_bead_ids=(),
                        wave=0,
                    ),
                ),
            ),
            land_agent_name="sase-42.3.land",
            land_waits_on=("sase-42.3.1",),
        )

        rendered = render_multi_prompt(
            plan,
            work_phase_macro=Workflow(name="bd/work_phase_bead"),
            land_epic_macro=Workflow(name="bd/land_epic"),
        )

        phase_segment, land_segment = rendered.split("\n---\n")
        _, phase_directives = extract_prompt_directives(phase_segment)
        _, land_directives = extract_prompt_directives(land_segment)
        assert phase_directives.clan == "sase-42.3"
        assert land_directives.clan == "sase-42.3"
        assert phase_directives.tribe is None
        assert land_directives.tribe is None
        assert phase_directives.clan_tribe == "epic"
        assert land_directives.clan_tribe is None

        assert "%family" not in rendered
        assert (
            "%clan(sase-42.3, tribe=epic, "
            "summary_script=sase_clan_summary_epic)" in phase_segment
        )
        assert "%id(!sase-42.3.1, bead=sase-42.3.1)" in phase_segment
        assert "#bd/work_phase_bead:sase-42.3.1" in phase_segment
        assert "%id(!land, clan=sase-42.3, bead=sase-42.3)" in land_segment
        assert "%clan" not in land_segment
        assert "%w(sase-42.3.1, for_epic=false)" in land_segment
        assert "#bd/land_epic:sase-42.3" in land_segment

    def test_existing_epic_clan_uses_join_form_for_every_segment(self) -> None:
        plan = EpicWorkPlan(
            epic_id="sase-42",
            launch_tag_id="sase-42",
            total_phase_count=1,
            phase_bead_ids=("sase-42.1",),
            waves=(
                (
                    PhaseAssignment(
                        bead_id="sase-42.1",
                        agent_name="sase-42.1",
                        waits_on=(),
                        blocker_bead_ids=(),
                        wave=0,
                    ),
                ),
            ),
            land_agent_name="sase-42.land",
            land_waits_on=("sase-42.1",),
        )

        rendered = render_multi_prompt(
            plan,
            work_phase_macro=Workflow(name="bd/work_phase_bead"),
            land_epic_macro=Workflow(name="bd/land_epic"),
            declare_clan=False,
        )

        phase_segment, land_segment = rendered.split("\n---\n")
        assert "%clan" not in rendered
        assert "%id(!1, clan=sase-42, bead=sase-42.1)" in phase_segment
        assert "%id(!land, clan=sase-42, bead=sase-42)" in land_segment

    def test_epic_work_segment_env_tracks_phase_then_land_bead_ids(
        self,
        conn: sqlite3.Connection,
    ) -> None:
        seed(conn, [epic("e1"), phase("p1"), phase("p2")])
        plan = plan_from_conn(conn, "e1")

        plan_ref = "sdd/plans/202607/epic.md"
        assert epic_work_segment_env(plan, plan_ref=plan_ref) == (
            {
                SASE_BEAD_ID_ENV: "p1",
                SASE_LAUNCH_BEAD_ID_ENV: "p1",
                SASE_EPIC_BEAD_ID_ENV: "e1",
                SASE_EPIC_CLAN_SUMMARY_SCRIPT_ENV: EPIC_CLAN_SUMMARY_SCRIPT,
                SASE_EPIC_CLAN_TRIBE_ENV: "epic",
                SASE_EPIC_PLAN_REF_ENV: plan_ref,
                SASE_PHASE_BEAD_ID_ENV: "p1",
                INTERNAL_AGENT_NAME_BYPASS_ENV: "1",
                SASE_COMMIT_EXPECTATION_ENV: '{"mode":"required","source":"tag:work_phase_bead"}',
            },
            {
                SASE_BEAD_ID_ENV: "p2",
                SASE_LAUNCH_BEAD_ID_ENV: "p2",
                SASE_EPIC_BEAD_ID_ENV: "e1",
                SASE_EPIC_CLAN_TRIBE_ENV: "epic",
                SASE_EPIC_PLAN_REF_ENV: plan_ref,
                SASE_PHASE_BEAD_ID_ENV: "p2",
                INTERNAL_AGENT_NAME_BYPASS_ENV: "1",
                SASE_COMMIT_EXPECTATION_ENV: '{"mode":"required","source":"tag:work_phase_bead"}',
            },
            {
                SASE_BEAD_ID_ENV: "e1",
                SASE_LAUNCH_BEAD_ID_ENV: "e1",
                SASE_EPIC_BEAD_ID_ENV: "e1",
                SASE_EPIC_CLAN_TRIBE_ENV: "epic",
                SASE_EPIC_PLAN_REF_ENV: plan_ref,
                INTERNAL_AGENT_NAME_BYPASS_ENV: "1",
            },
        )

    def test_nested_epic_segment_env_uses_child_scoped_ids(self) -> None:
        plan = EpicWorkPlan(
            epic_id="sase-7z.5.1",
            launch_tag_id="sase-7z.5.1",
            total_phase_count=1,
            phase_bead_ids=("sase-7z.5.1.1",),
            waves=(
                (
                    PhaseAssignment(
                        bead_id="sase-7z.5.1.1",
                        agent_name="sase-7z.5.1.1",
                        waits_on=(),
                        blocker_bead_ids=(),
                        wave=0,
                    ),
                ),
            ),
            land_agent_name="sase-7z.5.1.land",
            land_waits_on=("sase-7z.5.1.1",),
        )

        phase_env, land_env = epic_work_segment_env(
            plan,
            plan_ref="sdd/plans/202607/nested.md",
        )

        assert phase_env[SASE_PHASE_BEAD_ID_ENV] == "sase-7z.5.1.1"
        assert phase_env[SASE_EPIC_BEAD_ID_ENV] == "sase-7z.5.1"
        assert phase_env[SASE_EPIC_CLAN_SUMMARY_SCRIPT_ENV] == EPIC_CLAN_SUMMARY_SCRIPT
        assert land_env[SASE_EPIC_BEAD_ID_ENV] == "sase-7z.5.1"
        assert SASE_PHASE_BEAD_ID_ENV not in land_env
        assert SASE_EPIC_CLAN_SUMMARY_SCRIPT_ENV not in land_env

    def test_epic_work_segment_env_exports_snapshot_to_every_segment(
        self,
        conn: sqlite3.Connection,
    ) -> None:
        seed(conn, [epic("e1"), phase("p1"), phase("p2")])
        plan = plan_from_conn(conn, "e1")
        snapshot = "/state/projects/project/artifacts/epic-plans/e1.md"

        envs = epic_work_segment_env(
            plan,
            plan_ref="sdd/plans/202607/epic.md",
            plan_snapshot=snapshot,
        )

        assert all(env[SASE_EPIC_PLAN_SNAPSHOT_ENV] == snapshot for env in envs)
        assert envs[0][SASE_EPIC_CLAN_SUMMARY_SCRIPT_ENV] == EPIC_CLAN_SUMMARY_SCRIPT
        assert all(SASE_EPIC_CLAN_SUMMARY_SCRIPT_ENV not in env for env in envs[1:])


def _render(
    plan: EpicWorkPlan,
    extra_waits: PromptWaitDirective | None = None,
    *,
    capacity: int | None = None,
) -> str:
    return render_multi_prompt(
        plan,
        work_phase_macro=Workflow(name="bd/work_phase_bead"),
        land_epic_macro=Workflow(name="bd/land_epic"),
        extra_waits=extra_waits,
        capacity=capacity,
    )


class TestCapacityDirective:
    def test_capacity_emits_queue_line_on_every_selected_segment(self) -> None:
        plan = EpicWorkPlan(
            epic_id="sase-42",
            launch_tag_id="sase-42",
            total_phase_count=2,
            phase_bead_ids=("sase-42.1", "sase-42.2"),
            waves=(
                (
                    PhaseAssignment(
                        bead_id="sase-42.1",
                        agent_name="sase-42.1",
                        waits_on=(),
                        blocker_bead_ids=(),
                        wave=0,
                    ),
                ),
                (
                    PhaseAssignment(
                        bead_id="sase-42.2",
                        agent_name="sase-42.2",
                        waits_on=("sase-42.1",),
                        blocker_bead_ids=("sase-42.1",),
                        wave=1,
                    ),
                ),
            ),
            land_agent_name="sase-42.land",
            land_waits_on=("sase-42.1", "sase-42.2"),
        )

        rendered = _render(plan, capacity=1)
        segments = rendered.split("\n---\n")

        assert "%queue(" not in _render(plan)
        assert len(segments) == 3
        assert all(segment.count("%queue(capacity=1)") == 1 for segment in segments)

        subset = render_multi_prompt(
            plan,
            work_phase_macro=Workflow(name="bd/work_phase_bead"),
            land_epic_macro=Workflow(name="bd/land_epic"),
            launch_names=frozenset({"sase-42.2", "sase-42.land"}),
            capacity=3,
        )
        subset_segments = subset.split("\n---\n")
        assert len(subset_segments) == 2
        assert all(
            segment.count("%queue(capacity=3)") == 1 for segment in subset_segments
        )

        land_only = render_multi_prompt(
            plan,
            work_phase_macro=Workflow(name="bd/work_phase_bead"),
            land_epic_macro=Workflow(name="bd/land_epic"),
            launch_names=frozenset({"sase-42.land"}),
            capacity=1,
        )
        assert "\n---\n" not in land_only
        assert land_only.count("%queue(capacity=1)") == 1

        mapped = render_multi_prompt(
            plan,
            work_phase_macro=Workflow(name="bd/work_phase_bead"),
            land_epic_macro=Workflow(name="bd/land_epic"),
            segment_capacity={
                "sase-42.1": 1,
                "sase-42.2": 1,
                "sase-42.land": 2,
            },
        )
        mapped_phase1, mapped_phase2, mapped_land = mapped.split("\n---\n")
        assert mapped_phase1.count("%queue(capacity=1)") == 1
        assert mapped_phase2.count("%queue(capacity=1)") == 1
        assert mapped_land.count("%queue(capacity=2)") == 1
        assert "%queue(" not in render_multi_prompt(
            plan,
            work_phase_macro=Workflow(name="bd/work_phase_bead"),
            land_epic_macro=Workflow(name="bd/land_epic"),
            segment_capacity={},
        )

    def test_capacity_composes_with_weight_only_land_queue(self) -> None:
        plan = EpicWorkPlan(
            epic_id="sase-42",
            launch_tag_id="sase-42",
            total_phase_count=1,
            phase_bead_ids=("sase-42.1",),
            waves=(
                (
                    PhaseAssignment(
                        bead_id="sase-42.1",
                        agent_name="sase-42.1",
                        waits_on=(),
                        blocker_bead_ids=(),
                        wave=0,
                    ),
                ),
            ),
            land_agent_name="sase-42.land",
            land_waits_on=("sase-42.1",),
        )

        land_segment = _render(plan, capacity=3).split("\n---\n")[-1]
        _cleaned, directives = extract_prompt_directives(land_segment + "\n%q(w=2.0)")

        assert directives.wait_runners == 3
        assert directives.queue_weight == 2.0
        assert directives.queue_weight_explicit is True

    def test_duplicate_capacity_still_comes_from_shared_validation(self) -> None:
        plan = EpicWorkPlan(
            epic_id="sase-42",
            launch_tag_id="sase-42",
            total_phase_count=1,
            phase_bead_ids=("sase-42.1",),
            waves=(
                (
                    PhaseAssignment(
                        bead_id="sase-42.1",
                        agent_name="sase-42.1",
                        waits_on=(),
                        blocker_bead_ids=(),
                        wave=0,
                    ),
                ),
            ),
            land_agent_name="sase-42.land",
            land_waits_on=("sase-42.1",),
        )

        phase_segment = _render(plan, capacity=3).split("\n---\n")[0]

        with pytest.raises(DirectiveError, match="Duplicate %queue capacity"):
            extract_prompt_directives(phase_segment + "\n%q(capacity=4)")


class TestExtraWaits:
    def test_extra_waits_land_on_root_and_land_only_not_dependents(self) -> None:
        extra = PromptWaitDirective(agents=("dep",), beads=("sase-64.3",))
        plan = EpicWorkPlan(
            epic_id="sase-42",
            launch_tag_id="sase-42",
            total_phase_count=2,
            phase_bead_ids=("sase-42.1", "sase-42.2"),
            waves=(
                (
                    PhaseAssignment(
                        bead_id="sase-42.1",
                        agent_name="sase-42.1",
                        waits_on=(),
                        blocker_bead_ids=(),
                        wave=0,
                    ),
                ),
                (
                    PhaseAssignment(
                        bead_id="sase-42.2",
                        agent_name="sase-42.2",
                        waits_on=("sase-42.1",),
                        blocker_bead_ids=("sase-42.1",),
                        wave=1,
                    ),
                ),
            ),
            land_agent_name="sase-42.land",
            land_waits_on=("sase-42.1", "sase-42.2"),
        )

        without = _render(plan)
        with_extra = _render(plan, extra)
        root, dependent, land = with_extra.split("\n---\n")

        assert with_extra != without
        assert root.splitlines()[-3:] == [
            "%w:dep",
            "%w(bead=sase-64.3)",
            "#bd/work_phase_bead:sase-42.1",
        ]
        assert "%w:dep" not in dependent
        assert "%w(bead=sase-64.3)" not in dependent
        assert dependent.splitlines()[-3:] == [
            "%w(sase-42.1, for_epic=false)",
            "%w(bead=sase-42.1)",
            "#bd/work_phase_bead:sase-42.2",
        ]
        assert "%w:dep" not in land
        assert "%w(bead=sase-64.3)" not in land
        assert land.splitlines()[-4:] == [
            "%w(sase-42.1,sase-42.2, for_epic=false)",
            "%w(bead=sase-42.1)",
            "%w(bead=sase-42.2)",
            "#bd/land_epic:sase-42",
        ]

    def test_extra_waits_append_after_blocker_bead_lines(self) -> None:
        plan = EpicWorkPlan(
            epic_id="sase-42",
            launch_tag_id="sase-42",
            total_phase_count=1,
            phase_bead_ids=("sase-42.1",),
            waves=(
                (
                    PhaseAssignment(
                        bead_id="sase-42.1",
                        agent_name="sase-42.1",
                        waits_on=(),
                        blocker_bead_ids=("sase-42.0",),
                        wave=0,
                    ),
                ),
            ),
            land_agent_name="sase-42.land",
            land_waits_on=("sase-42.1",),
        )

        rendered = _render(
            plan,
            PromptWaitDirective(agents=("dep",), beads=("sase-64.3",)),
        )
        root, _land = rendered.split("\n---\n")
        assert root.splitlines()[-4:] == [
            "%w(bead=sase-42.0)",
            "%w:dep",
            "%w(bead=sase-64.3)",
            "#bd/work_phase_bead:sase-42.1",
        ]

    def test_land_only_plan_receives_extra_waits(self) -> None:
        plan = EpicWorkPlan(
            epic_id="sase-42",
            launch_tag_id="sase-42",
            total_phase_count=2,
            phase_bead_ids=("sase-42.1", "sase-42.2"),
            waves=(),
            land_agent_name="sase-42.land",
            land_waits_on=(),
        )

        rendered = _render(
            plan,
            PromptWaitDirective(agents=("dep",), beads=("sase-64.3",)),
        )
        assert "\n---\n" not in rendered
        assert rendered.splitlines()[-5:] == [
            "%w(bead=sase-42.1)",
            "%w(bead=sase-42.2)",
            "%w:dep",
            "%w(bead=sase-64.3)",
            "#bd/land_epic:sase-42",
        ]

    def test_agents_only_and_beads_only_extra_waits(self) -> None:
        plan = EpicWorkPlan(
            epic_id="sase-42",
            launch_tag_id="sase-42",
            total_phase_count=1,
            phase_bead_ids=("sase-42.1",),
            waves=(
                (
                    PhaseAssignment(
                        bead_id="sase-42.1",
                        agent_name="sase-42.1",
                        waits_on=(),
                        blocker_bead_ids=(),
                        wave=0,
                    ),
                ),
            ),
            land_agent_name="sase-42.land",
            land_waits_on=("sase-42.1",),
        )

        agents_only = _render(plan, PromptWaitDirective(agents=("dep", "other")))
        beads_only = _render(plan, PromptWaitDirective(beads=("sase-1", "sase-2")))
        root_agents, _ = agents_only.split("\n---\n")
        root_beads, _ = beads_only.split("\n---\n")
        assert root_agents.splitlines()[-2:] == [
            "%w:dep,other",
            "#bd/work_phase_bead:sase-42.1",
        ]
        assert root_beads.splitlines()[-3:] == [
            "%w(bead=sase-1)",
            "%w(bead=sase-2)",
            "#bd/work_phase_bead:sase-42.1",
        ]

    def test_turn_extra_waits_render_as_target_turn(self) -> None:
        plan = EpicWorkPlan(
            epic_id="sase-42",
            launch_tag_id="sase-42",
            total_phase_count=1,
            phase_bead_ids=("sase-42.1",),
            waves=(
                (
                    PhaseAssignment(
                        bead_id="sase-42.1",
                        agent_name="sase-42.1",
                        waits_on=(),
                        blocker_bead_ids=(),
                        wave=0,
                    ),
                ),
            ),
            land_agent_name="sase-42.land",
            land_waits_on=("sase-42.1",),
        )

        rendered = _render(
            plan,
            PromptWaitDirective(
                agents=("dep", "other"),
                beads=("sase-64.3",),
                turn_target_agents=("other",),
            ),
        )
        root, _ = rendered.split("\n---\n")
        assert root.splitlines()[-4:] == [
            "%w:dep",
            "%wait(other, target=turn)",
            "%w(bead=sase-64.3)",
            "#bd/work_phase_bead:sase-42.1",
        ]

    def test_empty_extra_waits_leave_prompt_unchanged(self) -> None:
        plan = EpicWorkPlan(
            epic_id="sase-42",
            launch_tag_id="sase-42",
            total_phase_count=1,
            phase_bead_ids=("sase-42.1",),
            waves=(
                (
                    PhaseAssignment(
                        bead_id="sase-42.1",
                        agent_name="sase-42.1",
                        waits_on=(),
                        blocker_bead_ids=(),
                        wave=0,
                    ),
                ),
            ),
            land_agent_name="sase-42.land",
            land_waits_on=("sase-42.1",),
        )

        assert _render(plan) == _render(plan, PromptWaitDirective())
        assert _render(plan) == _render(plan, None)
