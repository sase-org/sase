"""sase's TUI PNG visual snapshot coverage for Agents-tab waiting-agent rows."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.widgets.prompt_panel import AgentPromptPanel
from sase.core.agent_scan_wire_markers_wait_identity import (
    BareWaitWire,
    WaitIdentityTargetWire,
)
from sase.core.wait_epic_follow_view import EpicFollowView
from tests.ace.tui.visual._ace_agents_png_snapshot_helpers import (
    assert_page_svg_contains,
    assert_page_svg_styled_text_contains,
    choose_agent_metadata_view,
    page_svg_text,
    prompt_header_and_body_text,
)
from tests.ace.tui.visual._ace_agents_png_snapshot_zoom_fixtures import (
    waiting_tribe_agents,
    waiting_unknown_agents,
)
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    patches,
    patch_startup_loaders,
    wait_for_startup,
    wait_for_state,
    wait_for_svg_contains,
    wait_for_visual_idle,
)
from tests.ace.tui.visual.png_diff import AcePngSnapshotFixture

pytestmark = pytest.mark.visual


def _seed_wait_bead_status_cache() -> None:
    from sase.ace.tui.models.agent_wait_beads import _WAIT_BEAD_STATUS_CACHE

    _WAIT_BEAD_STATUS_CACHE.clear()
    _WAIT_BEAD_STATUS_CACHE.set(("sase", "run-bead"), "in_progress")
    _WAIT_BEAD_STATUS_CACHE.set(("sase", "done-bead"), "closed")
    _WAIT_BEAD_STATUS_CACHE.set(("sase", "open-bead"), "open")


def _seed_single_bead_wait_status_cache() -> None:
    from sase.ace.tui.models.agent_wait_beads import _WAIT_BEAD_STATUS_CACHE

    _WAIT_BEAD_STATUS_CACHE.clear()
    _WAIT_BEAD_STATUS_CACHE.set(("sase", "sase-yz"), "in_progress")
    _WAIT_BEAD_STATUS_CACHE.set(("sase", "sase-alpha.pipeline.review.12"), "open")
    _WAIT_BEAD_STATUS_CACHE.set(("sase", "mixed-bead"), "in_progress")


def _clear_wait_bead_status_cache() -> None:
    from sase.ace.tui.models.agent_wait_beads import _WAIT_BEAD_STATUS_CACHE

    _WAIT_BEAD_STATUS_CACHE.clear()


_FOLLOW_SINCE = datetime(
    2026, 10, 6, 14, 32, 0, tzinfo=ZoneInfo("America/New_York")
).timestamp()


def _seed_epic_follow_cache() -> None:
    from sase.ace.tui.models.agent_wait_beads import _WAIT_BEAD_STATUS_CACHE

    _WAIT_BEAD_STATUS_CACHE.clear()
    _WAIT_BEAD_STATUS_CACHE.set(("sase", "sase-7k"), "in_progress")
    _WAIT_BEAD_STATUS_CACHE.set(("sase", "sase-7m"), "in_progress")


def _epic_follow_agents(
    cl_name: str,
    waiter_name: str,
    *,
    state: str,
    epic_ids: tuple[str, ...] = ("sase-7k",),
    reason: str | None = None,
) -> list[Agent]:
    project_file = "/workspace/sase/visual_epic_follow.sase"
    if state == "following":
        waiting_for_beads = list(epic_ids)
        added_bead_ids = tuple(epic_ids)
    else:
        waiting_for_beads = []
        added_bead_ids = ()
    return [
        Agent(
            agent_type=AgentType.RUNNING,
            cl_name=cl_name,
            project_file=project_file,
            status="WAITING",
            start_time=datetime(2026, 10, 6, 14, 30, 0),
            raw_suffix=f"20261006-143000-{waiter_name}",
            agent_name=waiter_name,
            waiting_for=["planner"],
            waiting_for_beads=waiting_for_beads,
            wait_for_epics_of=["planner"],
            wait_epic_follows=[
                EpicFollowView(
                    target="planner",
                    state=state,
                    epic_ids=tuple(epic_ids) if state == "following" else (),
                    added_bead_ids=added_bead_ids,
                    members=("planner",),
                    since=_FOLLOW_SINCE,
                    reason=reason,
                    resume_command=(
                        "sase bead work plan:202610/wait_for_epic.md"
                        if state == "blocked"
                        else None
                    ),
                )
            ],
            llm_provider="codex",
            model="gpt-5",
        ),
        Agent(
            agent_type=AgentType.RUNNING,
            cl_name=cl_name,
            project_file=project_file,
            status="DONE",
            start_time=datetime(2026, 10, 6, 14, 20, 0),
            raw_suffix="20261006-142000-planner",
            agent_name="planner",
            llm_provider="codex",
            model="gpt-5",
        ),
    ]


def _single_bead_wait_agents() -> list[Agent]:
    project_file = "/workspace/sase/visual_project.sase"
    return [
        Agent(
            agent_type=AgentType.RUNNING,
            cl_name="single-bead-short",
            project_file=project_file,
            status="WAITING",
            start_time=datetime(2026, 5, 9, 10, 30, 0),
            raw_suffix="20260509-103000-single-short",
            agent_name="single.short",
            waiting_for_beads=["sase-yz"],
            llm_provider="codex",
            model="gpt-5",
        ),
        Agent(
            agent_type=AgentType.RUNNING,
            cl_name="single-bead-long",
            project_file=project_file,
            status="WAITING",
            start_time=datetime(2026, 5, 9, 10, 31, 0),
            raw_suffix="20260509-103100-single-long",
            agent_name="single.long",
            waiting_for_beads=["sase-alpha.pipeline.review.12"],
            llm_provider="codex",
            model="gpt-5",
        ),
        Agent(
            agent_type=AgentType.RUNNING,
            cl_name="single-bead-mixed",
            project_file=project_file,
            status="WAITING",
            start_time=datetime(2026, 5, 9, 10, 32, 0),
            raw_suffix="20260509-103200-mixed",
            agent_name="mixed.wait",
            waiting_for=["builder"],
            waiting_for_beads=["mixed-bead"],
            llm_provider="codex",
            model="gpt-5",
        ),
        Agent(
            agent_type=AgentType.RUNNING,
            cl_name="single-bead-builder",
            project_file=project_file,
            status="RUNNING",
            start_time=datetime(2026, 5, 9, 10, 33, 0),
            raw_suffix="20260509-103300-builder",
            agent_name="builder",
            llm_provider="codex",
            model="gpt-5",
        ),
    ]


def _bare_previous_prompt_wait_agents() -> list[Agent]:
    project_file = "/workspace/tailnet/tailnet.sase"
    target_dir = "/workspace/tailnet/artifacts/ace-run/2026/12/06/20261206205348"
    return [
        Agent(
            agent_type=AgentType.RUNNING,
            cl_name="waiter",
            project_file=project_file,
            status="WAITING",
            start_time=datetime(2026, 12, 6, 20, 54, 20),
            raw_suffix="20261206205420",
            artifacts_dir="/workspace/tailnet/artifacts/ace-run/2026/12/06/20261206205420",
            agent_name="1kt",
            wait_identity_targets=[
                WaitIdentityTargetWire(
                    artifact_dir=target_dir,
                    project_name="tailnet",
                    timestamp="261206_205348",
                )
            ],
            bare_wait=BareWaitWire(
                rule="previous_prompt",
                name="1ks",
                artifact_dir=target_dir,
                project_name="tailnet",
                timestamp="261206_205348",
            ),
            llm_provider="codex",
            model="gpt-5",
        ),
        Agent(
            agent_type=AgentType.RUNNING,
            cl_name="target",
            project_file=project_file,
            status="RUNNING",
            start_time=datetime(2026, 12, 6, 20, 53, 48),
            raw_suffix="20261206205348",
            artifacts_dir=target_dir,
            agent_name="1ks",
            llm_provider="codex",
            model="gpt-5",
        ),
    ]


async def _wait_for_wait_bead_statuses(page: AcePage) -> None:
    def has_status_badges() -> bool:
        try:
            assert_page_svg_styled_text_contains(
                page,
                "[beads] run-bead ◐, done-bead ●, open-bead ○",
            )
        except AssertionError:
            return False
        return True

    await wait_for_state(
        page,
        has_status_badges,
        description="wait bead status badges",
    )
    await wait_for_visual_idle(page)


async def test_agents_waiting_single_bead_labels_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_single_bead_wait_status_cache()
    try:
        patch_startup_loaders(
            monkeypatch,
            agents=_single_bead_wait_agents(),
        )

        async with AcePage(query='"single-bead"', patches=patches()) as page:
            await wait_for_startup(page)
            await page.press("shift+tab")
            await page.expect_state("tab", "agents")
            await page.expect_state("agent_count", 4)
            await wait_for_svg_contains(page, "sase-yz")
            await wait_for_visual_idle(page)

            assert_page_svg_styled_text_contains(page, "WAITING ◐ sase-yz")
            assert_page_svg_styled_text_contains(
                page,
                "WAITING ○ sase-alpha.pipeline.review.12",
            )
            assert_page_svg_styled_text_contains(page, "WAITING ▶1 ◐1")
            assert_page_svg_contains(page, "⏳")
            combined = prompt_header_and_body_text(
                page.app.query_one("#agent-prompt-panel", AgentPromptPanel)
            )
            assert "Wait:" in combined
            assert "[beads]" in combined
            assert "sase-yz" in combined
            assert_page_svg_contains(page, "sase-yz")
            ace_png_visual.assert_page_png(
                page,
                "agents_waiting_single_bead_labels_120x40",
                title="ACE agents single bead wait labels",
            )
    finally:
        _clear_wait_bead_status_cache()


async def test_agents_waiting_bare_previous_prompt_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_startup_loaders(
        monkeypatch,
        agents=_bare_previous_prompt_wait_agents(),
    )

    async with AcePage(query='"wait-bare"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 2)
        await wait_for_svg_contains(page, "1kt")
        await wait_for_visual_idle(page)

        selected = page.app._get_selected_agent()
        assert selected is not None and selected.agent_name == "1kt"
        assert_page_svg_styled_text_contains(page, "WAITING ▶ 1ks")
        combined = prompt_header_and_body_text(
            page.app.query_one("#agent-prompt-panel", AgentPromptPanel)
        )
        assert (
            "Wait: [agents] 1ks ▶ · agent only · via %w (previous prompt)" in combined
        )
        ace_png_visual.assert_page_png(
            page,
            "agents_waiting_bare_previous_prompt_120x40",
            title="ACE agents bare previous-prompt wait target",
        )


async def test_agents_waiting_on_roster_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_startup_loaders(
        monkeypatch,
        agents=_bare_previous_prompt_wait_agents(),
    )

    async with AcePage(query='"wait-bare"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 2)
        await wait_for_svg_contains(page, "1kt")
        await wait_for_visual_idle(page)

        selected = page.app._get_selected_agent()
        assert selected is not None and selected.agent_name == "1kt"
        jump_map = page.app._member_jump_maps[selected.identity]
        assert [section.title for section in jump_map.sections] == ["WAITING ON"]
        assert [target.label for target in jump_map.targets] == ["1ks"]
        assert jump_map.targets[0].number == "0"
        await page.press(".")
        await wait_for_svg_contains(page, "WAITING ON")
        await wait_for_visual_idle(page)
        ace_png_visual.assert_page_png(
            page,
            "agents_waiting_on_roster_120x40",
            title="ACE agents WAITING ON jump roster",
        )


async def test_agents_waiting_single_bead_labels_narrow_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_single_bead_wait_status_cache()
    try:
        patch_startup_loaders(
            monkeypatch,
            agents=_single_bead_wait_agents(),
        )

        async with AcePage(
            query='"single-bead"',
            patches=patches(),
            size=(90, 32),
        ) as page:
            await wait_for_startup(page)
            await page.press("shift+tab")
            await page.expect_state("tab", "agents")
            await page.expect_state("agent_count", 4)
            await page.press("j", "j")
            await wait_for_svg_contains(page, "sase-alpha.pipeline.review.12")
            await wait_for_visual_idle(page)

            assert_page_svg_styled_text_contains(page, "WAITING ◐ sase-yz")
            assert_page_svg_styled_text_contains(
                page,
                "WAITING ○ sase-alpha.pipeline.review.12",
            )
            assert_page_svg_styled_text_contains(page, "WAITING ▶1 ◐1")
            assert_page_svg_contains(page, "sase-alpha.pipeline.review.12")
            ace_png_visual.assert_page_png(
                page,
                "agents_waiting_single_bead_labels_90x32",
                title="ACE agents single bead wait labels narrow",
            )
    finally:
        _clear_wait_bead_status_cache()


async def test_agents_waiting_missing_target_row_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_wait_bead_status_cache()
    try:
        patch_startup_loaders(
            monkeypatch,
            agents=waiting_unknown_agents(),
        )

        async with AcePage(query='"wait-unknown"', patches=patches()) as page:
            await wait_for_startup(page)
            await page.press("shift+tab")
            await page.expect_state("tab", "agents")
            await page.expect_state("agent_count", 4)
            await wait_for_svg_contains(page, "wait-unknown")
            await wait_for_visual_idle(page)

            assert_page_svg_styled_text_contains(page, "WAITING ✗1 ▶1 ◐1 ✓1 ●1 ?1 ○1")
            assert_page_svg_styled_text_contains(page, "?1 ○1")
            assert_page_svg_styled_text_contains(page, "▶1")
            assert_page_svg_styled_text_contains(page, "◐1")
            assert_page_svg_contains(page, "⏳")
            combined = prompt_header_and_body_text(
                page.app.query_one("#agent-prompt-panel", AgentPromptPanel)
            )
            assert "Wait:" in combined
            assert "[agents]" in combined
            assert "[beads]" in combined
            assert "coder" in combined
            assert "builder" in combined
            assert "reviewer" in combined
            assert_page_svg_contains(page, "✓")
            assert_page_svg_contains(page, "▶")
            assert_page_svg_contains(page, "✗")
            assert_page_svg_contains(page, "?")
            ace_png_visual.assert_page_png(
                page,
                "agents_waiting_missing_target_row_120x40",
                title="ACE agents missing wait target row and detail",
            )
    finally:
        _clear_wait_bead_status_cache()


async def test_agents_waiting_tribe_target_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_startup_loaders(
        monkeypatch,
        agents=waiting_tribe_agents(),
    )

    async with AcePage(query='"wait-tribe"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 2)
        await wait_for_svg_contains(page, "@epic")
        await wait_for_visual_idle(page)

        assert_page_svg_contains(page, "WAITING")
        assert_page_svg_contains(page, "⏳")
        combined = prompt_header_and_body_text(
            page.app.query_one("#agent-prompt-panel", AgentPromptPanel)
        )
        assert "Wait:" in combined
        assert "[tribes]" in combined
        assert "@epic" in combined
        assert "epic.builder" in combined
        assert_page_svg_contains(page, "▶")
        assert "WAITING ?" not in page.export_svg(title="tribe wait assertion")
        ace_png_visual.assert_page_png(
            page,
            "agents_waiting_tribe_target_row_120x40",
            title="ACE agents pending tribe wait row and detail",
        )


async def test_agents_waiting_unknown_detail_header_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_wait_bead_status_cache()
    try:
        patch_startup_loaders(
            monkeypatch,
            agents=waiting_unknown_agents(),
        )

        async with AcePage(
            query='"wait-unknown"', size=(200, 40), patches=patches()
        ) as page:
            await wait_for_startup(page)
            await page.press("shift+tab")
            await page.expect_state("tab", "agents")
            await page.expect_state("agent_count", 4)
            await wait_for_visual_idle(page)
            await choose_agent_metadata_view(page)
            await wait_for_svg_contains(page, "ghost")
            # The Wait section lives in the identity header above the deck; ``d``
            # expands that header to its full detail.
            await page.press("d")
            # The header wraps the bead status line, so match its tokens.
            bead_tokens = (
                "[beads]",
                "run-bead",
                "◐",
                "done-bead",
                "●",
                "open-bead",
                "○",
            )
            await wait_for_state(
                page,
                lambda: all(
                    token in page_svg_text(page, title="ACE wait header probe")
                    for token in bead_tokens
                ),
                description="wait bead status badges in the expanded header",
            )
            await wait_for_visual_idle(page)
            visible = page_svg_text(page, title="ACE wait header assertion")

            assert "Wait:" in visible
            for name in ("coder", "builder", "reviewer", "ghost"):
                assert name in visible
            for glyph in ("✓", "▶", "✗", "?"):
                assert glyph in visible
            ace_png_visual.assert_page_png(
                page,
                "agents_waiting_unknown_header_200x40",
                title="ACE agents waiting unknown expanded header",
            )
    finally:
        _clear_wait_bead_status_cache()


async def test_agents_waiting_epic_follow_launching_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_epic_follow_cache()
    try:
        patch_startup_loaders(
            monkeypatch,
            agents=_epic_follow_agents(
                "epic-follow-launching", "launch-waiter", state="launching"
            ),
        )

        async with AcePage(query='"epic-follow"', patches=patches()) as page:
            await wait_for_startup(page)
            await page.press("shift+tab")
            await page.expect_state("tab", "agents")
            await page.expect_state("agent_count", 2)
            await wait_for_svg_contains(page, "launch-waiter")
            await wait_for_visual_idle(page)

            assert_page_svg_styled_text_contains(page, "↪ epic…")
            combined = prompt_header_and_body_text(
                page.app.query_one("#agent-prompt-panel", AgentPromptPanel)
            )
            assert "Wait:" in combined
            assert "[agents]" in combined
            assert "epic launching…" in combined
            ace_png_visual.assert_page_png(
                page,
                "agents_waiting_epic_follow_launching_120x40",
                title="ACE agents epic-follow launching row and lane",
            )
    finally:
        _clear_wait_bead_status_cache()


async def test_agents_waiting_epic_follow_following_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_epic_follow_cache()
    try:
        patch_startup_loaders(
            monkeypatch,
            agents=_epic_follow_agents(
                "epic-follow-following", "follow-waiter", state="following"
            ),
        )

        async with AcePage(query='"epic-follow"', patches=patches()) as page:
            await wait_for_startup(page)
            await page.press("shift+tab")
            await page.expect_state("tab", "agents")
            await page.expect_state("agent_count", 2)
            await wait_for_svg_contains(page, "sase-7k")
            await wait_for_visual_idle(page)

            assert_page_svg_styled_text_contains(page, "↪ ◐ sase-7k")
            combined = prompt_header_and_body_text(
                page.app.query_one("#agent-prompt-panel", AgentPromptPanel)
            )
            assert "Wait:" in combined
            assert "[agents]" in combined
            assert "↪ sase-7k" in combined
            assert "[beads]" not in combined
            ace_png_visual.assert_page_png(
                page,
                "agents_waiting_epic_follow_following_120x40",
                title="ACE agents epic-follow following row and lane",
            )
    finally:
        _clear_wait_bead_status_cache()


async def test_agents_waiting_epic_follow_multi_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_epic_follow_cache()
    try:
        patch_startup_loaders(
            monkeypatch,
            agents=_epic_follow_agents(
                "epic-follow-multi",
                "multi-waiter",
                state="following",
                epic_ids=("sase-7k", "sase-7m"),
            ),
        )

        async with AcePage(query='"epic-follow"', patches=patches()) as page:
            await wait_for_startup(page)
            await page.press("shift+tab")
            await page.expect_state("tab", "agents")
            await page.expect_state("agent_count", 2)
            await wait_for_svg_contains(page, "sase-7m")
            await wait_for_visual_idle(page)

            assert_page_svg_styled_text_contains(page, "↪ ◐2")
            combined = prompt_header_and_body_text(
                page.app.query_one("#agent-prompt-panel", AgentPromptPanel)
            )
            assert "↪ sase-7k" in combined
            assert "↪ sase-7m" in combined
            ace_png_visual.assert_page_png(
                page,
                "agents_waiting_epic_follow_multi_120x40",
                title="ACE agents epic-follow multi-epic row and lane",
            )
    finally:
        _clear_wait_bead_status_cache()


async def test_agents_waiting_epic_follow_blocked_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_epic_follow_cache()
    try:
        patch_startup_loaders(
            monkeypatch,
            agents=_epic_follow_agents(
                "epic-follow-blocked",
                "blocked-waiter",
                state="blocked",
                reason="launch_ended_without_epic",
            ),
        )

        async with AcePage(query='"epic-follow"', patches=patches()) as page:
            await wait_for_startup(page)
            await page.press("shift+tab")
            await page.expect_state("tab", "agents")
            await page.expect_state("agent_count", 2)
            await wait_for_svg_contains(page, "blocked-waiter")
            await wait_for_visual_idle(page)

            assert_page_svg_styled_text_contains(page, "↪ !")
            combined = prompt_header_and_body_text(
                page.app.query_one("#agent-prompt-panel", AgentPromptPanel)
            )
            assert "ended without an epic" in combined
            assert "resume:" in combined
            ace_png_visual.assert_page_png(
                page,
                "agents_waiting_epic_follow_blocked_120x40",
                title="ACE agents epic-follow blocked row and lane",
            )
    finally:
        _clear_wait_bead_status_cache()
