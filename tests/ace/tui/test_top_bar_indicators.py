"""Mounted tests for the labeled top-bar indicator cluster."""

from __future__ import annotations

import pytest

import sase.ace.tui.widgets.alias_overrides_indicator as alias_overrides_indicator
from sase.ace.testing import AcePage
from sase.ace.tui.modals.notification_modal_tags import NotificationTagTab
from sase.ace.tui.tool_runs.top_bar import TopBarToolsModel
from sase.ace.tui.widgets import (
    AliasOverridesIndicator,
    NotificationIndicator,
    ProcIndicator,
    StashedPromptsIndicator,
    ToolsIndicator,
    TopBarIndicators,
    UpdatesAvailableIndicator,
)
from sase.ace.tui.widgets.top_bar import TopBar
from sase.llm_provider import TemporaryLLMOverride
from sase.llm_provider.provider_disable import (
    PROVIDER_DISABLE_WIRE_SCHEMA_VERSION,
    TemporaryProviderDisable,
)
from sase.llm_provider.provider_priority import (
    PROVIDER_PRIORITY_WIRE_SCHEMA_VERSION,
    TemporaryProviderPriority,
    provider_routing_context_from_parts,
)


def _override() -> TemporaryLLMOverride:
    return TemporaryLLMOverride(
        provider="claude",
        model="opus",
        raw_model="claude/opus",
        created_at=100.0,
        expires_at=None,
        source="test",
        effort="max",
    )


def _disable() -> TemporaryProviderDisable:
    return TemporaryProviderDisable(
        version=PROVIDER_DISABLE_WIRE_SCHEMA_VERSION,
        provider="claude",
        created_at=100.0,
        expires_at=None,
        source="test",
    )


def _priority() -> TemporaryProviderPriority:
    return TemporaryProviderPriority(
        version=PROVIDER_PRIORITY_WIRE_SCHEMA_VERSION,
        provider="codex",
        created_at=100.0,
        expires_at=None,
        source="test",
    )


def _tabs() -> list[NotificationTagTab]:
    return [
        NotificationTagTab(tag="hitl", label="Gates", count=5, kind="hitl"),
        NotificationTagTab(tag="beads", label="Beads", count=1, kind="panel"),
    ]


def _cluster_text(page: AcePage) -> str:
    cluster = page.app.query_one("#top-bar-indicators", TopBarIndicators)
    parts = [child.render().plain for child in cluster.children if child.display]
    return "".join(parts)


async def _drive_busy(page: AcePage, monkeypatch: pytest.MonkeyPatch) -> None:
    # The live proc observer overwrites manual counts on its next snapshot.
    # Tests in this module drive the cluster from fixtures, so freeze the
    # indicator against that background update.
    monkeypatch.setattr(page.app, "_update_proc_indicator", lambda: None)
    monkeypatch.setattr(
        alias_overrides_indicator,
        "get_active_alias_overrides",
        lambda: {"medium": _override()},
    )
    context = provider_routing_context_from_parts(
        {"claude": _disable()}, _priority(), captured_at=100.0
    )
    monkeypatch.setattr(
        alias_overrides_indicator,
        "peek_provider_routing_context",
        lambda *a, **k: context,
    )
    page.app.query_one("#tools-indicator", ToolsIndicator).set_model(
        TopBarToolsModel(
            live=2,
            silent=0,
            bare_monitors=1,
            bare_monitor_names=("acme--mon",),
            tooltip="2 live tool runs\nClick to open Admin Center › Tools (all projects)",
        )
    )
    page.app.query_one("#proc-indicator", ProcIndicator).set_model(
        2, "2 TUI background procs\nClick to open the Procs tab"
    )
    page.app.query_one("#updates-indicator", UpdatesAvailableIndicator).set_available(
        3, core=True, agent_cli_count=2
    )
    page.app.query_one("#alias-overrides-indicator", AliasOverridesIndicator).refresh()
    page.app.query_one("#stashed-prompts-indicator", StashedPromptsIndicator).set_count(
        4
    )
    page.app.query_one("#notification-indicator", NotificationIndicator).set_tabs(
        _tabs()
    )
    page.app.refresh(layout=True)
    await page.app.wait_for_refresh()
    await page.pause()


