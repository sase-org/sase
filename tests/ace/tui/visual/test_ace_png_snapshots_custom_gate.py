"""PNG snapshots for branch-driven ACE custom gate modals."""

from __future__ import annotations

from dataclasses import replace

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui.modals.custom_gate_modal import (
    CustomGateModal,
    CustomGateModalData,
)
from sase.ace.tui.modals.gate_action_controls import GateActionsData
from sase.ace.tui.modals.gate_branch_controls import GateBranchData
from sase.notification_gates.model_operations import GateOperation
from sase.notification_gates.models import GateGroup, GateOption
from tests.ace.tui._gate_copy_helpers import (
    MAC_GATE_SNIPPETS,
    RELEASE_PROSE_NOTES,
    RELEASE_STRUCTURED_NOTES,
    mac_gate_data,
    release_gate_data,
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


def _option(
    option_id: str,
    label: str,
    *,
    icon: str,
    feedback: str = "disabled",
    selected: bool = True,
) -> GateOption:
    return GateOption.from_mapping(
        {
            "id": option_id,
            "label": label,
            "icon": icon,
            "feedback": feedback,
            "default_selected": selected,
            "command": {"argv": [f"commands/{option_id}"]},
        },
        0,
        default_feedback="optional",
    )


def _option_with_inputs(option_id: str, label: str, *, icon: str) -> GateOption:
    return GateOption.from_mapping(
        {
            "id": option_id,
            "label": label,
            "icon": icon,
            "default_selected": True,
            "command": {"argv": [f"commands/{option_id}"]},
            "inputs": [
                {
                    "id": "target_env",
                    "label": "Target environment",
                    "type": "line",
                    "required": True,
                },
                {
                    "id": "mode",
                    "label": "Mode",
                    "type": "enum",
                    "choices": ["fast", "thorough"],
                },
                {
                    "id": "token",
                    "label": "Access token",
                    "type": "line",
                    "secret": True,
                },
            ],
        },
        0,
        default_feedback="optional",
    )


_NO_ACTIONS = GateActionsData()


def _actions(*, draft: bool = False) -> GateActionsData:
    operations = (
        GateOperation.from_mapping(
            {
                "id": "edit_manifest",
                "kind": "edit_file",
                "target": "release-preview.md",
                "edit_target": "origin",
                "label": "Edit manifest",
                "icon": "\u270f\ufe0f",
                "key": "e",
                "description": "Accepted only when the manifest validates.",
            },
            0,
        ),
        GateOperation.from_mapping(
            {
                "id": "show_diff",
                "kind": "run_command",
                "command": {"argv": ["commands/show_diff"]},
                "label": "Show diff",
                "icon": "\U0001f50d",
                "key": "x",
                "display": "markdown",
            },
            1,
        ),
    )
    if not draft:
        return GateActionsData(operations=operations)
    return GateActionsData(
        operations=operations,
        draft_operation_id="edit_manifest",
        draft_path="~/.sase/plans/202608/release.md",
    )


def _data(
    *,
    options: tuple[GateOption, ...],
    branches: tuple[tuple[str, ...], ...],
    groups: tuple[GateGroup, ...] = (),
    preview: bool = True,
    frontmatter: bool = False,
    actions: GateActionsData = _NO_ACTIONS,
    password_warning: bool = False,
    notes: tuple[str, ...] | None = None,
) -> CustomGateModalData:
    preview_text = (
        "# Production deployment\n\n"
        "- Version: `0.10.2`\n"
        "- Region: `us-east-1`\n"
        "- Health checks: passing\n"
    )
    if frontmatter:
        preview_text = (
            "---\n"
            "owner: release-guardian\n"
            "environment: production\n"
            "goal: >\n"
            "  Verify the signed build is healthy before deployment.\n"
            "---\n\n"
            f"{preview_text}"
        )
    return CustomGateModalData(
        request_id="deploy-production-42",
        title="Custom Gate",
        sender="release-guardian",
        icon="🛡️",
        notes=(
            notes
            if notes is not None
            else (
                "The release agent is ready to deploy the signed build.",
                "Choose one resolution branch.",
            )
        ),
        attachments=("release-preview.md", "deployment-manifest.json"),
        preview_name="release-preview.md" if preview else None,
        preview_text=preview_text if preview else None,
        gate=GateBranchData(
            query="visual query",
            options=options,
            groups=groups,
            branches=branches,
            primary_branch=branches[0],
        ),
        gate_title="Approve production deployment",
        actions=actions,
        password_warning=password_warning,
    )


async def _snapshot_modal(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
    *,
    data: CustomGateModalData,
    snapshot_name: str,
    title: str,
    size: tuple[int, int] = (120, 40),
    theme: str | None = None,
) -> None:
    patch_startup_loaders(monkeypatch, agents=[])
    async with AcePage(
        query='"visual"',
        size=size,
        patches=patches(),
    ) as page:
        if theme is not None:
            page.app.theme = theme
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        page.app.push_screen(CustomGateModal(data))
        await page.expect_modal("CustomGateModal")
        await wait_for_visual_idle(page)
        ace_png_visual.assert_page_png(page, snapshot_name, title=title)


async def test_custom_gate_choices_only_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = (
        _option("approve", "Approve deployment", icon="✅"),
        _option("cancel", "Cancel release", icon="🛑"),
    )
    await _snapshot_modal(
        ace_png_visual,
        monkeypatch,
        data=_data(options=options, branches=(("approve",), ("cancel",))),
        snapshot_name="custom_gate_choices_only_120x40",
        title="ACE custom gate singleton branches",
    )


async def test_custom_gate_group_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = (
        _option("deploy", "Deploy signed build", icon="🚀", feedback="optional"),
        _option("announce", "Post release announcement", icon="📣"),
        _option("cancel", "Cancel release", icon="🛑"),
    )
    group = GateGroup(
        ("deploy", "announce"),
        "Deploy signed build",
        "🚀",
    )
    await _snapshot_modal(
        ace_png_visual,
        monkeypatch,
        data=_data(
            options=options,
            branches=(("deploy", "announce"), ("cancel",)),
            groups=(group,),
        ),
        snapshot_name="custom_gate_extras_120x40",
        title="ACE custom gate AND group",
    )


async def test_custom_gate_required_feedback_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = (
        _option("override", "Override warning", icon="⚠️", feedback="required"),
        _option("cancel", "Cancel release", icon="🛑"),
    )
    await _snapshot_modal(
        ace_png_visual,
        monkeypatch,
        data=_data(options=options, branches=(("override",), ("cancel",))),
        snapshot_name="custom_gate_required_feedback_120x40",
        title="ACE custom gate required feedback",
    )


async def test_custom_gate_no_preview_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = (
        _option("approve", "Approve deployment", icon="✅"),
        _option("cancel", "Cancel release", icon="🛑"),
    )
    await _snapshot_modal(
        ace_png_visual,
        monkeypatch,
        data=_data(
            options=options,
            branches=(("approve",), ("cancel",)),
            preview=False,
        ),
        snapshot_name="custom_gate_no_preview_120x40",
        title="ACE compact custom gate without preview",
    )


async def test_custom_gate_no_preview_long_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = (
        _option("approve", "Approve deployment", icon="✅"),
        _option("cancel", "Cancel release", icon="🛑"),
    )
    notes = tuple(
        f"Context {index}: "
        + "The signed deployment is ready for review and every release check passed. "
        * 15
        for index in range(1, 8)
    ) + ("Shell command: " + "./scripts/verify-release --check " * 18,)
    await _snapshot_modal(
        ace_png_visual,
        monkeypatch,
        data=_data(
            options=options,
            branches=(("approve",), ("cancel",)),
            preview=False,
            notes=notes,
        ),
        snapshot_name="custom_gate_no_preview_long_200x56",
        title="ACE wide compact custom gate with long context",
        size=(200, 56),
    )


async def test_custom_gate_frontmatter_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = (
        _option("approve", "Approve deployment", icon="✅"),
        _option("cancel", "Cancel release", icon="🛑"),
    )
    await _snapshot_modal(
        ace_png_visual,
        monkeypatch,
        data=_data(
            options=options,
            branches=(("approve",), ("cancel",)),
            frontmatter=True,
        ),
        snapshot_name="custom_gate_frontmatter_120x40",
        title="ACE custom gate frontmatter highlighting",
    )


async def test_custom_gate_actions_section_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = (
        _option("approve", "Approve deployment", icon="✅"),
        _option("cancel", "Cancel release", icon="🛑"),
    )
    await _snapshot_modal(
        ace_png_visual,
        monkeypatch,
        data=_data(
            options=options,
            branches=(("approve",), ("cancel",)),
            actions=_actions(),
        ),
        snapshot_name="custom_gate_actions_120x40",
        title="ACE custom gate Actions section",
    )


async def test_custom_gate_inputs_section_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = (
        _option_with_inputs("deploy", "Deploy signed build", icon="🚀"),
        _option("cancel", "Cancel release", icon="🛑"),
    )
    # Two-pane layout: the left Decision column shows option badges and no
    # inline Inputs section. The panel itself is snapshotted separately.
    data = CustomGateModalData(
        request_id="deploy-production-42",
        title="Custom Gate",
        sender="release-guardian",
        icon="🛡️",
        notes=("Choose one resolution branch.",),
        attachments=(),
        preview_name="release-preview.md",
        preview_text="# Production deployment\n\nVersion: `0.10.2`\n",
        gate=GateBranchData(
            query="visual query",
            options=options,
            groups=(),
            branches=(("deploy",), ("cancel",)),
            primary_branch=("deploy",),
        ),
        gate_title="Approve production deployment",
    )
    await _snapshot_modal(
        ace_png_visual,
        monkeypatch,
        data=data,
        snapshot_name="custom_gate_inputs_120x45",
        title="ACE custom gate option input badges",
        size=(120, 45),
    )


async def test_custom_gate_draft_banner_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = (
        _option("approve", "Approve deployment", icon="✅"),
        _option("cancel", "Cancel release", icon="🛑"),
    )
    await _snapshot_modal(
        ace_png_visual,
        monkeypatch,
        data=_data(
            options=options,
            branches=(("approve",), ("cancel",)),
            actions=_actions(draft=True),
        ),
        snapshot_name="custom_gate_draft_banner_120x40",
        title="ACE custom gate unaccepted draft banner",
    )


async def test_custom_gate_password_warning_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    options = (
        _option("continue", "Continue without credentials", icon="!"),
        _option("cancel", "Cancel request", icon="x"),
    )
    await _snapshot_modal(
        ace_png_visual,
        monkeypatch,
        data=_data(
            options=options,
            branches=(("continue",), ("cancel",)),
            password_warning=True,
            preview=False,
        ),
        snapshot_name="custom_gate_password_warning_120x40",
        title="ACE custom gate system password warning",
    )


async def _snapshot_copy_panel(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
    *,
    data: CustomGateModalData,
    snapshot_name: str,
    title: str,
) -> None:
    patch_startup_loaders(monkeypatch, agents=[])
    async with AcePage(
        query='"visual"',
        size=(120, 40),
        patches=patches(),
    ) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        page.app.push_screen(CustomGateModal(data))
        await page.expect_modal("CustomGateModal")
        await wait_for_visual_idle(page)
        await page.press("y")
        await page.expect_modal("GateCopyModal")
        await wait_for_svg_contains(page, "Copy from gate")
        await wait_for_visual_idle(page)
        ace_png_visual.assert_page_png(page, snapshot_name, title=title)


async def test_custom_gate_copy_panel_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _snapshot_copy_panel(
        ace_png_visual,
        monkeypatch,
        data=replace(
            mac_gate_data(preview_name="memory.log", preview_text="log\n"),
            preview_copy_blocked="Only the first 128 KiB of this file is shown",
        ),
        snapshot_name="custom_gate_copy_panel_120x40",
        title="ACE gate copy panel — five found values, cut preview",
    )


async def test_custom_gate_copy_snippets_panel_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _snapshot_copy_panel(
        ace_png_visual,
        monkeypatch,
        data=replace(mac_gate_data(MAC_GATE_SNIPPETS), copy_unavailable=1),
        snapshot_name="custom_gate_copy_snippets_panel_120x40",
        title="ACE gate copy panel — declared snippets, one malformed, found values",
    )


async def test_custom_gate_copy_cue_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _snapshot_modal(
        ace_png_visual,
        monkeypatch,
        data=mac_gate_data(),
        snapshot_name="custom_gate_copy_cue_120x40",
        title="ACE compact custom gate with copy cue and inline code",
    )


@pytest.mark.parametrize(
    ("shade", "theme"), [("dark", None), ("light", "textual-light")]
)
async def test_custom_gate_release_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
    shade: str,
    theme: str | None,
) -> None:
    await _snapshot_modal(
        ace_png_visual,
        monkeypatch,
        data=release_gate_data(RELEASE_PROSE_NOTES),
        snapshot_name=f"custom_gate_release_{shade}_200x60",
        title=f"ACE release gate with six prose notes and two snippets ({shade})",
        size=(200, 60),
        theme=theme,
    )


async def test_custom_gate_release_rail_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _snapshot_modal(
        ace_png_visual,
        monkeypatch,
        data=release_gate_data(
            RELEASE_STRUCTURED_NOTES,
            preview_name="release.md",
            preview_text="# sase 0.20.0\n\n- Wheel: verified\n- Sdist: verified\n",
        ),
        snapshot_name="custom_gate_release_rail_120x40",
        title="ACE release gate beside a preview, with stacked facts",
    )
