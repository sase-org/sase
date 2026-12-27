"""ACE PNG snapshots for fold-aware epic and swarm clan detail panels."""

from __future__ import annotations

from datetime import datetime

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui.models.agent_associated_plan import _AgentPlanEnrichment
from sase.bead.model import BeadNote, BeadNoteAttachment
from sase.scripts.sase_clan_summary_epic import _render_plan_summary
from sase.scripts.sase_clan_summary_task import _render_task_summary
from sase.sdd._plan_display_models import PlanProvenanceSection
from sase.sdd.plan_display import PlanDisplay, PlanDisplayPhase
from sase.sdd.plan_header_block import PlanHeaderSectionKind
from tests.ace.tui._bead_section_fixtures import bob_issue, install_bob_task_type
from tests.ace.tui.visual._ace_agents_png_snapshot_clan_fixtures import (
    clan_tree_agents,
    decorate_clan_panel_sections,
    epic_clan_agents,
    task_swarm_clan_agents,
    wave_clan_agents,
)
from tests.ace.tui.visual._ace_agents_png_snapshot_helpers import (
    assert_page_svg_contains,
    main_deck_scroll,
    pin_agents_visual_now,
)
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    patches,
    patch_startup_loaders,
    wait_for_startup,
    wait_for_svg_contains,
    wait_for_visual_idle,
)
from tests.ace.tui.visual.png_diff import AcePngSnapshotFixture

pytestmark = pytest.mark.visual

_RESEARCH_CLAN_SUMMARY = (
    "[bold #FFD75F]RESEARCH PROMPT:[/bold #FFD75F]\n"
    "[italic #D7D7FF]How do clan summaries stay fast, safe, and beautiful\n"
    "across every fold level?[/italic #D7D7FF]"
)

_EPIC_BEAD_PAGE_URL = (
    "https://github.com/sase-org/sase--beads/blob/main/pages/sase-6n/README.md"
)

_EPIC_CLAN_SUMMARY = _render_plan_summary(
    "sase-6n",
    PlanDisplay(
        title="Rich clan summaries",
        goal=(
            "Share launch context with stable authored phase details and no "
            "render-time lookups."
        ),
        authored_tier="epic",
        effective_tier="epic",
        actual_path="/workspace/sase/sase/repos/plans/202607/epic_clan_summary.md",
        display_path="sase/repos/plans/202607/epic_clan_summary.md",
        committed=True,
        exists=True,
        readable=True,
        frontmatter_readable=True,
        phase_availability="available",
        phases=(
            PlanDisplayPhase(
                id="runtime",
                title="Persist summaries at launch",
                depends_on=(),
                description=(
                    "Read the committed authored plan before consulting the "
                    "launch workspace bead store."
                ),
                size="small",
                model="codex/gpt-5",
            ),
            PlanDisplayPhase(
                id="tui",
                title="Render Rich markup safely",
                depends_on=("runtime",),
                description=(
                    "Keep shared PLAN-lane wrapping, phase metadata, and full "
                    "descriptions parseable."
                ),
                size="medium",
                model="claude/sonnet",
            ),
            PlanDisplayPhase(
                id="visuals",
                title="Ship epic clan panel coverage",
                depends_on=("runtime", "tui"),
                description="Inspect all three affected visual goldens.",
                size="large",
                model=None,
            ),
        ),
        validation_ok=True,
        provenance=(
            PlanProvenanceSection(
                kind=PlanHeaderSectionKind.BEAD,
                entries=("sase-6n",),
                targets=(_EPIC_BEAD_PAGE_URL,),
            ),
        ),
    ),
    page_url=_EPIC_BEAD_PAGE_URL,
)

_EPIC_CLAN_SUMMARY_WITH_PROMPT_HINTS = _render_plan_summary(
    "sase-6n",
    PlanDisplay(
        title="Clan hint targets",
        goal="Keep logical plan and archived prompt references actionable.",
        authored_tier="tale",
        effective_tier="tale",
        actual_path="/workspace/sase/sase/repos/plans/202608/hints.md",
        display_path="plan:202608/hints.md",
        committed=True,
        exists=True,
        readable=True,
        frontmatter_readable=True,
        phase_availability="not-applicable",
        phases=(),
        validation_ok=True,
        size="small",
        provenance=(
            PlanProvenanceSection(
                kind=PlanHeaderSectionKind.PROMPT,
                entries=("prompts/202608/hints.md",),
            ),
        ),
    ),
)