async def test_busy_cluster_renders_all_labels_wide(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with AcePage(size=(220, 40)) as page:
        await _drive_busy(page, monkeypatch)
        text = _cluster_text(page)
        for label in (
            "tools:",
            "bg:",
            "updates:",
            "overrides:",
            "stash:",
            "inbox:",
        ):
            assert label in text
        assert text.count("overrides:") == 1
        assert "priority:" not in text
        assert "disabled:" not in text
        assert "@medium@max" in text
        assert "CODEX ★" in text
        assert "CLAUDE off" in text
        assert "monitors:" not in text
        assert "procs:" not in text
        assert "tools:  ⚒ 2  ⚙ 1 " in text
        assert "bg:  ⚙ 2 " in text
        assert "stash:  ≡ 4 " in text
        assert "prompts:" not in text
        assert " · " in text
        assert "  ·  " not in text
        cluster = page.app.query_one("#top-bar-indicators", TopBarIndicators)
        assert cluster.density == "full"


async def test_stash_chip_renders_crisp_chip_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The full-density stash chip keeps its crisp near-black chip text."""
    async with AcePage(size=(220, 40)) as page:
        await _drive_busy(page, monkeypatch)
        stash = page.app.query_one(
            "#stashed-prompts-indicator", StashedPromptsIndicator
        )
        strip = stash.render_line(0)
        assert any("≡" in segment.text for segment in strip._segments)  # noqa: SLF001
        checked = 0
        for segment in strip._segments:  # noqa: SLF001
            if segment.control is not None or segment.style is None:
                continue
            if "≡" not in segment.text and "4" not in segment.text:
                continue
            style = segment.style
            assert not style.dim, (
                f"stash chip segment {segment.text!r} is dim: {style!r}"
            )
            assert style.color is not None, (
                f"stash chip segment {segment.text!r} has no foreground"
            )
            triplet = style.color.triplet
            foreground = f"#{triplet.red:02X}{triplet.green:02X}{triplet.blue:02X}"
            assert foreground == "#1A1A1A", (
                f"stash chip segment {segment.text!r} is {foreground}, need #1A1A1A"
            )
            checked += 1
        assert checked > 0, "no stash chip segments to check"


async def test_show_hide_show_updates_separators() -> None:
    async with AcePage(size=(220, 40)) as page:
        updates = page.app.query_one("#updates-indicator", UpdatesAvailableIndicator)
        cluster = page.app.query_one("#top-bar-indicators", TopBarIndicators)
        # Initially only the inbox is visible.
        assert "inbox: 0" in _cluster_text(page)
        updates.set_available(3)
        await page.pause()
        assert "updates:" in _cluster_text(page)
        updates.set_available(0)
        await page.pause()
        assert "updates:" not in _cluster_text(page)
        assert updates.region.width == 0
        updates.set_available(2)
        await page.pause()
        assert "updates:" in _cluster_text(page)
        # Hidden separators collapse to zero width.
        for sep in cluster.separators():
            if not sep.display:
                assert sep.region.width == 0


async def test_busy_cluster_compacts_narrow_and_restores_wide(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with AcePage(size=(220, 40)) as page:
        await _drive_busy(page, monkeypatch)
        cluster = page.app.query_one("#top-bar-indicators", TopBarIndicators)
        top_bar = page.app.query_one("#top-bar", TopBar)
        assert cluster.density == "full"
        await page._pilot.resize_terminal(120, 30)  # noqa: SLF001
        await page.pause()
        page.app.refresh(layout=True)
        await page.app.wait_for_refresh()
        await page.pause()
        # The live proc observer can reset manual counts to the real (empty)
        # projection; re-drive them so the narrow frame stays busy.
        page.app.query_one("#proc-indicator", ProcIndicator).set_model(
            2, "2 TUI background procs\nClick to open the Procs tab"
        )
        await page.pause()
        assert cluster.density == "compact"
        narrow_text = _cluster_text(page)
        assert "tools:" not in narrow_text
        assert "bg:" not in narrow_text
        assert "overrides:" not in narrow_text
        assert "priority:" not in narrow_text
        assert "disabled:" not in narrow_text
        assert " · " in narrow_text
        # Icons survive compact density.
        assert "⚙" in narrow_text
        assert "⬆" in narrow_text
        assert "≡" in narrow_text
        assert "★" in narrow_text
        # Cluster stays within the top-bar bounds.
        assert cluster.region.x + cluster.region.width <= (
            top_bar.region.x + top_bar.region.width
        )
        await page._pilot.resize_terminal(220, 40)  # noqa: SLF001
        await page.pause()
        page.app.refresh(layout=True)
        await page.app.wait_for_refresh()
        await page.pause()
        # Re-drive proc counts for the same observer reason as above.
        page.app.query_one("#proc-indicator", ProcIndicator).set_model(
            2, "2 TUI background procs\nClick to open the Procs tab"
        )
        await page.pause()
        assert cluster.density == "full"
        assert "bg:" in _cluster_text(page)
        assert "overrides:" in _cluster_text(page)


async def test_newly_clickable_groups_run_home_actions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with AcePage() as page:
        calls: list[str] = []

        async def _record(name: str) -> None:
            calls.append(name)

        monkeypatch.setattr(page.app, "run_action", _record)
        page.app.query_one("#tools-indicator", ToolsIndicator).set_model(
            TopBarToolsModel(live=1, tooltip="1 live tool run")
        )
        page.app.query_one("#proc-indicator", ProcIndicator).set_model(1, "one")
        page.app.query_one(
            "#stashed-prompts-indicator", StashedPromptsIndicator
        ).set_count(1)
        await page.pause()
        await page.app.query_one("#tools-indicator", ToolsIndicator).on_click()
        await page.app.query_one("#proc-indicator", ProcIndicator).on_click()
        await page.app.query_one(
            "#stashed-prompts-indicator", StashedPromptsIndicator
        ).on_click()
        await page.app.query_one(
            "#alias-overrides-indicator", AliasOverridesIndicator
        ).on_click()
        assert calls == [
            "open_live_tool_runs",
            "open_tasks_panel",
            "open_prompt_stash",
            "open_models_panel",
        ]


async def test_same_width_stopwatch_tick_skips_layout_without_refit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Same-width pill repaints skip layout; gaining the ETA refits."""
    from sase.ace._update_runs_model import UpdateRunHistory
    from sase.ace.tui.update_stopwatch import RunningUpdate

    async with AcePage(size=(220, 40)) as page:
        monkeypatch.setattr(page.app, "_update_proc_indicator", lambda: None)
        indicator = page.app.query_one("#updates-indicator", UpdatesAvailableIndicator)
        cluster = page.app.query_one("#top-bar-indicators", TopBarIndicators)

        layouts: list[bool] = []
        real_update = indicator.update

        def _capture(content: object, *args: object, **kwargs: object) -> None:
            layouts.append(bool(kwargs.get("layout", True)))
            return real_update(content, *args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(indicator, "update", _capture)
        refits: list[str] = []
        real_fit = cluster._request_host_fit
        monkeypatch.setattr(
            cluster, "_request_host_fit", lambda: refits.append("fit") or real_fit()
        )

        now = [1000.0]
        indicator._clock = lambda: now[0]
        run = RunningUpdate(
            identity="tick-1",
            label="comprehensive update",
            profile="comprehensive-update|comprehensive update",
            stage="apply",
            started_at=1000.0,
        )
        indicator.set_running((run,))
        await page.pause()
        layouts.clear()
        refits.clear()

        # Same-width tick: 0:00 -> 0:01 keeps six cells, skips layout and refit.
        now[0] = 1001.0
        indicator._on_stopwatch_tick()
        await page.pause()
        assert layouts, "expected a same-width repaint"
        assert all(layout is False for layout in layouts), layouts
        assert refits == []

        # Gaining the ETA widens the pill and must refit the cluster.
        layouts.clear()
        indicator.set_run_history(
            UpdateRunHistory(
                durations_by_profile={
                    "comprehensive-update|comprehensive update": (372.0,) * 20
                }
            )
        )
        await page.pause()
        assert layouts, "expected a widening repaint"
        assert layouts[-1] is True
        assert refits != []
