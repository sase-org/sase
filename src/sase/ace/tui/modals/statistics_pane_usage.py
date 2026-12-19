"""Usage-view rendering and selection helpers for the Admin Center Statistics pane."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from textual.containers import VerticalScroll
from textual.widgets import Static

from sase.stats.loader import StatisticsViewData
from sase.stats.registry import StatisticsView, UsageGroupBy
from sase.stats.render.compose import render_usage_stats
from sase.stats.render.context import RenderContext
from sase.stats.usage.models import UsageStatsView

_DEFAULT_BODY_WIDTH = 48


class StatisticsUsageRenderingMixin:
    """Render the shared Usage Overview or Drilldown without performing I/O."""

    _view: StatisticsView
    _usage_group_by: UsageGroupBy
    _usage_selected_provider: str | None
    _usage_drilldown_provider: str | None
    _usage_focused_window: str | None
    _usage_overview_scroll_y: float
    _usage_overview_result: StatisticsViewData | None
    _usage_last_painted_width: int | None
    _last_result: StatisticsViewData | None
    size: Any

    if TYPE_CHECKING:

        def query_one(self, *args: Any, **kwargs: Any) -> Any: ...
        def _paint_current_view(self) -> None: ...
        def call_after_refresh(
            self, callback: Any, *args: Any, **kwargs: Any
        ) -> Any: ...

    def _usage_body_width(self) -> int:
        """Return the mounted ``#statistics-body`` width, with a resize-safe fallback."""
        pane_width = int(self.size.width or 0)
        try:
            body_width = int(self.query_one("#statistics-body", Static).size.width or 0)
        except Exception:
            body_width = 0
        if body_width > 0 and (pane_width <= 0 or abs(body_width - pane_width) <= 4):
            return body_width
        if pane_width > 0:
            return max(_DEFAULT_BODY_WIDTH, pane_width - 2)
        return max(_DEFAULT_BODY_WIDTH, 98)

    def _usage_render_context(self, report: UsageStatsView) -> RenderContext:
        """Build an injectable context from the report and actual body width."""
        try:
            timezone = ZoneInfo(report.timezone)
        except Exception:
            timezone = ZoneInfo("UTC")
        try:
            now = datetime.fromisoformat(report.generated_at)
        except ValueError:
            now = datetime.now(tz=timezone)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone)
        else:
            now = now.astimezone(timezone)
        return RenderContext(
            width=self._usage_body_width(),
            color=True,
            unicode=True,
            now=now,
            timezone=timezone,
            machine=report.machine,
        )

    def _usage_report_for(
        self, result: StatisticsViewData | None = None
    ) -> UsageStatsView | None:
        resolved = result if result is not None else self._last_result
        if resolved is None:
            return None
        return resolved.usage_stats

    def _usage_overview_providers(
        self, result: StatisticsViewData | None = None
    ) -> tuple[str, ...]:
        """Return ordered provider IDs shown in Usage Overview."""
        report = self._usage_report_for(result)
        if report is None:
            return ()
        providers: list[str] = []
        seen: set[str] = set()
        for item in report.providers:
            if not isinstance(item, Mapping):
                continue
            provider_id = str(item.get("provider") or "").strip()
            if not provider_id or provider_id in seen:
                continue
            windows = item.get("windows")
            if not isinstance(windows, list) or not any(
                isinstance(w, Mapping) for w in windows
            ):
                continue
            seen.add(provider_id)
            providers.append(provider_id)
        return tuple(providers)

    def _usage_drilldown_windows(
        self, result: StatisticsViewData | None = None
    ) -> tuple[str, ...]:
        """Return ordered window keys for the active Drilldown provider."""
        provider_id = self._usage_drilldown_provider
        report = self._usage_report_for(result)
        if report is None or not provider_id:
            return ()
        for item in report.providers:
            if not isinstance(item, Mapping):
                continue
            if str(item.get("provider") or "") != provider_id:
                continue
            keys: list[str] = []
            seen: set[str] = set()
            for window in item.get("windows") or ():
                if not isinstance(window, Mapping):
                    continue
                key = str(window.get("key") or "").strip()
                if key and key not in seen:
                    seen.add(key)
                    keys.append(key)
            return tuple(keys)
        return ()

    def _default_usage_drilldown_window(
        self,
        provider_id: str,
        result: StatisticsViewData | None = None,
    ) -> str | None:
        """Choose lowest in-range Low window, breaking ties via headline window."""
        candidates = (
            self._usage_report_for(result),
            self._usage_report_for(self._usage_overview_result),
        )
        provider_data: Mapping[str, Any] | None = None
        for report in candidates:
            if report is None:
                continue
            for item in report.providers:
                if (
                    isinstance(item, Mapping)
                    and str(item.get("provider") or "") == provider_id
                ):
                    provider_data = item
                    break
            if provider_data is not None:
                break
        if provider_data is None:
            return None
        windows = [
            w
            for w in (provider_data.get("windows") or ())
            if isinstance(w, Mapping) and str(w.get("key") or "").strip()
        ]
        if not windows:
            return None
        headline_key = provider_data.get("headline_window_key")

        def sort_key(
            entry: tuple[int, Mapping[str, Any]],
        ) -> tuple[int, float, int, int]:
            index, window = entry
            stats = window.get("range_stats")
            raw_low = (
                stats.get("low_remaining_percent")
                if isinstance(stats, Mapping)
                else None
            )
            low = (
                float(raw_low)
                if isinstance(raw_low, (int, float)) and not isinstance(raw_low, bool)
                else None
            )
            is_headline = (window.get("key") == headline_key) or bool(
                window.get("headline") or window.get("is_headline")
            )
            return (
                0 if low is not None else 1,
                low if low is not None else 0.0,
                0 if is_headline else 1,
                index,
            )

        _best_index, best_window = min(enumerate(windows), key=sort_key)
        return str(best_window.get("key"))

    def _effective_usage_selected_provider(
        self, result: StatisticsViewData | None = None
    ) -> str | None:
        providers = self._usage_overview_providers(result)
        if not providers:
            return None
        if self._usage_selected_provider in providers:
            return self._usage_selected_provider
        return providers[0]

    def _effective_usage_focused_window(
        self, result: StatisticsViewData | None = None
    ) -> str | None:
        windows = self._usage_drilldown_windows(result)
        if not windows:
            return None
        if self._usage_focused_window in windows:
            return self._usage_focused_window
        if self._usage_drilldown_provider is None:
            return windows[0]
        return self._default_usage_drilldown_window(
            self._usage_drilldown_provider, result
        )

    def _usage_renderable(self, result: StatisticsViewData) -> Any:
        report = result.usage_stats
        if report is None:
            from rich.text import Text

            return Text("Loading usage statistics", style="dim italic")
        ctx = self._usage_render_context(report)
        self._usage_last_painted_width = ctx.width
        self.call_after_refresh(self._repaint_usage_after_layout)
        if self._usage_drilldown_provider is not None:
            effective = (
                report
                if report.drilldown_provider == self._usage_drilldown_provider
                else replace(report, drilldown_provider=self._usage_drilldown_provider)
            )
            return render_usage_stats(
                effective,
                ctx,
                focused_window=self._effective_usage_focused_window(result),
            )
        effective = (
            report
            if report.group_by == self._usage_group_by
            and report.drilldown_provider is None
            else replace(
                report,
                group_by=self._usage_group_by,
                drilldown_provider=None,
            )
        )
        return render_usage_stats(
            effective,
            ctx,
            selected_provider=self._effective_usage_selected_provider(result),
        )

    def _repaint_usage_after_layout(self) -> None:
        """Repaint Usage after a resize layout pass only if width actually drifted."""
        if self._view != "usage" or self._last_result is None:
            return
        if self._usage_body_width() != self._usage_last_painted_width:
            self._paint_current_view()

    def _schedule_restore_usage_overview_scroll(self) -> None:
        """Restore the Overview scroll position once layout settles."""
        self.call_after_refresh(self._restore_usage_overview_scroll)

    def _restore_usage_overview_scroll(self) -> None:
        if self._view != "usage" or self._usage_drilldown_provider is not None:
            return
        try:
            scroll = self.query_one("#statistics-body-scroll", VerticalScroll)
        except Exception:
            return
        scroll.scroll_to(y=self._usage_overview_scroll_y, animate=False)


__all__ = ["StatisticsUsageRenderingMixin"]
