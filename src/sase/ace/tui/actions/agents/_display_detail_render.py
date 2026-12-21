"""Compatibility facade for agent detail rendering helpers."""

from __future__ import annotations

from ._display_detail_events import AgentDetailEnrichmentEventsMixin
from ._display_detail_projected import ProjectedRecordDetailMixin
from ._display_detail_refresh import AgentDetailRefreshMixin
from ._display_detail_selection import AgentDetailSelectionMixin


class AgentDetailRenderMixin(
    AgentDetailRefreshMixin,
    ProjectedRecordDetailMixin,
    AgentDetailSelectionMixin,
    AgentDetailEnrichmentEventsMixin,
):
    """Public compatibility mixin for rendering agent detail panels."""


__all__ = ["AgentDetailRenderMixin"]
