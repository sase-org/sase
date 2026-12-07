"""ACE PNG coverage for agent-metadata macro syntax highlighting."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui import AceApp
from sase.ace.tui.models.agent import Agent, AgentType
from sase.core.agent_scan_wire_markers_wait_identity import BareWaitWire
from sase.ace.tui.widgets.macro_arg_assist import MacroAssistEntry
from sase.legacy_xprompt_names import LEGACY_RAW_XPROMPT_FILENAME
from tests.ace.tui.visual._ace_agents_png_snapshot_helpers import (
    assert_page_svg_contains,
)
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    patches,
    patch_startup_loaders,
    wait_for_startup,
    wait_for_svg_contains,
    wait_for_visual_idle,
)
from tests.ace.tui.visual._ace_prompt_png_snapshot_glossary_fixtures import (
    patch_visual_glossary_catalog,
)
from tests.ace.tui.visual._ace_prompt_png_snapshot_project_tag_fixtures import (
    patch_visual_project_tag_catalog,
)
from tests.ace.tui.visual._ace_prompt_png_snapshot_repo_mention_fixtures import (
    patch_visual_repo_mention_catalog,
)
from tests.ace.tui.visual.png_diff import AcePngSnapshotFixture

pytestmark = pytest.mark.visual

_SKILL_ENTRY = MacroAssistEntry(
    name="skill/sase_plan",
    skill_name="sase_plan",
    insertion="#skill/sase_plan",
    reference_prefix="#",
    kind="macro",
    input_signature=None,
    inputs=(),
    content_preview=None,
    description="Create an implementation plan",
    is_skill=True,
)


def _macro_highlight_agent(artifacts_dir: Path) -> Agent:
    artifacts_dir.mkdir()
    (artifacts_dir / LEGACY_RAW_XPROMPT_FILENAME).write_text(
        "#git:sase %auto #pr:my_change %m:opus Ask Agent Clan; run `checks`\n"
        '#work(@plans:"quoted payload.md"#L12) @bead:sase-9z '
        "@agent:visual.macro-highlight @commit:sase@abcdef1\n"
        "---\n%{fast=@plans:202608/design.md | safe=@plans:202608/other.md} "
        "/sase_plan inspect sase-core",
        encoding="utf-8",
    )
    (artifacts_dir / "01_prompt.md").write_text(
        "Ask the Agent Clan to inspect sase-core before the Patch handoff.\n"
        "Keep `sase-core` as inline code.\n",
        encoding="utf-8",
    )
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-macro-highlight",
        project_file="/workspace/sase/visual_project.sase",
        status="RUNNING",
        start_time=datetime(2026, 7, 16, 15, 30, 0),
        raw_suffix="20260716153000",
        agent_name="visual.macro-highlight",
        artifacts_dir=str(artifacts_dir),
    )


@pytest.mark.parametrize(
    ("theme", "snapshot_name", "title"),
    [
        (
            "textual-dark",
            "agents_macro_panel_highlighting_160x50",
            "ACE agents macro panel highlighting",
        ),
        (
            "textual-light",
            "agents_macro_panel_highlighting_light_160x50",
            "ACE agents macro panel highlighting, light theme",
        ),
    ],
)
async def test_agents_macro_panel_highlighting_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    theme: str,
    snapshot_name: str,
    title: str,
) -> None:
    agent = _macro_highlight_agent(tmp_path / "macro-highlight-artifacts")
    patch_startup_loaders(monkeypatch, agents=[agent])
    patch_visual_glossary_catalog(monkeypatch)
    patch_visual_repo_mention_catalog(monkeypatch)

    def _entries(
        _app: AceApp,
        _project: str | None,
        *,
        schedule: bool = True,
    ) -> list[MacroAssistEntry]:
        del schedule
        return [_SKILL_ENTRY]

    monkeypatch.setattr(AceApp, "get_prompt_catalog_assist_entries", _entries)

    # The expanded header is capped at half the detail column; 160x50 keeps
    # the whole highlighted RAW PROMPT visible without scrolling the header.
    async with AcePage(query='"visual"', patches=patches(), size=(160, 50)) as page:
        page.app.theme = theme
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 1)
        # `d` is a no-op until the header panel shows an identity.
        await wait_for_svg_contains(page, "\u25be")
        await page.press("d")
        await wait_for_svg_contains(page, "RAW PROMPT")
        await wait_for_svg_contains(page, "sase_plan")
        await wait_for_svg_contains(page, "Clan")
        await wait_for_svg_contains(page, "sase-core")
        await wait_for_visual_idle(page)

        for token in (
            "#git",
            ":sase",
            "%auto",
            "#pr",
            ":my_change",
            "%m",
            ":opus",
            "plans",
            "bead",
            "agent",
            "---",
            "quoted",
            "payload.md",
            "commit",
            "sase_plan",
            "Agent Clan",
            "sase-core",
        ):
            assert_page_svg_contains(page, token)
        ace_png_visual.assert_page_png(
            page,
            snapshot_name,
            title=title,
        )


def _bare_wait_inlay_agent(artifacts_dir: Path) -> Agent:
    artifacts_dir.mkdir()
    (artifacts_dir / LEGACY_RAW_XPROMPT_FILENAME).write_text(
        "%w\nInspect the resolved target.\n",
        encoding="utf-8",
    )
    (artifacts_dir / "01_prompt.md").write_text(
        "Inspect the resolved target.\n",
        encoding="utf-8",
    )
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-bare-wait-inlay",
        project_file="/workspace/sase/visual_project.sase",
        status="RUNNING",
        start_time=datetime(2026, 7, 16, 15, 30, 0),
        raw_suffix="20260716153000",
        agent_name="visual.bare-wait-inlay",
        artifacts_dir=str(artifacts_dir),
        waiting_for=["visual.target"],
        bare_wait=BareWaitWire(rule="latest_named", name="visual.target"),
    )


async def test_agents_bare_wait_prompt_inlay_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    agent = _bare_wait_inlay_agent(tmp_path / "bare-wait-inlay-artifacts")
    patch_startup_loaders(monkeypatch, agents=[agent])

    async with AcePage(query='"visual"', patches=patches(), size=(200, 40)) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 1)
        await page.press("d")
        await wait_for_svg_contains(page, "RAW PROMPT")
        await wait_for_svg_contains(page, "visual.target")
        await wait_for_visual_idle(page)
        assert_page_svg_contains(page, "%w")
        assert_page_svg_contains(page, "visual.target")
        ace_png_visual.assert_page_png(
            page,
            "agents_waiting_bare_prompt_inlay_200x40",
            title="ACE agents bare wait target prompt inlay",
        )


def _macro_tag_highlight_agent(artifacts_dir: Path) -> Agent:
    artifacts_dir.mkdir()
    (artifacts_dir / LEGACY_RAW_XPROMPT_FILENAME).write_text(
        "+sase %auto #pr:my_change Ask Agent Clan; run `checks`\n"
        "+home summarize the fresh-machine bootstrap\n"
        "---\n"
        "+no-such-project stays a warning use /sase_plan inspect sase-core",
        encoding="utf-8",
    )
    (artifacts_dir / "01_prompt.md").write_text(
        "Ask the Agent Clan to inspect sase-core before the Patch handoff.\n",
        encoding="utf-8",
    )
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-macro-tag-highlight",
        project_file="/workspace/sase/visual_project.sase",
        status="RUNNING",
        start_time=datetime(2026, 7, 16, 15, 30, 0),
        raw_suffix="20260716153000",
        agent_name="visual.macro-tag-highlight",
        artifacts_dir=str(artifacts_dir),
    )


@pytest.mark.parametrize(
    ("theme", "snapshot_name", "title"),
    [
        (
            "textual-dark",
            "agents_macro_panel_tag_highlighting_160x50",
            "ACE agents macro panel tag highlighting",
        ),
        (
            "textual-light",
            "agents_macro_panel_tag_highlighting_light_160x50",
            "ACE agents macro panel tag highlighting, light theme",
        ),
    ],
)
async def test_agents_macro_panel_tag_highlighting_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    theme: str,
    snapshot_name: str,
    title: str,
) -> None:
    agent = _macro_tag_highlight_agent(tmp_path / "macro-tag-artifacts")
    patch_startup_loaders(monkeypatch, agents=[agent])
    patch_visual_glossary_catalog(monkeypatch)
    patch_visual_repo_mention_catalog(monkeypatch)
    patch_visual_project_tag_catalog(monkeypatch)

    def _entries(
        _app: AceApp,
        _project: str | None,
        *,
        schedule: bool = True,
    ) -> list[MacroAssistEntry]:
        del schedule
        return [_SKILL_ENTRY]

    monkeypatch.setattr(AceApp, "get_prompt_catalog_assist_entries", _entries)

    # The expanded header is capped at half the detail column; 160x50 keeps
    # the whole highlighted RAW PROMPT visible without scrolling the header.
    async with AcePage(query='"visual"', patches=patches(), size=(160, 50)) as page:
        page.app.theme = theme
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 1)
        # `d` is a no-op until the header panel shows an identity.
        await wait_for_svg_contains(page, "\u25be")
        await page.press("d")
        await wait_for_svg_contains(page, "RAW PROMPT")
        await wait_for_svg_contains(page, "sase_plan")
        await wait_for_svg_contains(page, "Clan")
        await wait_for_svg_contains(page, "sase-core")
        await wait_for_svg_contains(page, "sase")
        await wait_for_visual_idle(page)

        for token in (
            "sase",
            "home",
            "no-such-project",
            "%auto",
            "#pr",
            "AGENT RAW PROMPT",
            "Agent Clan",
            "sase-core",
            "sase_plan",
        ):
            assert_page_svg_contains(page, token)
        ace_png_visual.assert_page_png(
            page,
            snapshot_name,
            title=title,
        )