@pytest.fixture(autouse=True)
def _isolate_clan_plan_enrichment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep clan fold goldens independent of the ambient bead/plan store."""
    monkeypatch.setattr(
        "sase.ace.tui.widgets.prompt_panel._agent_display_header_summary."
        "resolve_agent_plan_enrichment",
        lambda *_args, **_kwargs: _AgentPlanEnrichment(
            "ordinary",
            None,
            None,
            (),
        ),
    )


async def test_epic_clan_panel_png_snapshots(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pin_agents_visual_now(monkeypatch, datetime(2026, 7, 17, 12, 15, 0))
    patch_startup_loaders(
        monkeypatch,
        agents=decorate_clan_panel_sections(
            epic_clan_agents(clan_summary=_EPIC_CLAN_SUMMARY)
        ),
    )

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 1)
        await wait_for_svg_contains(page, "CLAN")
        await wait_for_svg_contains(page, "Rich clan summaries")
        await wait_for_visual_idle(page)

        assert_page_svg_contains(page, "CLAN")
        assert_page_svg_contains(page, "sase-6n")
        assert_page_svg_contains(page, ".phase-runtime")
        assert_page_svg_contains(page, "Title:")
        assert_page_svg_contains(page, "Rich clan summaries")
        assert_page_svg_contains(page, "Counts:")
        assert_page_svg_contains(page, "phases")
        assert_page_svg_contains(page, "waves")
        assert_page_svg_contains(page, "Page:")
        assert_page_svg_contains(page, "3 agents")
        ace_png_visual.assert_page_png(
            page,
            "agents_clan_panel_epic_120x40",
            title="ACE epic clan panel fold level 1",
        )

        await page.press("z", "z")
        assert page.app.panel_fold_level.value == "expanded"
        await wait_for_visual_idle(page)
        ace_png_visual.assert_page_png(
            page,
            "agents_clan_panel_epic_level_2_120x40",
            title="ACE epic clan panel fold level 2",
        )

        await page.press("z", "z")
        assert page.app.panel_fold_level.value == "fully_expanded"
        await wait_for_visual_idle(page)
        ace_png_visual.assert_page_png(
            page,
            "agents_clan_panel_epic_level_3_120x40",
            title="ACE epic clan panel fold level 3",
        )

        container_identity = page.app._agents[page.app.current_idx].identity
        await page.press("1")
        await page.wait_for(
            lambda _state: (
                page.app._agents[page.app.current_idx].agent_name == "sase-6n.phase-tui"
            )
        )
        await page.press("apostrophe", "apostrophe")
        await page.wait_for(
            lambda _state: (
                page.app._agents[page.app.current_idx].identity == container_identity
            )
        )


async def test_clan_waves_ladder_png_snapshots(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("sase.config.core.get_max_running_agents", lambda: 10)
    pin_agents_visual_now(monkeypatch, datetime(2026, 10, 15, 12, 30, 0))
    patch_startup_loaders(monkeypatch, agents=wave_clan_agents())

    async with AcePage(query='"visual-wave"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await wait_for_visual_idle(page)

        epic_index = next(
            index
            for index, agent in enumerate(page.app._agents)
            if agent.is_clan_container and agent.agent_clan == "wave-epic"
        )
        for _ in range(len(page.app._agents)):
            if page.app.current_idx == epic_index:
                break
            await page.press("j")
        assert page.app._agents[page.app.current_idx].agent_clan == "wave-epic"
        await wait_for_svg_contains(page, "WAVES")
        await wait_for_svg_contains(page, "wave 1 in flight")
        await wait_for_visual_idle(page)

        assert_page_svg_contains(page, "WAVES")
        assert_page_svg_contains(page, "wave 1 in flight")
        ace_png_visual.assert_page_png(
            page,
            "agents_clan_waves_ladder_level_1_120x40",
            title="ACE clan WAVES ladder fold level 1",
        )

        await page.press("z", "z")
        assert page.app.panel_fold_level.value == "expanded"
        await wait_for_svg_contains(page, "after")
        await wait_for_visual_idle(page)
        assert_page_svg_contains(page, "after")
        ace_png_visual.assert_page_png(
            page,
            "agents_clan_waves_ladder_level_2_120x40",
            title="ACE clan WAVES ladder fold level 2",
        )

        await page.press("z", "z")
        assert page.app.panel_fold_level.value == "fully_expanded"
        await wait_for_svg_contains(page, "waits on")
        await wait_for_visual_idle(page)
        assert_page_svg_contains(page, "waits on")
        ace_png_visual.assert_page_png(
            page,
            "agents_clan_waves_ladder_level_3_120x40",
            title="ACE clan WAVES ladder fold level 3",
        )


async def test_epic_clan_panel_hint_mode_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``v`` must annotate the clan document in place, not replace it."""
    pin_agents_visual_now(monkeypatch, datetime(2026, 7, 17, 12, 15, 0))
    patch_startup_loaders(
        monkeypatch,
        agents=decorate_clan_panel_sections(
            epic_clan_agents(clan_summary=_EPIC_CLAN_SUMMARY)
        ),
    )

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 1)
        await wait_for_visual_idle(page)

        await page.press("v")
        await page.wait_for(lambda _state: bool(page.app._hint_mappings))
        await wait_for_svg_contains(page, "[1]")
        await wait_for_visual_idle(page)

        assert_page_svg_contains(page, "CLAN")
        assert_page_svg_contains(page, "[1]")
        ace_png_visual.assert_page_png(
            page,
            "agents_clan_panel_epic_hints_120x40",
            title="ACE epic clan panel in hint mode",
        )


