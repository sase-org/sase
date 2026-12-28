"""Confirmations, persistence and shared routing for Launch Control's P card."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from textual.widgets import OptionList, Static

from sase.ace.tui.modals.models_panel_pacing import _PacingCard, _PacingEditPreviewModal
from sase.ace.tui.modals.models_panel_pacing_state import apply_hand_over
from sase.ace.tui.modals.models_panel_provider_state import (
    load_provider_routing_snapshot,
)
from sase.config import ConfigLayer
from sase.llm_provider.provider_disable import (
    clear_matching_provider_disable,
    disable_provider,
    get_active_provider_disables,
)
from sase.llm_provider.provider_priority import get_active_provider_priority
from sase.llm_provider.temporary_override import get_active_alias_overrides
from sase.llm_provider.temporary_override_state import remove_matching_alias_overrides
from sase.llm_provider.usage import pacing
from tests._models_panel_helpers import (
    ModelsPanelTestApp,
    highlight_row,
    open_models_panel,
    wait_for,
    wait_for_snapshot_idle,
)
from tests._models_panel_pacing_helpers import add_override, setup_pacing
from tests.llm_provider._provider_config_helpers import mock_provider_config
from tests.llm_provider._usage_pacing_helpers import NOW


async def test_pacing_uses_one_projection_without_reading_on_navigation(
    monkeypatch, tmp_path
):
    setup_pacing(monkeypatch, tmp_path)
    async with ModelsPanelTestApp().run_test() as pilot:
        panel = await open_models_panel(pilot, row_id="medium")
        options = panel.query_one(OptionList)
        assert (
            "P[/green]=Pacing"
            in panel.query_one("#models-panel-footer", Static).content
        )
        assert "paced · first choice" in options.get_option("xlarge").prompt.plain
        assert "paced · own model" in options.get_option("xsmall").prompt.plain
        assert "paced · stepped up" in options.get_option("medium").prompt.plain
        assert all("pacing:" not in key for key in panel._row_by_id)
        snapshot = panel._provider_snapshot
        assert (
            snapshot.routing_context.usage_pacing["providers"][0]
            is snapshot.pacing.providers[0]
        )
        monkeypatch.setattr(
            pacing,
            "load_provider_usage",
            lambda **kw: pytest.fail("read on navigation"),
        )
        highlight_row(panel, "small")
        await pilot.press("j")
        strip = panel.query_one("#models-panel-description", Static).content.plain
        assert "codex has 7 points to spare" in strip
        assert "Next in line: AGY(gemini-4-neon-xhigh)" in strip
        assert "decided when the agent starts" in strip


async def test_confirm_hand_over_from_card_and_blocked_line(monkeypatch, tmp_path):
    setup_pacing(monkeypatch, tmp_path, "blocked")
    add_override("xxlarge")
    disable_provider("grok", None, mode="hard", source="ace")
    disable_provider("muse", None, mode="soft", source="usage_limit")
    disable_provider("agy", None, mode="soft", source="scheduler")
    async with ModelsPanelTestApp().run_test() as pilot:
        panel = await open_models_panel(pilot, row_id="medium")
        highlight_row(panel, "medium")
        assert (
            "override · pacing waits"
            in panel.query_one(OptionList).get_option("medium").prompt.plain
        )
        assert not any(view.pacing for view in panel._views)
        await pilot.press("P")
        assert isinstance(pilot.app.screen, _PacingCard)
        body = pilot.app.screen.query_one("#pacing-body", Static).content.plain
        assert "claude  ›  codex  ›  agy  ›  grok = muse" in body
        assert "5% of each weekly allowance" in body
        await pilot.press("O")
        preview = pilot.app.screen.query_one("#pacing-body", Static).content.plain
        assert "default model  →  codex/o3" in preview
        assert "@medium  →  codex/o3" in preview
        assert "claude soft disable" in preview and "codex provider priority" in preview
        assert (
            "xxlarge" not in preview and "muse" not in preview and "grok" not in preview
        )
        await pilot.press("escape")
        assert pilot.app.screen is panel
        assert get_active_provider_priority() is not None
        assert "claude" in get_active_provider_disables()
        assert set(get_active_alias_overrides()) == {
            "medium",
            "xxlarge",
            "setting:default_model",
        }
        await pilot.press("O")
        assert (
            pilot.app.screen.query_one("#pacing-body", Static).content.plain == preview
        )
        await pilot.press("y")
        await wait_for(pilot, lambda: pilot.app.screen is panel)
        await wait_for_snapshot_idle(pilot, panel)
        assert panel._highlighted_row_id() == "medium"
        assert set(get_active_alias_overrides()) == {"xxlarge"}
        assert set(get_active_provider_disables()) == {"grok", "muse", "agy"}
        assert get_active_provider_priority() is None
        assert panel._result().provider_routing_changed
        assert not panel._provider_snapshot.pacing.hand_over.available
        assert (
            "paced · stepped up"
            in panel.query_one(OptionList).get_option("medium").prompt.plain
        )


def test_hand_over_skips_pins_paused_overrides_and_custom_aliases(
    monkeypatch, tmp_path
):
    setup_pacing(monkeypatch, tmp_path)
    mock_provider_config(
        monkeypatch,
        {
            "pacing": {"enabled": True},
            "model_aliases": {
                "builtin": {"small": "codex/pin"},
                "custom": {"via": {"model": "@medium"}, "xxlarge": {"model": "@large"}},
            },
            "default_model": "@via",
            "epic_lander_model": "codex/pin",
            "big_epic_lander_model": "@small",
        },
    )
    for name in (
        "small",
        "xxlarge",
        "setting:default_model",
        "setting:epic_lander_model",
        "setting:big_epic_lander_model",
    ):
        add_override(name)
    add_override("large", "claude")
    disable_provider("claude", None, source="ace")
    hand_over = load_provider_routing_snapshot(NOW).pacing.hand_over
    assert hand_over.labels() == ["default model"]


def test_hand_over_does_not_remove_changed_choices(monkeypatch, tmp_path):
    setup_pacing(monkeypatch, tmp_path, "blocked")
    expected = load_provider_routing_snapshot(NOW).pacing.hand_over
    add_override("medium", model="replacement")
    with pytest.raises(ValueError, match="Routing changed"):
        apply_hand_over(expected)
    assert not remove_matching_alias_overrides(dict(expected.overrides))
    assert get_active_alias_overrides()["medium"].model == "replacement"
    assert "setting:default_model" in get_active_alias_overrides()
    assert get_active_provider_priority() is not None
    disable_provider("claude", None, source="usage_limit", mode="hard", now=NOW + 1)
    replaced = get_active_provider_disables()["claude"]
    assert replaced.mode == "hard" and replaced.source == "usage_limit"
    assert not clear_matching_provider_disable(expected.disables[0])
    assert get_active_provider_disables()["claude"] == replaced


@pytest.mark.parametrize("enabled", [True, False])
def test_pacing_toggle_uses_user_base_and_preserves_other_settings(tmp_path, enabled):
    user = tmp_path / "sase.yml"
    user.write_text(
        "# keep\nllm_provider:\n  pacing:\n    prefer: [codex]\n    reserve_percent: 8\n"
    )
    layers = [
        ConfigLayer(
            name="user",
            path=str(user),
            exists=True,
            list_strategy="replace",
            data={
                "llm_provider": {"pacing": {"prefer": ["codex"], "reserve_percent": 8}}
            },
        ),
        ConfigLayer(
            name="local",
            path=str(tmp_path / "local.yml"),
            exists=True,
            list_strategy="replace",
            data={},
        ),
    ]
    with patch("sase.config.inventory.load_config_layers", return_value=layers):
        plan = _PacingEditPreviewModal(enabled)._plan_edit()
    assert plan.is_valid
    assert plan.write_plan.layer == "user"
    assert plan.write_plan.key_path == ("llm_provider", "pacing", "enabled")
    assert f"enabled: {str(enabled).lower()}" in plan.new_text
    assert "# keep" in plan.new_text and "prefer: [codex]" in plan.new_text
    assert "reserve_percent: 8" in plan.new_text


async def test_pacing_off_card_previews_and_cancels_without_clearing(
    monkeypatch, tmp_path
):
    setup_pacing(monkeypatch, tmp_path, "off")
    add_override("medium")
    async with ModelsPanelTestApp().run_test() as pilot:
        panel = await open_models_panel(pilot, row_id="medium")
        assert not panel._provider_snapshot.pacing.hand_over.available
        await pilot.press("O")
        assert pilot.app.screen is panel
        await pilot.press("P", "t")
        modal = pilot.app.screen
        assert isinstance(modal, _PacingEditPreviewModal)
        await wait_for(pilot, lambda: not modal._busy)
        assert modal._plan.effective_preview.after is True
        await pilot.press("escape")
        assert "medium" in get_active_alias_overrides()
        assert not panel._result().changed


async def test_pacing_switch_writes_and_reloads_the_isolated_user_config(monkeypatch):
    from sase.config.core import CONFIG_DIR, clear_config_cache

    user = CONFIG_DIR / "sase.yml"
    user.parent.mkdir(parents=True, exist_ok=True)
    user.write_text("llm_provider:\n  pacing:\n    reserve_percent: 9\n")
    clear_config_cache()
    add_override("medium")
    async with ModelsPanelTestApp().run_test() as pilot:
        panel = await open_models_panel(pilot, row_id="medium")
        monkeypatch.setattr(
            panel, "_build_model_setting_commit_offer", lambda *args, **kw: None
        )
        highlight_row(panel, "medium")
        for expected in (True, False):
            await pilot.press("P", "t")
            modal = pilot.app.screen
            assert isinstance(modal, _PacingEditPreviewModal)
            await wait_for(pilot, lambda modal=modal: not modal._busy)
            assert modal._plan.target_path == str(user)
            await pilot.press("y")
            await wait_for(pilot, lambda: pilot.app.screen is panel)
            await wait_for_snapshot_idle(pilot, panel)
            assert panel._highlighted_row_id() == "medium"
            assert panel._provider_snapshot.pacing.enabled is expected
            assert panel._provider_snapshot.pacing.reserve == 9
            assert "medium" in get_active_alias_overrides()
        assert panel._result().changed
