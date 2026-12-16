"""ACE PNG snapshots for writing and launching one prompt many ways.

Covers the two accept keys of the project and model menus (the marks on picked
rows and the key hints in the border), then what the result will start: the
submit chooser and the composer's bottom border. Menus open from typed text, so
the marks and hints are the real planners' answers. Goldens live in
``tests/ace/tui/visual/snapshots/png/``.
"""

from __future__ import annotations

import asyncio

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui.launch_count import count_launch
from sase.ace.tui.modals.prompt_submit_choice_modal import PromptSubmitChoiceModal
from sase.macro.model_completion import ModelCompletionEntry
from sase.macro.vcs_project_completion import VcsProjectEntry
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    patches,
    patch_startup_loaders,
    wait_for_startup,
    wait_for_state,
    wait_for_svg_contains,
    wait_for_visual_idle,
)
from tests.ace.tui.visual._ace_prompt_png_snapshot_helpers import mount_prompt_bar
from tests.ace.tui.visual._ace_prompt_png_snapshot_project_tag_fixtures import (
    visual_project_tag_catalog,
)
from tests.ace.tui.visual.png_diff import AcePngSnapshotFixture

pytestmark = pytest.mark.visual

_TWO_AGENTS = "+bob-cli +sase Audit the README"
_FOUR_AGENTS = "%m:%{opus | sonnet} +bob-cli +sase Audit the README"

themes = pytest.mark.parametrize("theme", ["dark", "light"])


def _project(
    name: str, accent_index: int | None, *, current: bool = False
) -> VcsProjectEntry:
    return VcsProjectEntry(
        name=name,
        vcs_prefix="gh",
        display_tag=f"#gh:{name}",
        provider_display="GitHub",
        key=name,
        tag=f"+{name}",
        accent_index=accent_index,
        current=current,
    )


# Rows share their accents with the tags in the prompt.
_ACCENTS = {
    target.name: target.accent_index for target in visual_project_tag_catalog().targets
}
_PROJECTS = [
    _project("sase", _ACCENTS["sase"], current=True),
    _project("bob-cli", _ACCENTS["bob-cli"]),
    _project("sase-nvim", 2),
]

_MODELS = tuple(
    ModelCompletionEntry(
        value=value,
        display=value,
        description=f"{provider} ({value})",
        kind="model",
        provider=provider.lower(),
        provider_display=provider,
    )
    for value, provider in (
        ("opus", "Claude"),
        ("sonnet", "Claude"),
        ("haiku", "Claude"),
        ("gpt-6.2-sol", "Codex"),
    )
)


@pytest.fixture(autouse=True)
def _fixed_catalogs(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_startup_loaders(monkeypatch)
    monkeypatch.setattr(
        "sase.ace.tui.widgets.vcs_project_completion."
        "build_vcs_project_completion_entries",
        lambda: list(_PROJECTS),
    )


async def _settle(page: AcePage, theme: str) -> None:
    page.app.theme = f"textual-{theme}"
    page.app.model_completion_catalog = lambda: (_MODELS, True)  # type: ignore[attr-defined]
    await wait_for_startup(page)
    await page.press(page.artifacts_digit("patches"))
    await page.expect_state("artifacts_subtab", "patches")
    await page.expect_state("tab", "patches")


@themes
@pytest.mark.parametrize(
    ("name", "prompt", "title"),
    [
        (
            "project_one_target",
            "+sase Audit the README +",
            "+ menu with one project to replace or join",
        ),
        (
            "project_cluster",
            "+bob-cli +sase Audit the README +",
            "+ menu with two projects already picked",
        ),
        (
            "model_wrapped",
            "%m:%{opus | haiku} Audit the README ==",
            "== menu with two models already picked",
        ),
    ],
)
async def test_accept_keys_and_picked_rows_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    name: str,
    prompt: str,
    title: str,
    theme: str,
) -> None:
    async with AcePage(query='"visual"', patches=patches()) as page:
        await _settle(page, theme)
        bar = await mount_prompt_bar(page, prompt)
        text_area = bar.active_text_area()
        text_area.cursor_location = (0, len(prompt))
        await page.press("ctrl+t")
        # The second row can join the first, so both keys apply to it.
        await page.press("ctrl+n")
        await wait_for_state(
            page,
            lambda: bar._completion_visible and text_area._file_completion_index == 1,
            description=f"{name} menu with its second row highlighted",
        )
        await wait_for_svg_contains(page, "[Alt+F]")
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            f"prompt_accept_keys_{name}_{theme}_120x40",
            title=f"ACE prompt input — {title}, {theme} theme",
        )


@themes
@pytest.mark.parametrize(
    ("agents", "prompt"), [(2, _TWO_AGENTS), (4, _FOUR_AGENTS)], ids=["two", "four"]
)
async def test_submit_chooser_agent_count_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    agents: int,
    prompt: str,
    theme: str,
) -> None:
    async with AcePage(query='"visual"', patches=patches()) as page:
        await _settle(page, theme)
        await mount_prompt_bar(page, prompt)
        # Count first, so the chooser opens with its answer.
        await asyncio.to_thread(count_launch, prompt)
        page.app.push_screen(
            PromptSubmitChoiceModal(prompt_count=1, pane_count=1, launch_prompt=prompt)
        )
        await page.expect_modal("PromptSubmitChoiceModal")
        await wait_for_svg_contains(page, f"Launch {agents} agents")
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            f"prompt_submit_choice_{agents}_agents_{theme}_120x40",
            title=f"ACE submit chooser — {agents} agents, {theme} theme",
        )


@themes
@pytest.mark.parametrize("size", [(120, 40), (60, 24)], ids=["wide", "narrow"])
async def test_composer_border_agent_count_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    size: tuple[int, int],
    theme: str,
) -> None:
    async with AcePage(query='"visual"', patches=patches(), size=size) as page:
        await _settle(page, theme)
        bar = await mount_prompt_bar(page, _TWO_AGENTS)
        await asyncio.to_thread(count_launch, _TWO_AGENTS)
        bar._request_launch_count()
        await wait_for_svg_contains(page, "2 agents")
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            f"prompt_agent_count_border_{theme}_{size[0]}x{size[1]}",
            title=f"ACE composer border — 2 agents, {theme} theme",
        )