async def test_epic_clan_panel_logical_prompt_hint_mode_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``v`` marks logical plan and archived prompt rows as whole tokens."""
    pin_agents_visual_now(monkeypatch, datetime(2026, 7, 17, 12, 15, 0))
    patch_startup_loaders(
        monkeypatch,
        agents=decorate_clan_panel_sections(
            epic_clan_agents(clan_summary=_EPIC_CLAN_SUMMARY_WITH_PROMPT_HINTS)
        ),
    )

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 1)
        await wait_for_visual_idle(page)

        await page.press("v")
        await page.wait_for(lambda _state: len(page.app._hint_mappings) >= 2)
        await wait_for_svg_contains(page, "plan:202608/")
        await wait_for_visual_idle(page)

        assert_page_svg_contains(page, "[1]")
        assert_page_svg_contains(page, "plan:202608/")
        assert_page_svg_contains(page, "hints.md")
        assert_page_svg_contains(page, "[2]")
        assert_page_svg_contains(page, "prompts/202608/")
        ace_png_visual.assert_page_png(
            page,
            "agents_clan_panel_epic_logical_prompt_hints_120x40",
            title="ACE epic clan panel logical and prompt hint mode",
        )


async def test_swarm_clan_panel_png_snapshots(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pin_agents_visual_now(monkeypatch, datetime(2026, 7, 17, 10, 15, 0))
    patch_startup_loaders(
        monkeypatch,
        agents=decorate_clan_panel_sections(
            clan_tree_agents(clan_summary=_RESEARCH_CLAN_SUMMARY)
        ),
    )

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 1)
        await wait_for_svg_contains(page, "CLAN")
        await wait_for_svg_contains(page, "RESEARCH PROMPT:")
        await wait_for_visual_idle(page)

        assert_page_svg_contains(page, "CLAN")
        assert_page_svg_contains(page, ".family")
        assert_page_svg_contains(page, "RESEARCH PROMPT:")
        assert_page_svg_contains(page, "across every fold level?")
        assert_page_svg_contains(page, "3 agents")
        # The Composition chip wraps between the count and ``session`` in the
        # compact header, so the two halves are asserted separately.
        assert_page_svg_contains(page, "3 agents · 1")
        assert_page_svg_contains(page, "session")
        # The compact CLAN MEMBERS jump panel lists the session lane as
        # ``.family``; its ``--code`` member appears only in the expanded roster.
        ace_png_visual.assert_page_png(
            page,
            "agents_clan_panel_swarm_120x40",
            title="ACE swarm clan panel fold level 1",
        )

        await page.press("z", "z")
        assert page.app.panel_fold_level.value == "expanded"
        await wait_for_visual_idle(page)
        prompt_scroll = main_deck_scroll(page)
        prompt_scroll.show_vertical_scrollbar = False
        await wait_for_visual_idle(page)
        ace_png_visual.assert_page_png(
            page,
            "agents_clan_panel_swarm_level_2_120x40",
            title="ACE swarm clan panel fold level 2",
        )

        await page.press("z", "z")
        assert page.app.panel_fold_level.value == "fully_expanded"
        await wait_for_visual_idle(page)
        prompt_scroll.show_vertical_scrollbar = False
        await wait_for_visual_idle(page)
        ace_png_visual.assert_page_png(
            page,
            "agents_clan_panel_swarm_level_3_120x40",
            title="ACE swarm clan panel fold level 3",
        )


def _bob_task_card() -> str:
    """Render the card through the real formatter for a Bob research task."""
    issue = bob_issue(
        title=(
            "Give agent card gates (in Obsidian) excellent support for viewing plan "
            "files in Obsidian somehow."
        ),
        fields={
            "bob_task": (
                "Task: sase_bob.md#^plans-in-obsidian · in sase_bob ‹ dev ‹ root\n"
                "Created: 2026-07-03\n\n"
                "Notes:\n"
                "- It would be great if we could render and view the plan file right "
                "there in Obsidian, but a link to the plan file would do.\n"
                "- image-1.png\n\n"
                "The Goal:\n"
                "- Approve a plan without leaving Obsidian\n\n"
                "what's next?:\n"
                "- Do the same for questions"
            ),
            "sase_block": (
                "#research_swarm(gemini=true, plan=true):: Can you do some research "
                "with the goal of helping me decide the best way to implement this?"
            ),
        },
    )
    issue.id = "dev-1t"
    issue.owner = "owner@example.com"
    issue.notes = [
        BeadNote(
            id="note-1",
            timestamp="2026-07-03T13:00:00Z",
            author=issue.owner,
            text="Attachments mirrored from the Bob task.\n\n@attachment:image-1.png",
            attachments=(
                BeadNoteAttachment(
                    name="image-1.png",
                    sha256="ab" * 32,
                    size_bytes=351866,
                    mime_type="image/png",
                    image=(2880, 1740),
                    visibility="public",
                ),
            ),
        )
    ]
    return _render_task_summary(
        issue,
        tribe="research",
        page_url="https://github.com/acme/dev--beads/blob/main/pages/dev-1t/README.md",
    )


async def test_bob_task_swarm_clan_panel_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Bob task's research swarm shows the whole task card at rest."""
    install_bob_task_type(monkeypatch)
    pin_agents_visual_now(monkeypatch, datetime(2026, 7, 17, 12, 15, 0))
    patch_startup_loaders(
        monkeypatch,
        agents=task_swarm_clan_agents(clan_summary=_bob_task_card()),
    )

    async with AcePage(query='"visual"', patches=patches(), size=(160, 60)) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 1)
        await wait_for_svg_contains(page, "RESEARCH TASK dev-1t")
        await wait_for_visual_idle(page)

        assert page.app._agents[page.app.current_idx].is_clan_container is True
        assert_page_svg_contains(page, "BOB TASK")
        assert_page_svg_contains(page, "2880×1740")
        assert_page_svg_contains(page, "Swarm:")
        assert_page_svg_contains(page, "Page:")
        ace_png_visual.assert_page_png(
            page,
            "agents_clan_panel_bob_task_160x60",
            title="ACE Bob task swarm clan panel",
        )


async def test_failed_clan_needs_attention_callout_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Clan detail NEEDS ATTENTION callout for the incident fixture."""
    from tests.ace.tui.visual._ace_agents_png_snapshot_clan_fixtures import (
        failed_clan_incident_agents,
    )

    pin_agents_visual_now(monkeypatch, datetime(2026, 11, 22, 12, 30, 0))
    patch_startup_loaders(monkeypatch, agents=failed_clan_incident_agents())

    async with AcePage(query='"visual-research"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 1)
        await wait_for_svg_contains(page, "CLAN")
        await wait_for_svg_contains(page, "NEEDS ATTENTION")
        await wait_for_visual_idle(page)

        assert page.app._agents[page.app.current_idx].is_clan_container is True
        assert_page_svg_contains(page, "CLAN")
        assert_page_svg_contains(page, "NEEDS ATTENTION")
        assert_page_svg_contains(page, "readopt")
        assert_page_svg_contains(page, "jump 0")
        ace_png_visual.assert_page_png(
            page,
            "agents_clan_panel_needs_attention_120x40",
            title="ACE clan panel NEEDS ATTENTION callout",
        )
