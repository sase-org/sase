"""Messages emitted by asynchronous prompt-panel enrichment."""

from __future__ import annotations

from textual.message import Message


class AgentDetailHeaderEnriched(Message):
    """Cached detail-header metadata refreshed for an agent."""

    def __init__(
        self,
        agent_identity: tuple[object, ...],
        *,
        fast_lane: bool = False,
        content_changed: bool = True,
    ) -> None:
        super().__init__()
        self.agent_identity = agent_identity
        self.fast_lane = fast_lane
        self.content_changed = content_changed


class ClanSectionSnapshotLoaded(Message):
    """Disk-backed clan section data refreshed for a selected clan."""

    def __init__(self, agent_identity: tuple[object, ...]) -> None:
        super().__init__()
        self.agent_identity = agent_identity


class TribeSectionSnapshotLoaded(Message):
    """Disk/statistics enrichment refreshed for one tribe panel."""

    def __init__(self, panel_identity: tuple[object, ...]) -> None:
        super().__init__()
        self.panel_identity = panel_identity


__all__ = [
    "AgentDetailHeaderEnriched",
    "ClanSectionSnapshotLoaded",
    "TribeSectionSnapshotLoaded",
]
